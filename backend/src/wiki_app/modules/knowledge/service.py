"""人工内容独立保存，所有页面变更创建可恢复的版本。"""

import re
import unicodedata
from collections import Counter
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import cast, func, select, true, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from wiki_app.errors import AppError
from wiki_app.models import Relation, Source, WikiPage, WikiRevision, new_id, now
from wiki_app.modules.capture.evidence import active_source_ids, source_in_version
from wiki_app.modules.graph.outbox import request_projection
from wiki_app.modules.knowledge.discovery import sync_page_index
from wiki_app.schemas import RelationDraft, WikiDraft


def title_key(title: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", title).casefold().split())


def contains_quote(text: str, quote: str) -> bool:
    normalized = re.sub(r"\s+", "", quote)
    return len(normalized) >= 4 and normalized in re.sub(r"\s+", "", text)


def wiki_citations(session, document=WikiPage):
    """按证据引用反查页面，使用数据库展开数组，避免按主题窗口漏掉页面。"""
    if session.get_bind().dialect.name == "postgresql":
        values = func.jsonb_array_elements_text(cast(document.source_ids, JSONB)).table_valued("value")
    else:
        values = func.json_each(document.source_ids).table_valued("value")
    return select(document, Source).select_from(document).join(values, true()).join(
        Source, Source.id == values.c.value,
    )


def affected_wiki_ids(session, record_id, version):
    citations = wiki_citations(session).with_only_columns(WikiPage.id).where(
        Source.record_id == record_id, ~source_in_version(version),
    ).distinct().order_by(WikiPage.id)
    return list(session.scalars(citations))


def section_ids(page_id, sections):
    counts = Counter()
    result = []
    for section in sections:
        heading = section["heading"]
        section_id = uuid5(NAMESPACE_URL, f"wiki:{page_id}:heading:{heading}").hex
        signature = (heading, section["content"], tuple(sorted(set(section["source_ids"]))))
        counts[signature] += 1
        paragraph_id = uuid5(NAMESPACE_URL, f"wiki:{page_id}:paragraph:{signature!r}:{counts[signature]}").hex
        result.append({**section, "section_id": section.get("section_id", section_id),
                       "id": section.get("id", paragraph_id)})
    return result


def valid_section(section):
    return (isinstance(section, dict) and isinstance(section.get("heading"), str)
            and isinstance(section.get("content"), str) and bool(section["content"].strip())
            and isinstance(section.get("source_ids"), list) and bool(section["source_ids"])
            and all(isinstance(sid, str) and sid for sid in section["source_ids"]))


def current_sections(page, active):
    """只有每条依赖都有效，段落才能成为当前正文。"""
    return [section for section in page.sections or []
            if valid_section(section) and set(section["source_ids"]) <= active]


def current_body(page, active):
    if page.sections is None and page.generated.strip() and page.source_ids and set(page.source_ids) <= active:
        return {"kind": "legacy", "markdown": page.generated, "citation_ids": list(dict.fromkeys(page.source_ids))}
    visible = current_sections(page, active)
    if not visible:
        return {"kind": "empty"}
    grouped = {}
    for section in section_ids(getattr(page, "page_id", page.id), visible):
        group = grouped.setdefault(section["section_id"], {
            "id": section["section_id"], "heading": section["heading"], "paragraphs": [],
        })
        group["paragraphs"].append({"id": section["id"], "markdown": section["content"],
                                    "citation_ids": list(dict.fromkeys(section["source_ids"]))})
    return {"kind": "structured", "sections": list(grouped.values())}


def body_citations(body):
    if body["kind"] == "legacy":
        return body["citation_ids"]
    return list(dict.fromkeys(sid for section in body.get("sections", [])
                              for paragraph in section["paragraphs"] for sid in paragraph["citation_ids"]))


def current_page_source_ids(page, active):
    if page.sections is None:
        return set(page.source_ids) if page.generated.strip() and set(page.source_ids) <= active else set()
    return {sid for section in current_sections(page, active) for sid in section["source_ids"]}


def evidence_state(page, body, active):
    if body["kind"] == "empty":
        return "unavailable"
    if set(page.source_ids) - active or (page.sections is not None and
                                        len(current_sections(page, active)) != len(page.sections)):
        return "partial"
    return "supported"


def wiki_knowledge_status(page, state):
    if state == "supported":
        return "current"
    return "pending_update" if page.source_ids else "no_evidence"


def render_sections(sections, allowed_sources):
    citations = list(dict.fromkeys(sid for section in sections for sid in section["source_ids"]))
    indexes = {sid: index + 1 for index, sid in enumerate(citations)}
    grouped = {}
    for section in sections:
        passages = grouped.setdefault(section["heading"], {})
        passages.setdefault(section["content"], []).extend(section["source_ids"])
    blocks = []
    for heading, passages in grouped.items():
        block = [f"## {heading}"]
        for content, ids in passages.items():
            links = " · ".join(f"[来源 {indexes[sid]}](/records/{allowed_sources[sid].record_id}#source-{sid})"
                               for sid in dict.fromkeys(ids))
            block.extend((content, links))
        blocks.append("\n\n".join(block))
    return "\n\n".join(blocks), citations


def current_page_content(session, page, active):
    if page.sections is None:
        return page.generated if current_page_source_ids(page, active) else ""
    sections = current_sections(page, active)
    ids = {sid for section in sections for sid in section["source_ids"]}
    if not ids:
        return ""
    sources = {source.id: source for source in session.execute(
        select(Source.id, Source.record_id).where(Source.id.in_(ids)),
    )}
    return render_sections(sections, sources)[0]


def save_relation(
    session: Session,
    record_id: str,
    draft: RelationDraft,
    current_sources: dict[str, Source],
    candidates: dict[str, dict],
):
    source = current_sources.get(draft.source_id)
    target = candidates.get(draft.target_source_id)
    if (
        not source
        or not target
        or target["record_id"] != draft.target_id
        or draft.target_id == record_id
        or not contains_quote(source.text, draft.source_quote)
        or not contains_quote(target["text"], draft.target_quote)
        or active_source_ids(session, {draft.source_id, draft.target_source_id}) != {
            draft.source_id, draft.target_source_id,
        }
    ):
        raise AppError("模型给出的关联证据无法核对，未保存该结果。", "invalid_evidence", 502)
    owner, other = record_id, draft.target_id
    if draft.kind in ("same_topic", "contradicts", "duplicate", "complements", "experience"):
        owner, other = sorted((record_id, draft.target_id))
    evidence = [
        {"source_id": source.id, "quote": draft.source_quote},
        {"source_id": draft.target_source_id, "quote": draft.target_quote},
    ]
    insert = postgres_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(Relation).values(
        record_id=owner,
        target_id=other,
        kind=draft.kind,
        explanation=draft.explanation,
        evidence=evidence,
    )
    # 双侧同时发现同一关系时由数据库合并；人工忽略和认可状态不被覆盖。
    session.execute(
        statement.on_conflict_do_update(
            index_elements=["record_id", "target_id", "kind"],
            set_={
                "explanation": statement.excluded.explanation,
                "evidence": statement.excluded.evidence,
            },
            where=Relation.feedback != "ignored",
        )
    )
    # 一条待办就会重建整图。只登记本次处理的收藏，避免双向关系写入交叉等待。
    request_projection(session, "record", record_id, reason="relation")


def snapshot(session: Session, page: WikiPage, actor: str, note: str, run_id: str | None = None):
    session.add(
        WikiRevision(
            page_id=page.id,
            run_id=run_id,
            version=page.version,
            generated=page.generated,
            personal=page.personal,
            source_ids=page.source_ids,
            sections=page.sections,
            actor=actor,
            change_note=note,
        )
    )


def writable_wiki_version(session, page, expected):
    if page.version == expected:
        return expected
    revisions = list(session.scalars(select(WikiRevision.actor).where(
        WikiRevision.page_id == page.id, WikiRevision.version > expected, WikiRevision.version <= page.version,
    )))
    # 个人笔记与生成正文独立。中途只有笔记变更时，已完成的模型结果仍可安全写入。
    if revisions and len(revisions) == page.version - expected and set(revisions) == {"user"}:
        return page.version
    raise AppError("Wiki 在生成期间被修改，请重试以使用最新版本。", "version_conflict", 409)


def apply_wiki(
    session: Session,
    draft: WikiDraft,
    run_id: str,
    allowed_sources: dict[str, Source],
    expected_versions: dict[str, int],
    *, preserve_sections=True,
) -> WikiPage:
    page = (
        session.get(WikiPage, draft.page_id)
        if draft.page_id
        else session.scalar(select(WikiPage).where(WikiPage.title_key == title_key(draft.title)))
    )
    if page and run_id and session.scalar(
        select(WikiRevision.id).where(
            WikiRevision.page_id == page.id,
            WikiRevision.run_id == run_id,
        )
    ):
        return page
    if draft.page_id and draft.page_id not in expected_versions:
        raise AppError("模型选择了未提供的 Wiki 页面。", "invalid_evidence", 502)
    if page and page.id not in expected_versions:
        raise AppError("同名页面已被创建，重试后将综合最新内容。", "version_conflict", 409)
    source_ids = list(
        dict.fromkeys(sid for section in draft.sections for sid in section.source_ids)
    )
    if any(sid not in allowed_sources for sid in source_ids):
        raise AppError("Wiki 引用了未提供的资料，未保存该版本。", "invalid_evidence", 502)
    sections = [section.model_dump() for section in draft.sections]
    if page and preserve_sections:
        # 新结果未覆盖的有效旧章节继续可用。失效的章节只在历史里保留。
        old_active = active_source_ids(session, page.source_ids, lock=True)
        for old in current_sections(page, old_active):
            # 同标题同引用不能证明新段保留了原有信息。逐段保留和判断失效。
            duplicate = any(item["heading"] == old["heading"] and item["content"] == old["content"]
                            and set(item["source_ids"]) == set(old["source_ids"]) for item in sections)
            if not duplicate:
                sections.append(old)
        extra = {sid for item in sections for sid in item["source_ids"]} - allowed_sources.keys()
        if extra:
            allowed_sources = {**allowed_sources, **{s.id: s for s in session.scalars(
                select(Source).where(Source.id.in_(extra)))}}
    page_id = page.id if page else new_id()
    sections = section_ids(page_id, sections)
    generated, source_ids = render_sections(sections, allowed_sources)
    if page:
        expected = writable_wiki_version(session, page, expected_versions[page.id])
        if page.generated == generated and page.source_ids == source_ids and page.sections == sections:
            return page
        changed = session.execute(
            update(WikiPage)
            .where(
                WikiPage.id == page.id,
                WikiPage.version == expected,
            )
            .values(
                generated=generated, source_ids=source_ids, sections=sections, version=expected + 1, updated_at=now()
            )
            .execution_options(synchronize_session=False)
        )
        if changed.rowcount != 1:
            raise AppError("Wiki 在生成期间被修改，请重试以使用最新版本。", "version_conflict", 409)
        session.refresh(page)
    else:
        page = WikiPage(
            id=page_id,
            title=draft.title.strip(),
            title_key=title_key(draft.title),
            generated=generated,
            personal="",
            source_ids=source_ids,
            sections=sections,
            version=1,
        )
        session.add(page)
        session.flush()
    sync_page_index(session, page)
    snapshot(session, page, "ai", "依据新资料综合更新；个人笔记保持独立。", run_id)
    request_projection(session, "wiki", page.id, page.version, reason="wiki")
    return page


WITHDRAWN_NOTE = "引用已失效，撤下缺少证据的生成内容。"


def retire_wiki(session, page_id, expected, run_id):
    """确定没有有效来源后撤下生成内容，保留可查看的历史和个人笔记。"""
    page = session.get(WikiPage, page_id, with_for_update=True, populate_existing=True)
    if page is None or page.version != expected:
        raise AppError("Wiki 在更新期间被修改，请重试。", "version_conflict", 409)
    if not session.scalar(select(WikiRevision.id).where(
        WikiRevision.page_id == page_id, WikiRevision.version == expected,
    )):
        snapshot(session, page, "system", "保留撤下前的历史页面。")
    changed = session.execute(update(WikiPage).where(
        WikiPage.id == page_id, WikiPage.version == expected,
    ).values(generated="", source_ids=[], sections=[], version=expected + 1, updated_at=now()))
    if changed.rowcount != 1:
        raise AppError("Wiki 在更新期间被修改，请重试。", "version_conflict", 409)
    page = session.get(WikiPage, page_id, populate_existing=True)
    sync_page_index(session, page)
    snapshot(session, page, "system", WITHDRAWN_NOTE, run_id)
    request_projection(session, "wiki", page.id, page.version, reason="wiki_retired")


def restore_withdrawn_pages(session, record_id):
    """恢复收藏后，只恢复因此撤下且仍未被新知识替代的页面，保留当前个人笔记。"""
    candidates = wiki_citations(session, WikiRevision).with_only_columns(WikiRevision.page_id).where(
        Source.record_id == record_id,
    )
    pages = list(session.scalars(select(WikiPage).where(
        WikiPage.id.in_(candidates), WikiPage.generated == "",
    ).order_by(WikiPage.id).with_for_update()))
    for page in pages:
        if page.source_ids:
            continue
        history = select(WikiRevision).where(WikiRevision.page_id == page.id).order_by(WikiRevision.version.desc())
        last_change = session.scalar(history.where(WikiRevision.actor != "user").limit(1))
        if last_change is None or last_change.change_note != WITHDRAWN_NOTE:
            continue
        previous = session.scalar(history.where(
            WikiRevision.version < last_change.version, WikiRevision.generated != "",
        ).limit(1))
        if not previous or not previous.source_ids:
            continue
        if active_source_ids(session, previous.source_ids) != set(previous.source_ids):
            continue
        page.generated, page.source_ids, page.sections = previous.generated, previous.source_ids, previous.sections
        page.version += 1
        page.updated_at = now()
        sync_page_index(session, page)
        snapshot(session, page, "system", "恢复收藏后，原引用全部重新有效。")
        request_projection(session, "wiki", page.id, page.version, reason="wiki_restored")


def edit_personal(session: Session, page_id: str, version: int, personal: str) -> WikiPage:
    changed = session.execute(
        update(WikiPage)
        .where(
            WikiPage.id == page_id,
            WikiPage.version == version,
        )
        .values(personal=personal, version=version + 1, updated_at=now())
        .execution_options(synchronize_session=False)
    )
    if changed.rowcount != 1:
        raise AppError("页面已更新或不存在，请刷新后再保存。", "version_conflict", 409)
    page = session.get(WikiPage, page_id, populate_existing=True)
    snapshot(session, page, "user", "修改个人笔记。")
    request_projection(session, "wiki", page.id, page.version, reason="wiki_personal_edited")
    return page


def backfill_section_ids(engine, batch_size=100):
    for model in (WikiPage, WikiRevision):
        after = ""
        with Session(engine) as session:
            end = session.scalar(select(func.max(model.id)))
        while end and after < end:
            with Session(engine) as session, session.begin():
                if engine.dialect.name == "sqlite":
                    session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                rows = list(session.scalars(select(model).where(model.id > after, model.id <= end)
                                            .order_by(model.id).limit(batch_size).with_for_update()))
                if not rows:
                    break
                for row in rows:
                    if not isinstance(row.sections, list) or not all(map(valid_section, row.sections)):
                        continue
                    sections = section_ids(getattr(row, "page_id", row.id), row.sections)
                    if sections != row.sections:
                        values = {"sections": sections}
                        if model is WikiPage:
                            values["updated_at"] = row.updated_at
                        session.execute(update(model).where(model.id == row.id).values(**values))
                after = rows[-1].id
