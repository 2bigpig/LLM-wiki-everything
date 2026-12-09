"""Wiki 阅读、个人笔记、历史恢复与 Markdown 导出。"""

from typing import Literal

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import load_only

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.models import Record, Source, WikiPage, WikiRepair, WikiRevision
from wiki_app.modules.capture.evidence import active_source_ids
from wiki_app.modules.knowledge.discovery import list_wiki, sync_page_index
from wiki_app.modules.knowledge.history import (
    RestoreApplyRequest,
    RestoreConflict,
    RestorePreviewRequest,
    apply_restore,
    preview_restore,
)
from wiki_app.modules.knowledge.service import (
    body_citations,
    current_body,
    current_page_content,
    edit_personal,
    evidence_state,
    wiki_knowledge_status,
)
from wiki_app.modules.knowledge.topics import (
    get_wiki_page_topics,
    get_wiki_topic,
    list_wiki_topics,
    related_wiki_pages,
    set_wiki_topic_membership,
    update_wiki_topic,
    wiki_topic_page_ids,
)
from wiki_app.presentation import columns, source_out
from wiki_app.schemas import WikiEdit

router = APIRouter(tags=["Wiki"])


def require_page(session, page_id):
    page = session.get(WikiPage, page_id)
    if not page:
        raise AppError("Wiki 页面不存在。", "not_found", 404)
    return page


@router.get("/wiki")
def list_pages(q: str = Query(default="", max_length=200), sort: Literal["updated", "relevance"] | None = None,
               topic: str | None = Query(default=None, max_length=36),
               cursor: str | None = Query(default=None, max_length=1024), limit: int = Query(default=24, ge=1, le=100)):
    with db.read_snapshot() as session:
        page_ids = wiki_topic_page_ids(session, topic) if topic else None
        return list_wiki(session, q=q, sort=sort, cursor=cursor, limit=limit, page_ids=page_ids)


class TopicQuestion(BaseModel):
    question: str = Field(min_length=1, max_length=200)
    page_ids: list[str] = Field(min_length=1, max_length=20)


class TopicCuration(BaseModel):
    intro: str | None = Field(default=None, max_length=4000)
    landing_page_id: str | None = Field(default=None, max_length=36)
    questions: list[TopicQuestion] = Field(default_factory=list, max_length=20)


class TopicMembership(BaseModel):
    action: Literal["include", "exclude"] | None


@router.get("/wiki/topics")
def topics():
    with db.read_snapshot() as session:
        return list_wiki_topics(session)


@router.get("/wiki/topics/{identifier}")
def topic_detail(identifier: str):
    with db.read_snapshot() as session:
        return get_wiki_topic(session, identifier)


@router.patch("/wiki/topics/{identifier}")
def edit_topic(identifier: str, data: TopicCuration):
    with db.transaction() as session:
        return update_wiki_topic(session, identifier, **data.model_dump(exclude_unset=True))


@router.get("/wiki/{page_id}/topics")
def page_topics(page_id: str):
    with db.read_snapshot() as session:
        return get_wiki_page_topics(session, page_id)


@router.put("/wiki/{page_id}/topics/{identifier}")
def edit_page_topic(page_id: str, identifier: str, data: TopicMembership):
    with db.transaction() as session:
        return set_wiki_topic_membership(session, identifier, page_id, data.action)


def evidence_rows(session, ids):
    if not ids:
        return []
    return list(session.scalars(select(Source).join(Record).where(
        Record.deleted_at.is_(None), Source.id.in_(ids),
    ).options(load_only(Source.id, Source.record_id, Source.version, Source.locator, Source.method))))


def citation_out(row):
    return {**row, "source_id": row["id"], "href": f"/records/{row['record_id']}#source-{row['id']}"}


@router.get("/wiki/{page_id}")
def page_detail(page_id: str):
    with db.read_snapshot() as session:
        page = require_page(session, page_id)
        active = active_source_ids(session, page.source_ids)
        body = current_body(page, active)
        citation_ids = body_citations(body)
        by_id = {row["id"]: row for row in source_out(
            session, evidence_rows(session, citation_ids), active=active, include_text=False,
        )}
        state = evidence_state(page, body, active)
        return {
            **columns(page, "id title personal version updated_at"),
            "knowledge_status": wiki_knowledge_status(page, state),
            "repair": (columns(job, "status error scheduled_for") if (job := session.get(WikiRepair, page.id))
                       else {"status": "manual", "error": None, "scheduled_for": None}
                       if active and active != set(page.source_ids) else None),
            "body": body,
            "evidence": {"state": state, "available_citation_count": len(citation_ids),
                         "citations": [citation_out(by_id[sid]) for sid in citation_ids]},
        }


@router.get("/wiki/{page_id}/related")
def related_pages(page_id: str):
    with db.read_snapshot() as session:
        require_page(session, page_id)
        return {"items": related_wiki_pages(session, page_id)}


@router.get("/wiki/{page_id}/citations/{source_id}")
def citation_detail(page_id: str, source_id: str):
    with db.read_snapshot() as session:
        page = require_page(session, page_id)
        active = active_source_ids(session, page.source_ids)
        if source_id not in body_citations(current_body(page, active)):
            raise AppError("该来源已从当前正文撤下。", "citation_unavailable", 404)
        source = session.get(Source, source_id)
        return citation_out(source_out(session, [source], active=active)[0])


@router.put("/wiki/{page_id}")
def save_personal(page_id: str, data: WikiEdit):
    with db.transaction() as session:
        require_page(session, page_id)
        page = edit_personal(session, page_id, data.version, data.personal)
        return columns(page, "id title personal version updated_at")


@router.get("/wiki/{page_id}/revisions")
def revisions(page_id: str):
    with db.read_snapshot() as session:
        if session.scalar(select(WikiPage.id).where(WikiPage.id == page_id)) is None:
            raise AppError("Wiki 页面不存在。", "not_found", 404)
        rows = session.execute(select(
            WikiRevision.id, WikiRevision.version, WikiRevision.actor, WikiRevision.created_at,
        ).where(WikiRevision.page_id == page_id).order_by(WikiRevision.version.desc()).limit(
            get_settings().wiki_revision_limit,
        ))
        return {"items": [columns(row, "id version actor created_at") for row in rows]}


@router.get("/wiki/{page_id}/revisions/{version}")
def revision_detail(page_id: str, version: int):
    with db.read_snapshot() as session:
        revision = session.scalar(
            select(WikiRevision).where(
                WikiRevision.page_id == page_id, WikiRevision.version == version
            )
        )
        if not revision:
            raise AppError("历史版本不存在。", "not_found", 404)
        active = active_source_ids(session, revision.source_ids)
        by_id = {row["id"]: row for row in source_out(session, evidence_rows(session, revision.source_ids),
                                                      active=active, include_text=False)}
        return {**columns(revision, "version generated personal source_ids actor change_note created_at"),
                "citations": [{"source_id": sid, "state": "current" if sid in active else
                               "historical" if sid in by_id else "unavailable",
                               **(citation_out(by_id[sid]) if sid in by_id else {})}
                              for sid in dict.fromkeys(revision.source_ids)]}


def restore_conflict(exc):
    return JSONResponse({"detail": exc.message, "code": exc.code, "latest": exc.latest.model_dump(mode="json")},
                        status_code=409)


@router.post("/wiki/{page_id}/restore/preview")
def restore_preview(page_id: str, data: RestorePreviewRequest):
    try:
        with db.read_snapshot() as session:
            return preview_restore(session, page_id, data)
    except RestoreConflict as exc:
        return restore_conflict(exc)


@router.post("/wiki/{page_id}/restore")
def restore(page_id: str, data: RestoreApplyRequest):
    try:
        with db.transaction() as session:
            page = apply_restore(session, page_id, data)
            if data.scope != "notes":
                sync_page_index(session, page)
            return columns(page, "id title personal version updated_at")
    except RestoreConflict as exc:
        return restore_conflict(exc)


@router.get("/wiki/{page_id}/export")
def export_markdown(page_id: str):
    with db.read_snapshot() as session:
        page = require_page(session, page_id)
        active = active_source_ids(session, page.source_ids)
        body = current_body(page, active)
        by_id = {source.id: source for source in evidence_rows(session, body_citations(body))}
        references = "\n".join(
            f"- 来源 {s.id}：记录 {s.record_id}，版本 {s.version}，位置 {s.locator}"
            for s in by_id.values()
        )
        state = wiki_knowledge_status(page, evidence_state(page, body, active))
        banner = "> 部分来源已失效。此处仅导出仍有证据支持的章节。\n\n" if state == "pending_update" else ""
        content = f"# {page.title}\n\n{banner}{current_page_content(session, page, active)}\n\n## 个人笔记\n\n{page.personal}\n\n## 来源索引\n\n{references}\n"
        return Response(
            content,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="wiki-{page.id}.md"'},
        )
