"""LangGraph 节点调用业务服务；持久化证据和业务幂等独立于检查点。"""

import logging
from typing import TypedDict
from uuid import NAMESPACE_URL, uuid5

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import AppError, BudgetExceeded, ConfigurationRequired, RetryableModelError
from wiki_app.integrations import llm
from wiki_app.integrations.extraction import extract_record
from wiki_app.integrations.resources import WIKI_LOCK, advisory_slot
from wiki_app.models import (
    Analysis,
    Attachment,
    CaptureInput,
    ProcessingRun,
    Record,
    Source,
    WikiPage,
    now,
)
from wiki_app.modules.capture.service import current_inputs
from wiki_app.modules.capture.topics import sync_topics, validate_topic_evidence
from wiki_app.modules.knowledge.service import apply_wiki, save_relation, title_key
from wiki_app.modules.model_management.budget import DailyBudgetExceeded
from wiki_app.modules.model_management.scheduling import ScheduleDeferred
from wiki_app.modules.search.service import index_sources, retrieve, searchable
from wiki_app.schemas import AnalysisDraft, RelationsDraft, WikiDrafts

logger = logging.getLogger(__name__)


class RunState(TypedDict):
    run_id: str


def context(session, run_id: str, stage: str | None = None):
    run = session.get(ProcessingRun, run_id)
    if not run:
        raise AppError("处理任务不存在。", "cancelled", 404)
    record = session.scalar(
        select(Record).where(Record.id == run.record_id).with_for_update(key_share=True)
    )
    if run.status == "cancelled" or record.archived or record.version != run.version:
        raise AppError("记录已修改、归档或任务已取消，停止旧版本处理。", "cancelled", 409)
    if stage:
        # run_id 对应界面里的任务 ID；出现卡住时可按它追踪最后完成的阶段。
        logger.info("任务阶段 run_id=%s record_id=%s stage=%s", run_id, record.id, stage)
        run.stage, run.status, run.error = stage, "running", None
        run.updated_at, record.status = now(), "running"
    return run, record


def sources_for(session, record_id: str, version: int) -> list[Source]:
    return list(
        session.scalars(
            select(Source)
            .where(
                Source.record_id == record_id,
                Source.version == version,
            )
            .order_by(Source.origin, Source.ordinal)
        )
    )


def source_payload(sources: list[Source]) -> list[dict]:
    input_ids = {source.input_id for source in sources if source.input_id}
    with db.SessionLocal() as session:
        resources = dict(session.execute(select(CaptureInput.id, CaptureInput.resource_id).where(
            CaptureInput.id.in_(input_ids))).all())
    result, shared = [], {}
    for source in sources:
        key = (resources.get(source.input_id), source.text)
        if key[0] is not None and key in shared:
            shared[key].setdefault("equivalent_source_ids", []).append(source.id)
            continue
        value = {"id": source.id, "text": source.text, "locator": source.locator, "method": source.method}
        result.append(value)
        if key[0] is not None:
            shared[key] = value
    return result


def extract_node(state: RunState):
    with db.transaction() as session:
        run, record = context(session, state["run_id"], "extract")
        existing_sources = sources_for(session, record.id, run.version)
        inputs = current_inputs(session, record)
        if existing_sources and not any(item.included and item.status == "queued" for item in inputs):
            if not record.coverage.get("status"):
                errors = [f"{item.label}：{item.error}" for item in inputs if item.status == "failed"]
                details = [detail for item in inputs for detail in item.details] + errors
                record.coverage = {"status": "partial" if details else "complete",
                                   "details": details, "source_count": len(existing_sources)}
            return {}
        attachments = list(
            session.scalars(select(Attachment).where(Attachment.record_id == record.id))
        )
    pieces, coverage = extract_record(record, attachments)
    with db.transaction() as session:
        from wiki_app.modules.model_management.service import config_lock

        # 与向量空间激活串行提交，避免“检查已补齐”与新来源提交交错。
        config_lock(session)
        run, record = context(session, state["run_id"])
        for attachment in attachments:
            if not session.get(Attachment, attachment.id):
                session.add(attachment)
        for piece in pieces:
            sid = str(
                uuid5(
                    NAMESPACE_URL, f"{record.id}:{run.version}:{piece['origin']}:{piece['ordinal']}"
                )
            )
            if not session.get(Source, sid):
                session.add(
                    Source(
                        id=sid,
                        record_id=record.id,
                        version=run.version,
                        search_text=searchable(record.title + " " + piece["text"]),
                        **piece,
                    )
                )
        record.coverage = coverage
        # 读取后的预览独立派发；LLM 等待优惠时段或配置时，画面仍可正常准备。
        from wiki_app.modules.library.previews import request_preview

        request_preview(session, record.id, run.version)
    # 向量化独立于 LLM；无密钥或分析失败时原文仍可进入语义检索。
    index_sources(record.id, run.version)
    return {}


def analyze_node(state: RunState):
    with db.transaction() as session:
        run, record = context(session, state["run_id"], "analyze")
        if record.coverage.get("status") == "saved_only":
            return {}
        if session.scalar(select(Analysis.id).where(Analysis.run_id == run.id)):
            return {}
        sources = sources_for(session, record.id, run.version)
    groups, group, length = [], [], 0
    for source in sources:
        if group and length + len(source.text) > 13000:
            groups.append(group)
            group, length = [], 0
        group.append(source)
        length += len(source.text)
    if group:
        groups.append(group)
    parts = []
    for index, group in enumerate(groups):
        result = llm.complete(
            run.id,
            f"analyze:{index}",
            "整理本组资料。根据内容和用户用途选择摘要、学习整理、面试复盘或随笔整理。"
            "面试整理问题与回答，保留引用；不要编造评分。用户自述保留身份。"
            "每个要点必须引用给定 source_ids；AI 推断单独写 observations。"
            "标题和封面只是标识，未读取的音轨、图片或页面不能推测其内容；总结只覆盖实际提供的证据。"
            "可用 topic_evidence 为每个主题给出支持它的 source_ids；不要把混合输入的主题套给所有附件。",
            {
                "title": record.title,
                "purpose": record.purpose,
                "notes": record.notes,
                "coverage": record.coverage,
                "sources": source_payload(group),
            },
            AnalysisDraft,
        )
        provided = {s.id for s in group}
        validate_topic_evidence(result, provided)
        if any(sid not in provided for point in result.points for sid in point.source_ids):
            llm.invalidate_result(run.id, f"analyze:{index}")
            raise AppError("分析引用了未提供的片段，结果未保存。", "invalid_evidence", 502)
        parts.append(result)
    result = (
        parts[0]
        if len(parts) == 1
        else llm.complete(
            run.id,
            "analyze:merge",
            "综合各组摘要，保留来源 ID，合并重复要点并保留不同观点。不得增加资料之外的事实。",
            {"parts": [part.model_dump() for part in parts]},
            AnalysisDraft,
        )
    )
    provided = {s.id for s in sources}
    validate_topic_evidence(result, provided)
    if any(sid not in provided for point in result.points for sid in point.source_ids):
        llm.invalidate_result(run.id, "analyze:merge")
        raise AppError("综合分析引用不合法，结果未保存。", "invalid_evidence", 502)
    with db.transaction() as session:
        context(session, run.id)
        if not session.scalar(select(Analysis.id).where(Analysis.run_id == run.id)):
            analysis = Analysis(
                    run_id=run.id,
                    record_id=record.id,
                    version=run.version,
                    model=llm.used_model(run.id),
                    **result.model_dump(),
                )
            session.add(analysis)
            session.flush()
            sync_topics(session, analysis)
    return {}


def relate_node(state: RunState):
    with db.transaction() as session:
        run, record = context(session, state["run_id"], "relate")
        if record.coverage.get("status") == "saved_only":
            return {}
        sources = sources_for(session, record.id, run.version)
        analysis = session.scalar(select(Analysis).where(Analysis.run_id == run.id))
    candidates = retrieve(
        " ".join(analysis.topics) + " " + analysis.summary[:get_settings().relation_summary_chars], limit=get_settings().relation_candidates, exclude_record=record.id
    )
    if not candidates:
        return {}
    highlighted_ids = list(dict.fromkeys(sid for p in analysis.points for sid in p["source_ids"]))[
        :10
    ]
    highlighted = [s for s in sources if s.id in highlighted_ids]
    result = llm.complete(
        run.id,
        "relate",
        "判断当前资料与候选旧资料之间是否存在具体关系。"
        "每条关系给出两侧的逐字原文引用。仅关键词相似不足以建立关系。没有足够证据就返回空列表。",
        {"current": source_payload(highlighted), "candidates": candidates},
        RelationsDraft,
    )
    try:
        with db.transaction() as session:
            context(session, run.id)
            for relation in result.relations:
                save_relation(
                    session,
                    record.id,
                    relation,
                    {s.id: s for s in highlighted},
                    {c["id"]: c for c in candidates},
                )
    except AppError:
        llm.invalidate_result(run.id, "relate")
        raise
    return {}


def wiki_node(state: RunState):
    # ponytail: 个人库自动维护先全局串行，规模扩大后改为按页面锁定并有界重试。
    with advisory_slot(WIKI_LOCK):
        return update_wiki_node(state)


def update_wiki_node(state: RunState):
    with db.transaction() as session:
        run, record = context(session, state["run_id"], "wiki")
        if record.coverage.get("status") == "saved_only":
            run.status, run.stage, run.finished_at = "completed", "completed", now()
            record.status = "completed"
            return {}
        analysis = session.scalar(select(Analysis).where(Analysis.run_id == run.id))
        sources = sources_for(session, record.id, run.version)
        keys = {title_key(topic) for topic in analysis.topics}
        # ponytail: 个人库先按配置上限扫描页标题；规模扩大后增加主题索引召回。
        pages = [
            page
            for page in session.scalars(
                select(WikiPage).order_by(WikiPage.updated_at.desc()).limit(get_settings().wiki_scan_limit)
            )
            if page.title_key in keys
            or any(key in page.title_key or page.title_key in key for key in keys)
        ][:get_settings().wiki_existing_limit]
        versions = {page.id: page.version for page in pages}
        old_ids = set(sid for page in pages for sid in page.source_ids)
        old_sources = (
            list(session.scalars(select(Source).join(Record).where(
                Source.id.in_(old_ids), Source.version == Record.version, Record.archived.is_(False)
            ))) if old_ids else []
        )
    allowed = {s.id: s for s in old_sources + sources}
    previous = [
        {
            "id": p.id,
            "title": p.title,
            "version": p.version,
            "generated": p.generated,
            "source_ids": [identifier for identifier in p.source_ids if identifier in allowed],
        }
        for p in pages
    ]
    if sum(len(p.generated) for p in pages) > get_settings().wiki_context_chars:
        raise AppError(
            "相关 Wiki 已超过本次综合大小上限，旧页面未改动，请拆分主题后重试。", "context_limit"
        )
    result = llm.complete(
        run.id,
        "wiki",
        "根据新资料维护长期 Wiki，优先综合已有页面。"
        "返回需要创建或更新的完整页面 sections，每节都要给出来源 ID。"
        "更新已有页面时只保留仍可由提供来源验证的知识及不同观点，page_id 必须来自 existing_pages。"
        "旧正文可能包含历史引用，sources 中未提供的内容不能作为本次更新的依据。"
        "新页 page_id 为 null。随笔不含可复用知识时可返回空 pages 并解释 reason。"
        "不要创建空泛的大主题，不要改写或输出用户个人笔记。最多 3 页。"
        "equivalent_source_ids 表示同一资源相同原文的引用别名，不是多份独立证据。",
        {
            "analysis": {
                "summary": analysis.summary,
                "topics": analysis.topics,
                "points": analysis.points,
            },
            "purpose": record.purpose,
            "sources": source_payload(list(allowed.values())),
            "existing_pages": previous,
        },
        WikiDrafts,
    )
    identities = [draft.page_id or title_key(draft.title) for draft in result.pages]
    if len(identities) != len(set(identities)):
        llm.invalidate_result(run.id, "wiki")
        raise AppError("模型重复返回了同一 Wiki 页面，请重试。", "invalid_output", 502)
    try:
        with db.transaction() as session:
            run, record = context(session, run.id)
            # 模型调用期间可能有人修改其他收藏，提交前再校验实际被选用的证据。
            referenced = {sid for draft in result.pages for section in draft.sections for sid in section.source_ids}
            if referenced:
                current_ids = set(session.scalars(select(Source.id).join(Record).where(
                    Source.id.in_(referenced), Source.version == Record.version, Record.archived.is_(False),
                ).with_for_update(read=True, of=Record)))
                if current_ids != referenced:
                    raise AppError("Wiki 引用的收藏已修改或失效，请重新整理。", "invalid_evidence", 409)
            for draft in result.pages:
                apply_wiki(session, draft, run.id, allowed, versions)
            run.status, run.stage, run.finished_at = "completed", "completed", now()
            record.status = "completed"
            if not result.pages and result.reason:
                record.coverage = {**record.coverage, "wiki_note": result.reason}
    except AppError:
        llm.invalidate_result(state["run_id"], "wiki")
        raise
    return {}


def build_graph(checkpointer):
    builder = StateGraph(RunState)
    for name, node in (
        ("extract", extract_node),
        ("analyze", analyze_node),
        ("relate", relate_node),
        ("wiki", wiki_node),
    ):
        builder.add_node(name, node)
    builder.add_edge(START, "extract")
    builder.add_edge("extract", "analyze")
    builder.add_edge("analyze", "relate")
    builder.add_edge("relate", "wiki")
    builder.add_edge("wiki", END)
    return builder.compile(checkpointer=checkpointer)


def execute_run(run_id: str, checkpointer, *, queue_managed=False):
    """恢复同一任务的检查点；业务状态和图检查点分别提交，重试必须复用 run_id。"""
    logger.info("任务开始 run_id=%s", run_id)
    with db.transaction() as session:
        run = session.get(ProcessingRun, run_id)
        if not run or run.status in (
            "completed",
            "cancelled",
            "waiting_configuration",
            "budget_exceeded",
        ):
            return
        if queue_managed and run.status not in ("queued", "running"):
            return
        exhausted = queue_managed and run.attempts >= get_settings().worker_max_attempts
        _, record = context(session, run_id)
        if exhausted:
            run.status = record.status = "failed"
            run.finished_at, run.scheduled_for = now(), None
            run.error = "自动尝试次数已达上限，请手动继续处理。"
        else:
            run.status, run.attempts, run.error = "running", run.attempts + 1, None
            run.finished_at = None
    if exhausted:
        raise AppError("自动尝试次数已达上限，请手动继续处理。", "retry_exhausted", 409)
    try:
        graph = build_graph(checkpointer)
        config = {"configurable": {"thread_id": run_id}, "recursion_limit": get_settings().graph_recursion_limit}
        saved = graph.get_state(config)
        # 恢复时传 None；重新传入初始输入会启动新的执行路径。
        graph.invoke(None if saved.values else {"run_id": run_id}, config=config, durability="sync")
        from wiki_app.modules.review.insights import prepare_insight

        try:
            prepare_insight(run_id, inherit_admission=True)
        except Exception as exc:
            # 可选解释的排队不反向改变已完成的收藏，派发器会补齐缺失待办。
            logger.warning("再次关注解释暂未排队 run_id=%s error=%s", run_id, type(exc).__name__)
        logger.info("任务执行结束 run_id=%s", run_id)
    except Exception as exc:
        status = (
            "waiting_schedule"
            if isinstance(exc, ScheduleDeferred)
            else "waiting_configuration"
            if isinstance(exc, ConfigurationRequired)
            else "budget_exceeded"
            if isinstance(exc, BudgetExceeded)
            else "cancelled"
            if isinstance(exc, AppError) and exc.code == "cancelled"
            else "failed"
        )
        with db.transaction() as session:
            run = session.get(ProcessingRun, run_id)
            record = session.scalar(
                select(Record).where(Record.id == run.record_id).with_for_update(key_share=True)
            )
            session.refresh(run)
            if run.status == "cancelled":
                status = "cancelled"
            if queue_managed and status == "failed" and isinstance(exc, RetryableModelError):
                if run.attempts < get_settings().worker_max_attempts:
                    status = "queued"
            run.status = status
            run.error = (
                exc.message if isinstance(exc, AppError) else "处理异常，请查看服务日志并重试。"
            )
            deferred = isinstance(exc, (ScheduleDeferred, DailyBudgetExceeded)) and status in ("waiting_schedule", "budget_exceeded")
            run.finished_at = None if deferred or status == "queued" else now()
            if deferred:
                run.scheduled_for = exc.scheduled_for
                run.attempts = max(0, run.attempts - 1)
            else:
                run.scheduled_for = None
            if record.version == run.version and not record.archived:
                record.status = status
        if not isinstance(exc, AppError):
            logger.exception("处理任务异常 run_id=%s", run_id)
            raise
        logger.warning("任务中止 run_id=%s status=%s code=%s", run_id, status, exc.code)
        if queue_managed and status == "queued":
            raise
        if queue_managed and status == "failed":
            # 耗尽尝试或确定失败都应记为队列失败，等待时段/预算属于正常挂起。
            raise AppError(exc.message, exc.code, exc.status) from None
