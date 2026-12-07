"""LangGraph 节点调用业务服务；持久化证据和业务幂等独立于检查点。"""

import logging
from typing import TypedDict
from uuid import NAMESPACE_URL, uuid5

from langgraph.graph import END, START, StateGraph
from sqlalchemy import or_, select

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import (
    AppError,
    BudgetExceeded,
    ConfigurationRequired,
    ModelOutputTruncated,
    RetryableModelError,
)
from wiki_app.integrations import llm
from wiki_app.integrations.extraction import extract_record
from wiki_app.integrations.resources import WIKI_LOCK, advisory_slot
from wiki_app.models import (
    Analysis,
    Attachment,
    CaptureInput,
    ProcessingRun,
    Record,
    Relation,
    Source,
    WikiPage,
    WikiRevision,
    now,
)
from wiki_app.modules.capture.evidence import active_source_ids, input_in_version, source_in_version
from wiki_app.modules.capture.service import current_inputs
from wiki_app.modules.capture.topics import sync_topics, validate_topic_evidence
from wiki_app.modules.graph.service import valid_evidence
from wiki_app.modules.knowledge.service import (
    affected_wiki_ids,
    apply_wiki,
    retire_wiki,
    save_relation,
    title_key,
    wiki_citations,
)
from wiki_app.modules.model_management.budget import DailyBudgetExceeded
from wiki_app.modules.model_management.scheduling import ScheduleDeferred
from wiki_app.modules.processing.model_batches import analysis_groups, merge_analysis, wiki_payload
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
    session.refresh(run)
    if run.status in ("cancelled", "stopping") or record.archived or record.version != run.version:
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
                source_in_version(version),
            )
            .order_by(Source.origin, Source.ordinal)
        )
    )


def source_payload(sources: list[Source]) -> list[dict]:
    identifiers = {source.id for source in sources}
    with db.SessionLocal() as session:
        resources = dict(session.execute(select(Source.id, CaptureInput.resource_id).select_from(Source)
            .join(Record, Record.id == Source.record_id)
            .outerjoin(CaptureInput, CaptureInput.id == input_in_version(Record.version))
            .where(Source.id.in_(identifiers))).all())
    result, shared = [], {}
    for source in sources:
        key = (resources.get(source.id), source.text)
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


def analyze_group(run_id, stage, instruction, payload, group, depth=0):
    try:
        draft = llm.complete(run_id, stage, instruction, {**payload, "sources": group}, AnalysisDraft)
    except ModelOutputTruncated:
        # 已明确截断才分组；未知回执、预算与时段继续由原门控处理。
        if depth >= 3:
            raise
        if len(group) > 1:
            midpoint = len(group) // 2
            halves = group[:midpoint], group[midpoint:]
        elif len(group[0]["text"]) >= 1200:
            source = group[0]
            middle = len(source["text"]) // 2
            halves = ([{**source, "text": source["text"][:middle]}],
                      [{**source, "text": source["text"][middle:]}])
        else:
            raise
        return [part for index, half in enumerate(halves) for part in analyze_group(
            run_id, f"{stage}:split{index}", instruction, payload, half, depth + 1,
        )]

    provided = {sid for item in group for sid in [item["id"], *item.get("equivalent_source_ids", [])]}
    try:
        validate_topic_evidence(draft, provided)
        if any(sid not in provided for point in draft.points for sid in point.source_ids):
            raise AppError("分析引用了未提供的片段，结果未保存。", "invalid_evidence", 502)
    except AppError:
        llm.invalidate_result(run_id, stage)
        raise
    return [draft]


def analyze_node(state: RunState):
    with db.transaction() as session:
        run, record = context(session, state["run_id"], "analyze")
        if record.coverage.get("status") == "saved_only":
            return {}
        if session.scalar(select(Analysis.id).where(Analysis.run_id == run.id)):
            return {}
        sources = sources_for(session, record.id, run.version)
    instruction = (
        "整理本组资料。根据内容和用户用途选择摘要、学习整理、面试复盘或随笔整理。"
        "面试整理问题与回答，保留引用；不要编造评分。用户自述保留身份。"
        "每个要点必须引用给定 source_ids；AI 推断单独写 observations。"
        "标题和封面只是标识，未读取的音轨、图片或页面不能推测其内容；总结只覆盖实际提供的证据。"
        "可用 topic_evidence 为每个主题给出支持它的 source_ids；不要把混合输入的主题套给所有附件。"
        "遇到同名异义，按原文能确认的领域写完整主题名，例如 Java（编程语言）或 Java（地理）。"
    )
    payload = {"purpose": record.purpose, "coverage": record.coverage}
    budget = llm.run_budget(run.id, "analyze")
    if budget and budget.planning_limit is not None:
        groups = analysis_groups(source_payload(sources), budget, instruction, payload)
    else:
        # 老任务沿用原分组和请求缓存；未知模型也沿用原兼容分组。
        legacy, group, length = [], [], 0
        for source in sources:
            if group and length + len(source.text) > 13000:
                legacy.append(source_payload(group))
                group, length = [], 0
            group.append(source)
            length += len(source.text)
        if group:
            legacy.append(source_payload(group))
        groups = legacy
    parts = []
    for index, group in enumerate(groups):
        parts.extend(analyze_group(run.id, f"analyze:{index}", instruction, payload, group))
    if not parts:
        raise AppError("读取结果没有可分析的证据片段，请检查来源并重试。", "no_analysis_sources", 409)
    result = parts[0] if len(parts) == 1 else merge_analysis(
        run.id, [part.model_dump() for part in parts], budget,
        "综合各组摘要，保留来源 ID，合并重复要点并保留不同观点。不得增加资料之外的事实。",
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
    try:
        result = llm.complete(
            run.id,
            "relate",
            "判断当前资料与候选旧资料之间是否存在具体关系。"
            "每条关系给出两侧的逐字原文引用。source_id 取 current 的 id。"
            "target_source_id 取 candidates 的 id，target_id 取同一候选的 record_id。"
            "仅关键词相似不足以建立关系。没有足够证据就返回空列表。",
            {"current": source_payload(highlighted), "candidates": candidates},
            RelationsDraft,
        )
    except AppError as exc:
        if exc.code not in ("invalid_output", "model_output_truncated", "context_limit"):
            raise
        # 关联是可选推断。没有可核验的结果时，Wiki 仍可使用已完成的分析。
        with db.transaction() as session:
            _, current = context(session, run.id)
            current.coverage = {**current.coverage, "relation_note": "本次未写入新关联。" + exc.message}
        return {}
    with db.transaction() as session:
        _, current = context(session, run.id)
        current_sources = {source.id: source for source in highlighted}
        targets = {candidate["id"]: candidate for candidate in candidates}
        invalid = 0
        for relation in result.relations:
            try:
                save_relation(session, record.id, relation, current_sources, targets)
            except AppError as exc:
                if exc.code != "invalid_evidence":
                    raise
                invalid += 1
        coverage = {key: value for key, value in current.coverage.items() if key != "relation_note"}
        if invalid:
            coverage["relation_note"] = (f"{invalid} 条关联未通过原文核验，"
                                         f"已保留 {len(result.relations) - invalid} 条通过核验的关联。")
        current.coverage = coverage
    if invalid and invalid == len(result.relations):
        llm.invalidate_result(run.id, "relate")
    return {}


def wiki_node(state: RunState):
    # ponytail: 个人库自动维护先全局串行，规模扩大后改为按页面锁定并有界重试。
    with advisory_slot(WIKI_LOCK):
        return update_wiki_node(state)


def validate_wiki_references(session, drafts):
    referenced = {sid for draft in drafts for section in draft.sections for sid in section.source_ids}
    if active_source_ids(session, referenced, lock=True) != referenced:
        raise AppError("Wiki 引用的收藏已修改或失效，请重新整理。", "invalid_evidence", 409)


def repair_wiki_page(run_id, page_id, sources):
    """修订只使用仍然有效的证据，失效正文不再提供给模型。"""
    with db.transaction() as session:
        context(session, run_id)
        page = session.get(WikiPage, page_id)
        if page is None:
            return
        surviving = active_source_ids(session, page.source_ids)
        if surviving == set(page.source_ids):
            return
        version = page.version
        available = {s.id: s for s in session.scalars(select(Source).where(Source.id.in_(surviving)))}
        available.update({s.id: s for s in sources})

    stage = f"wiki:repair:{page_id}"
    drafts = []
    if available:
        result = llm.complete(
            run_id, stage,
            "已有 Wiki 的部分来源失效。仅依据输入的有效来源，重写同一 page_id 的完整页面。"
            "每节都必须引用提供的来源。不改标题，不创建其他页。"
            "只有现有证据均无法支持这一主题时返回空 pages。",
            {"existing_pages": [{"id": page_id, "title": page.title, "version": version,
                                 "source_ids": sorted(surviving)}],
             "sources": source_payload(list(available.values()))},
            WikiDrafts,
        )
        drafts = result.pages
    try:
        if len(drafts) > 1 or (drafts and drafts[0].page_id != page_id) or (not drafts and surviving):
            raise AppError("受影响的 Wiki 尚未获得有效修订，请重试。", "invalid_output", 502)
        with db.transaction() as session:
            context(session, run_id)
            # 若归档恢复等操作使旧证据重新生效，重新计算页面修订范围。
            if active_source_ids(session, page.source_ids, lock=True) != surviving:
                raise AppError("Wiki 证据状态在更新期间变化，请重试。", "invalid_evidence", 409)
            if drafts:
                validate_wiki_references(session, drafts)
                apply_wiki(session, drafts[0], run_id, available, {page_id: version})
            else:
                retire_wiki(session, page_id, version, run_id)
    except AppError:
        if available:
            llm.invalidate_result(run_id, stage)
        raise


def update_wiki_node(state: RunState):
    with db.transaction() as session:
        run, record = context(session, state["run_id"], "wiki")
        sources = sources_for(session, record.id, run.version)
        repair_ids = affected_wiki_ids(session, record.id, run.version)
        incomplete = any(item.status in ("failed", "partial", "waiting_browser", "queued")
                         for item in current_inputs(session, record) if item.included)
    pending_repairs = 0
    if not incomplete:
        for page_id in repair_ids:
            try:
                repair_wiki_page(run.id, page_id, sources)
            except AppError as exc:
                if exc.code not in ("invalid_output", "invalid_evidence", "model_output_truncated", "context_limit"):
                    raise
                pending_repairs += 1
                logger.warning("Wiki 仍待复核 run_id=%s page_id=%s code=%s", run.id, page_id, exc.code)
    repair_note = ("部分来源读取失败，相关 Wiki 仍待更新。" if incomplete and repair_ids else
                   f"{pending_repairs} 个 Wiki 页面未通过复核，保留有效章节和历史。" if pending_repairs else "")

    with db.transaction() as session:
        run, record = context(session, run.id)
        analysis = session.scalar(select(Analysis).where(Analysis.run_id == run.id))
        if analysis is None:
            if record.coverage.get("status") != "saved_only":
                raise AppError("整理结果缺少分析，请重新分析。", "missing_analysis", 409)
            finish_wiki(run, record, repair_note)
            return {}
        keys = {title_key(topic) for topic in analysis.topics}
        # 精确主题和已验证的关系都可定位已有页面。只按标题子串匹配容易误改其他主题。
        link_sources = set()
        own_ids = {source.id for source in sources}
        relations = session.scalars(select(Relation).where(
            or_(Relation.record_id == record.id, Relation.target_id == record.id),
            Relation.feedback != "ignored", Relation.kind.in_(("same_topic", "extends", "complements", "duplicate")),
        ).order_by(Relation.created_at.desc(), Relation.id).limit(get_settings().relation_candidates))
        for relation in relations:
            if valid_evidence(session, relation.evidence):
                link_sources.update(item["source_id"] for item in relation.evidence if item["source_id"] not in own_ids)
        related_ids = wiki_citations(session).with_only_columns(WikiPage.id).where(Source.id.in_(link_sources))
        related = list(session.scalars(select(WikiPage).where(
            or_(WikiPage.title_key.in_(keys), WikiPage.id.in_(related_ids)),
        ).order_by(WikiPage.title_key.in_(keys).desc(), WikiPage.updated_at.desc(), WikiPage.id)
            .limit(get_settings().wiki_scan_limit)))
        old_ids = {sid for page in related for sid in page.source_ids}
        current_ids = active_source_ids(session, old_ids)
        repaired = set(repair_ids) | set(session.scalars(select(WikiRevision.page_id).where(
            WikiRevision.run_id == run.id,
        )))
        excluded = {page.title_key for page in related
                    if page.id in repaired or not set(page.source_ids) <= current_ids}
        candidates = [page for page in related if page.title_key not in excluded]
        pages = candidates[:get_settings().wiki_existing_limit]
        excluded.update(page.title_key for page in candidates[get_settings().wiki_existing_limit:])
        versions = {page.id: page.version for page in pages}
        ids = {sid for page in pages for sid in page.source_ids}
        old_sources = list(session.scalars(select(Source).where(Source.id.in_(ids)))) if ids else []

    allowed = {s.id: s for s in old_sources + sources}
    budget = llm.run_budget(run.id, "wiki")
    context_chars = get_settings().wiki_context_chars
    if budget and budget.planning_limit:
        context_chars = min(context_chars, budget.planning_limit // 12)
    excerpt_length = max(0, context_chars // max(1, len(pages)))
    previous = [
        {"id": page.id, "title": page.title, "version": page.version,
         "generated": page.generated[:excerpt_length], "source_ids": page.source_ids}
        for page in pages
    ]
    instruction = (
        "根据新资料维护长期 Wiki，优先综合已有页面。"
        "若 existing_pages 已覆盖同一主题，优先更新它，不新建同义标题。返回完整页面 sections，每节都要给出来源 ID。"
        "更新已有页面时只保留仍可由提供来源验证的知识及不同观点，page_id 必须来自 existing_pages。"
        "新页 page_id 为 null。reserved_titles 中的标题已处理或待更新，本轮应跳过。"
        "确实缺少可复用知识时才返回空 pages，并明确缺少什么。用具体且稳定的主题命名，按做法、适用条件、验证或限制组织章节。"
        "优先保留仍有效的专业细节和已有证据，不要把页面写成原文转述。不要改写或输出个人笔记。最多 3 页。"
        "equivalent_source_ids 表示同一资源相同原文的引用别名，不是多份独立证据。"
    )
    payload = {
            "analysis": {"summary": analysis.summary, "topics": analysis.topics, "points": analysis.points},
            "purpose": record.purpose,
            "sources": source_payload(list(allowed.values())),
            "existing_pages": previous,
            "reserved_titles": sorted(excluded),
    }
    payload = wiki_payload(payload, budget, instruction, WikiDrafts)
    provided = {sid for source in payload["sources"] for sid in [source["id"], *source.get("equivalent_source_ids", [])]}
    allowed = {sid: source for sid, source in allowed.items() if sid in provided}
    stage = "wiki"
    try:
        result = llm.complete(run.id, stage, instruction, payload, WikiDrafts)
    except ModelOutputTruncated:
        stage = "wiki:compact"
        result = llm.complete(
            run.id, stage, instruction + "上一次输出截断。只写最重要的一页，最多四节，每节正文不超过 300 字。",
            payload, WikiDrafts,
        )
    drafts = [draft for draft in result.pages if title_key(draft.title) not in excluded]
    identities = {draft.page_id or title_key(draft.title) for draft in drafts}
    try:
        if len(identities) != len(drafts):
            raise AppError("模型重复返回了同一 Wiki 页面，请重试。", "invalid_output", 502)
        with db.transaction() as session:
            run, record = context(session, run.id)
            validate_wiki_references(session, drafts)
            for draft in drafts:
                apply_wiki(session, draft, run.id, allowed, versions)
            finish_wiki(run, record, repair_note or (result.reason if not drafts else ""))
    except AppError:
        llm.invalidate_result(state["run_id"], stage)
        raise
    return {}


def finish_wiki(run, record, note):
    run.status, run.stage, run.finished_at = "completed", "completed", now()
    record.status = "completed"
    record.knowledge_changes = []
    record.coverage = {key: value for key, value in record.coverage.items() if key != "wiki_note"}
    if note:
        record.coverage = {**record.coverage, "wiki_note": note}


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
        if run is None:
            return
        from wiki_app.modules.library.service import get_record

        record = get_record(session, run.record_id, lock=True, include_trash=True)
        session.refresh(run)
        if not run or run.status in (
            "completed",
            "cancelled",
            "waiting_configuration",
            "budget_exceeded",
        ):
            return
        if run.status == "stopping":
            run.status, run.finished_at = "cancelled", now()
            if record.version == run.version and not record.archived:
                record.status = "cancelled"
            return
        if queue_managed and run.status not in ("queued", "running"):
            return
        exhausted = queue_managed and run.attempts >= get_settings().worker_max_attempts
        if record.archived or record.version != run.version:
            return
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
            if run.status in ("cancelled", "stopping"):
                status = "cancelled"
            if queue_managed and status == "failed" and isinstance(exc, RetryableModelError):
                if run.attempts < get_settings().worker_max_attempts:
                    status = "queued"
            run.status = status
            run.error = (
                None if status == "cancelled" else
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
