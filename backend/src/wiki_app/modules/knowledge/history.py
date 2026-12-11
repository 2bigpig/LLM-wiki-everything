"""Preview historical Wiki content against current evidence before restoring it."""

import hashlib
import json
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from wiki_app.errors import AppError
from wiki_app.models import Record, Source, WikiPage, WikiRevision, now
from wiki_app.modules.capture.evidence import active_source_ids
from wiki_app.modules.graph.outbox import request_projection
from wiki_app.modules.knowledge.service import (
    body_citations,
    current_body,
    current_page_content,
    current_sections,
    section_ids,
    snapshot,
)

RestoreScope = Literal["body", "body_and_notes", "notes"]


class RestorePreviewRequest(BaseModel):
    version: int = Field(ge=0)
    revision: int = Field(ge=1)
    scope: RestoreScope = "body"


class RestoreApplyRequest(RestorePreviewRequest):
    token: str = Field(pattern=r"^[a-f0-9]{64}$")


class RestoreImpact(BaseModel):
    added_citation_count: int
    removed_citation_count: int
    excluded_paragraph_count: int
    legacy_body_excluded: bool
    notes_changed: bool


class RestorePreview(BaseModel):
    version: int
    revision: int
    scope: RestoreScope
    token: str
    can_apply: bool
    current_body: dict
    body: dict
    current_personal: str
    personal: str
    citation_ids: list[str]
    impact: RestoreImpact


class RestoreConflict(AppError):
    def __init__(self, latest: RestorePreview, *, unavailable: bool = False):
        if unavailable:
            super().__init__("该历史版本没有可恢复的证据正文。", "restore_unavailable", 409)
        else:
            super().__init__("页面或证据已变更，请重新确认恢复范围。", "version_conflict", 409)
        self.latest = latest


def _page(session: Session, page_id: str, *, lock: bool = False) -> WikiPage:
    page = session.get(WikiPage, page_id, with_for_update=lock, populate_existing=True)
    if page is None:
        raise AppError("Wiki 页面不存在。", "not_found", 404)
    return page


def _revision(session: Session, page_id: str, version: int) -> WikiRevision:
    revision = session.scalar(select(WikiRevision).where(
        WikiRevision.page_id == page_id, WikiRevision.version == version,
    ))
    if revision is None:
        raise AppError("历史版本不存在。", "not_found", 404)
    return revision


def _preview(page: WikiPage, revision: WikiRevision, scope: RestoreScope, active: set[str]) -> RestorePreview:
    current = current_body(page, active.intersection(page.source_ids))
    target_active = active.intersection(revision.source_ids)
    target = current_body(revision, target_active)
    restore_body = scope != "notes"
    body = target if restore_body else current
    personal = page.personal if scope == "body" else revision.personal
    current_ids = set(body_citations(current))
    target_ids = set(body_citations(target))
    citation_ids = body_citations(body)
    final_ids = set(citation_ids)
    token_input = [page.id, page.version, revision.id, revision.version, scope, sorted(current_ids), sorted(target_ids)]
    token = hashlib.sha256(json.dumps(token_input, separators=(",", ":")).encode()).hexdigest()
    excluded = (len(revision.sections) - len(current_sections(revision, target_active))
                if restore_body and revision.sections is not None else 0)
    return RestorePreview(
        version=page.version, revision=revision.version, scope=scope, token=token,
        can_apply=not restore_body or target["kind"] != "empty",
        current_body=current, body=body, current_personal=page.personal, personal=personal, citation_ids=citation_ids,
        impact=RestoreImpact(
            added_citation_count=len(final_ids - current_ids), removed_citation_count=len(current_ids - final_ids),
            excluded_paragraph_count=excluded, notes_changed=personal != page.personal,
            legacy_body_excluded=(restore_body and revision.sections is None and bool(revision.generated.strip())
                                  and target["kind"] == "empty"),
        ),
    )


def preview_restore(session: Session, page_id: str, data: RestorePreviewRequest) -> RestorePreview:
    """Read through db.read_snapshot() so the page and its evidence share one snapshot."""
    page = _page(session, page_id)
    revision = _revision(session, page_id, data.revision)
    active = active_source_ids(session, set(page.source_ids).union(revision.source_ids))
    preview = _preview(page, revision, data.scope, active)
    if preview.version != data.version:
        raise RestoreConflict(preview)
    return preview


def apply_restore(session: Session, page_id: str, data: RestoreApplyRequest) -> WikiPage:
    """Restore inside db.transaction(), before other writes take locks."""
    if session.get_bind().dialect.name == "sqlite":
        connection = session.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")

    page = _page(session, page_id)
    revision = _revision(session, page_id, data.revision)
    observed_version = page.version
    ids = set(page.source_ids).union(revision.source_ids)
    if ids:
        owners = select(Source.record_id).where(Source.id.in_(ids))
        # Inactive sources have owners too. Lock them before the page so unarchiving cannot race the restore.
        list(session.scalars(select(Record.id).where(Record.id.in_(owners))
                             .order_by(Record.id).with_for_update(read=True, of=Record)))

    page = _page(session, page_id, lock=True)
    active = active_source_ids(session, set(page.source_ids).union(revision.source_ids))
    latest = _preview(page, revision, data.scope, active)
    if page.version != observed_version or latest.version != data.version or latest.token != data.token:
        raise RestoreConflict(latest)
    if not latest.can_apply:
        raise RestoreConflict(latest, unavailable=True)

    values = {"personal": latest.personal, "version": page.version + 1, "updated_at": now()}
    if data.scope != "notes":
        if revision.sections is None:
            sections, source_ids = None, latest.citation_ids
        else:
            sections = section_ids(page.id, current_sections(revision, active.intersection(revision.source_ids)))
            source_ids = list(dict.fromkeys(sid for section in sections for sid in section["source_ids"]))
        values.update(generated=current_page_content(session, revision, active.intersection(revision.source_ids)),
                      sections=sections, source_ids=source_ids)

    if session.scalar(select(WikiRevision.id).where(
        WikiRevision.page_id == page.id, WikiRevision.version == page.version,
    )) is None:
        snapshot(session, page, "system", "保留恢复前的页面。")
    changed = session.execute(update(WikiPage).where(WikiPage.id == page_id, WikiPage.version == data.version)
                              .values(**values).execution_options(synchronize_session=False))
    if changed.rowcount != 1:
        page = _page(session, page_id)
        active = active_source_ids(session, set(page.source_ids).union(revision.source_ids))
        raise RestoreConflict(_preview(page, revision, data.scope, active))
    page = _page(session, page_id)
    note = f"从第 {data.revision} 版恢复" + {"body": "正文", "body_and_notes": "正文和个人笔记", "notes": "个人笔记"}[data.scope]
    snapshot(session, page, "restore", note + "。")
    request_projection(session, "wiki", page.id, page.version, reason="wiki_history_restored")
    return page
