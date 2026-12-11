"""按邻居展开查询图谱；容量在服务端限制，证据失效不会成为新关系依据。"""

from collections import deque
from collections.abc import Callable
from datetime import datetime
from typing import NotRequired, TypedDict

from sqlalchemy import Text, case, cast, func, or_, select

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.models import (
    Analysis,
    CaptureInput,
    CapturePart,
    Record,
    RecordPreview,
    RecordTopic,
    Relation,
    Resource,
    Source,
    Topic,
    WikiPage,
)
from wiki_app.modules.capture.evidence import active_source_ids, input_in_version, source_in_version
from wiki_app.modules.capture.rules import digest
from wiki_app.modules.capture.topic_aliases import CANONICAL_KEYS, TOPIC_KEYS, TOPIC_NAMES, topic_id
from wiki_app.modules.knowledge.service import (
    contains_quote,
    current_page_content,
    current_page_source_ids,
    title_key,
    wiki_citations,
)
from wiki_app.presentation import record_out

from .labels import clean_label, resource_fallback, short_label

NODE_MODELS = {"record": Record, "resource": Resource, "topic": Topic, "wiki": WikiPage}
TOPIC_NODE_KEYS = {topic_id(key): key for key in TOPIC_NAMES}


class GraphNode(TypedDict):
    id: str
    kind: str
    label: str
    href: str
    full_label: NotRequired[str]
    aliases: NotRequired[list[str]]


def valid_evidence(session, evidence: list[dict]) -> bool:
    """建议必须仍指向当前、未归档来源，并且逐字引用可以核对。"""
    identifiers = {item.get("source_id") for item in evidence}
    if not identifiers or active_source_ids(session, identifiers) != identifiers:
        return False
    for item in evidence:
        source = session.get(Source, item["source_id"])
        if item.get("quote") and not contains_quote(source.text, item["quote"]):
            return False
    return True


def citation_rows(session, *, record_ids=None, wiki_id=None):
    """在数据库内展开 Wiki 引用 JSON，避免为了查邻居读取全部页面。"""
    settings = get_settings()
    query = wiki_citations(session)
    if record_ids is not None:
        query = query.where(Source.record_id.in_(record_ids))
    if wiki_id:
        query = query.where(WikiPage.id == wiki_id)
    query = query.join(Record, Record.id == Source.record_id).where(
        *active_record_filters(), source_in_version(Record.version),
    )
    limit = settings.graph_max_edges
    query = query.order_by(WikiPage.updated_at.desc(), WikiPage.id, Source.id)
    collected, eligible, offset = [], {}, 0
    # 先过滤失效章节，再按有效引用数量截断；旧引用密集时也能找到后续有效结果。
    while len(collected) <= limit:
        rows = list(session.execute(query.limit(limit + 1).offset(offset)))
        unseen = {page.id: page for page, _ in rows if page.id not in eligible}
        active = active_source_ids(session, {sid for page in unseen.values() for sid in page.source_ids})
        eligible.update({page.id: current_page_source_ids(page, active) for page in unseen.values()})
        collected.extend((page, source) for page, source in rows if source.id in eligible[page.id])
        if len(rows) <= limit:
            break
        offset += len(rows)
    return collected[:limit], len(collected) > limit


def active_record_filters(include_archived=False, since=None, until=None):
    filters = [Record.deleted_at.is_(None)]
    if not include_archived:
        filters.append(Record.archived.is_(False))
    if since:
        filters.append(Record.created_at >= since)
    if until:
        filters.append(Record.created_at <= until)
    return filters


def node_data(session, node_id: str, include_archived=False, *, since=None, until=None) -> GraphNode | None:
    try:
        kind, identifier = node_id.split(":", 1)
        model = NODE_MODELS[kind]
    except (ValueError, KeyError):
        raise AppError("图谱节点类型无效。") from None
    key = TOPIC_NODE_KEYS.get(identifier) if kind == "topic" else None
    item = session.get(model, identifier) if key is None else None
    if item is None and key is None:
        return None
    if kind == "record" and (item.deleted_at or item.archived and not include_archived):
        return None
    if kind == "resource":
        references = select(CaptureInput.id).join(Record).where(
            CaptureInput.resource_id == identifier, CaptureInput.version == Record.version,
            CaptureInput.included.is_(True), CaptureInput.origin != "notes",
            *active_record_filters(include_archived, since, until))
        if not session.scalar(references.limit(1)):
            return None
        metadata = session.scalars(select(CapturePart.metadata_json).where(
            CapturePart.input_id.in_(references),
        ).order_by(CapturePart.fetched_at.desc().nulls_last(), CapturePart.id).limit(12))
        title = next((label for part in metadata if (
            label := clean_label(part.get("title"), shorten=False, first_sentence=False)
        )), "")
        full_label = title or clean_label(item.label, shorten=False, first_sentence=False)
        if not full_label and item.kind == "text":
            full_label = clean_label(session.scalar(select(CaptureInput.text).where(
                CaptureInput.id.in_(references),
            ).limit(1)), shorten=False)
        full_label = full_label or resource_fallback(item.url, item.kind, item.id)
    elif kind == "topic":
        # 旧别名节点仍可打开；即使库里只有旧别名，规范节点也使用确定的 ID。
        key = key or CANONICAL_KEYS.get(item.name_key)
        membership = Topic.name_key.in_(TOPIC_KEYS[key]) if key else RecordTopic.topic_id == identifier
        referenced = session.scalar(select(RecordTopic.id).join(Topic).join(Record, Record.id == RecordTopic.record_id).where(
            membership, RecordTopic.version == Record.version,
            RecordTopic.feedback != "ignored", RecordTopic.active.is_(True), *active_record_filters(include_archived, since, until)).limit(1))
        if not referenced:
            return None
        if key:
            node_id = "topic:" + topic_id(key)
        full_label = clean_label(TOPIC_NAMES[key][0] if key else item.name, shorten=False, first_sentence=False) or "整理主题"
    elif kind == "record":
        full_label = clean_label(item.title, shorten=False, first_sentence=False)
        if not full_label:
            topics = session.scalar(select(Analysis.topics).where(
                Analysis.record_id == identifier, Analysis.version == item.version,
            ).order_by(Analysis.created_at.desc(), Analysis.id).limit(1)) or []
            topic = next((value for name in topics if (value := clean_label(name, shorten=False))), "")
            full_label = topic or clean_label(item.content, shorten=False) or "收藏记录"
    elif kind == "wiki":
        full_label = clean_label(item.title, shorten=False, first_sentence=False) or "知识页面"
    href = f"/records/{identifier}" if kind == "record" else f"/wiki/{identifier}" if kind == "wiki" else ""
    label = short_label(full_label)
    result: GraphNode = {"id": node_id, "kind": kind, "label": label, "href": href}
    if label != full_label:
        result["full_label"] = full_label
    if key:
        result["aliases"] = list(TOPIC_NAMES[key][1:])
    return result


def graph_edge(source, target, kind, label, *, reference=None, evidence=None, feedback="fact", explanation=""):
    key_reference = reference if kind in ("relation", "topic") else ""
    return {"id": digest(f"{source}:{target}:{kind}:{key_reference or ''}"), "source": source,
            "target": target, "kind": kind, "label": label, "reference_id": reference,
            "evidence": evidence or [], "feedback": feedback, "explanation": explanation}


def graph_data(session, *, focus=None, q="", hops=None, kinds=None,
               since: datetime | None = None, until: datetime | None = None, include_archived=False,
               load_neighbors: Callable[[list[str]], dict[str, list[dict]]] | None = None):
    settings = get_settings()
    hops = settings.graph_default_hops if hops is None else hops
    if not 1 <= hops <= settings.graph_max_hops:
        raise AppError("图谱展开层数超过配置范围。")
    allowed = set(kinds or NODE_MODELS)
    if not allowed <= set(NODE_MODELS):
        raise AppError("图谱节点筛选类型无效。")
    filters = active_record_filters(include_archived, since, until)
    cap, edge_cap = settings.graph_max_nodes, settings.graph_max_edges
    truncated = False
    nodes, edges, visited = {}, {}, set()

    def record_allowed(record):
        if not record or record.archived and not include_archived:
            return False
        # 日期比较交给同一 SQL 过滤，兼容 SQLite 测试的无时区 datetime。
        return session.scalar(select(Record.id).where(Record.id == record.id, *filters)) is not None

    def rows(query, maximum=cap):
        nonlocal truncated
        values = list(session.execute(query.limit(maximum + 1)))
        if len(values) > maximum:
            truncated = True
        return values[:maximum]

    def topic_links():
        return select(RecordTopic, Topic.name_key).join(Topic).where(
            RecordTopic.active.is_(True), RecordTopic.feedback != "ignored",
        ).order_by(RecordTopic.id)

    def topic_edge(link, name_key, source_node):
        evidence = [{"source_id": sid} for sid in link.source_ids]
        if (evidence or link.scope != "record") and not valid_evidence(session, evidence):
            return None
        key = CANONICAL_KEYS.get(name_key)
        target = topic_id(key) if key else link.topic_id
        return graph_edge(source_node, "topic:" + target, "topic", "主题归属",
                    reference=link.id, evidence=evidence, feedback=link.feedback,
                    explanation="来自该收藏的主题整理；资源主题仅使用该来源的支持片段。")

    def neighbors(node_id):
        nonlocal truncated
        kind, identifier = node_id.split(":", 1)
        output = []
        if kind == "record":
            record = session.get(Record, identifier)
            if not record_allowed(record):
                return []
            for (item,) in rows(select(CaptureInput).where(
                CaptureInput.record_id == identifier, CaptureInput.version == record.version,
                CaptureInput.included.is_(True), CaptureInput.origin != "notes").order_by(CaptureInput.position, CaptureInput.id)):
                output.append(graph_edge(node_id, "resource:" + item.resource_id, "capture", "收藏来源",
                                   reference=item.id, explanation="系统事实：这次收藏包含该内容资源。"))
            for link, name_key in rows(topic_links().where(
                RecordTopic.record_id == identifier, RecordTopic.version == record.version,
                RecordTopic.scope == "record")):
                value = topic_edge(link, name_key, node_id)
                if value:
                    output.append(value)
            citations, overflow = citation_rows(session, record_ids=[identifier])
            truncated |= overflow
            grouped = {}
            for page, source in citations:
                grouped.setdefault(page.id, []).append({"source_id": source.id})
            for page_id, evidence in grouped.items():
                output.append(graph_edge(node_id, "wiki:" + page_id, "citation", "Wiki 引用", evidence=evidence,
                                   explanation="系统事实：Wiki 引用了这次收藏的当前来源。"))
            for (relation,) in rows(select(Relation).where(
                or_(Relation.record_id == identifier, Relation.target_id == identifier),
                Relation.feedback != "ignored").order_by(Relation.created_at.desc(), Relation.id), edge_cap):
                other = relation.target_id if relation.record_id == identifier else relation.record_id
                if record_allowed(session.get(Record, other)) and valid_evidence(session, relation.evidence):
                    output.append(graph_edge("record:" + relation.record_id, "record:" + relation.target_id,
                                       "relation", relation.kind, reference=relation.id,
                                       evidence=relation.evidence, feedback=relation.feedback,
                                       explanation=relation.explanation))
        elif kind == "resource":
            capture_ids = select(CaptureInput.record_id).join(Record).where(
                CaptureInput.resource_id == identifier, CaptureInput.version == Record.version,
                CaptureInput.included.is_(True), CaptureInput.origin != "notes", *filters
            )
            # 用主键子查询去重，PG 的 JSON 列不支持 SELECT DISTINCT 整行。
            captures = rows(select(Record).where(Record.id.in_(capture_ids)).order_by(Record.created_at, Record.id))
            previous = None
            for (record,) in captures:
                target = "record:" + record.id
                output.append(graph_edge(target, node_id, "capture", "收藏来源"))
                if previous:
                    output.append(graph_edge("record:" + previous.id, target, "recapture", "再次收藏",
                                       explanation="系统事实：不同时间主动收藏了同一内容；不代表已确定个人动机。"))
                previous = record
            for link, name_key in rows(topic_links().join(CaptureInput, CaptureInput.id == RecordTopic.scope).join(
                Record, Record.id == RecordTopic.record_id).where(
                CaptureInput.resource_id == identifier, RecordTopic.version == Record.version, *filters)):
                value = topic_edge(link, name_key, node_id)
                if value:
                    output.append(value)
        elif kind == "topic":
            key = TOPIC_NODE_KEYS.get(identifier)
            membership = Topic.name_key.in_(TOPIC_KEYS[key]) if key else RecordTopic.topic_id == identifier
            for link, name_key in rows(topic_links().join(Record, Record.id == RecordTopic.record_id).where(
                membership, RecordTopic.version == Record.version, *filters)):
                source_node = "record:" + link.record_id
                if link.scope != "record":
                    item = session.get(CaptureInput, link.scope)
                    if not item:
                        continue
                    source_node = "resource:" + item.resource_id
                value = topic_edge(link, name_key, source_node)
                if value:
                    output.append(value)
        else:
            citations, overflow = citation_rows(session, wiki_id=identifier)
            truncated |= overflow
            grouped = {}
            for _, source in citations:
                if record_allowed(session.get(Record, source.record_id)):
                    grouped.setdefault(source.record_id, []).append({"source_id": source.id})
            for record_id, evidence in grouped.items():
                output.append(graph_edge("record:" + record_id, node_id, "citation", "Wiki 引用", evidence=evidence,
                                   explanation="系统事实：Wiki 引用了这次收藏的当前来源。"))
        return output

    if focus:
        focused = node_data(session, focus, include_archived, since=since, until=until)
        if not focused:
            raise AppError("图谱节点不存在或已归档。", "not_found", 404)
        seeds = [focused["id"]]
    elif q.strip():
        seeds = []
        per_kind = max(1, cap // 8)
        for kind, model in NODE_MODELS.items():
            if kind == "topic":
                needle = title_key(q)
                aliases = [Topic.name_key.in_(keys) for keys in TOPIC_KEYS.values()
                           if any(needle in key for key in keys)]
                identifier = case(*[(Topic.name_key.in_(keys), topic_id(key)) for key, keys in TOPIC_KEYS.items()],
                                  else_=Topic.id).label("node_id")
                referenced = select(RecordTopic.id).join(Record).where(
                    RecordTopic.topic_id == Topic.id, RecordTopic.version == Record.version,
                    RecordTopic.active.is_(True), RecordTopic.feedback != "ignored", *filters,
                ).exists()
                query = select(identifier).where(
                    or_(Topic.name_key.contains(needle, autoescape=True), *aliases), referenced,
                ).distinct().order_by(identifier)
                seeds.extend("topic:" + value for (value,) in rows(query, per_kind))
                continue
            column = model.title if kind in ("record", "wiki") else model.label
            search = column.contains(q.strip(), autoescape=True)
            if kind == "record":
                topics = select(cast(Analysis.topics, Text)).where(
                    Analysis.record_id == Record.id, Analysis.version == Record.version,
                ).order_by(Analysis.created_at.desc(), Analysis.id).limit(1).scalar_subquery()
                search = or_(search, topics.contains(q.strip(), autoescape=True))
            elif kind == "resource":
                search = or_(search, select(CaptureInput.id).join(Record).join(CapturePart).where(
                    CaptureInput.resource_id == Resource.id, CaptureInput.version == Record.version,
                    CaptureInput.included.is_(True), *filters,
                    CapturePart.metadata_json["title"].as_string().contains(q.strip(), autoescape=True),
                ).exists())
            query = select(model.id).where(search)
            if kind == "record":
                query = query.where(*filters)
            seeds.extend(kind + ":" + identifier for (identifier,) in rows(query.order_by(model.id), per_kind))
    else:
        seeds = ["record:" + identifier for (identifier,) in rows(select(Record.id).where(*filters).order_by(
            Record.created_at.desc(), Record.id).limit(cap), max(1, cap // 8))]
    projected = load_neighbors(seeds) if load_neighbors is not None else None
    queue = deque((seed, 0) for seed in seeds)
    pending_edges, topic_visual_edges = {}, {}
    while queue:
        if len(visited) >= cap * (hops + 1):
            truncated = True
            break
        node_id, depth = queue.popleft()
        if node_id in visited:
            continue
        visited.add(node_id)
        data = node_data(session, node_id, include_archived, since=since, until=until)
        if not data:
            continue
        if data["kind"] == "record" and not record_allowed(session.get(Record, node_id.split(":", 1)[1])):
            continue
        if data["kind"] in allowed:
            if len(nodes) >= cap:
                truncated = True
                continue
            nodes[node_id] = data
        if depth >= hops:
            continue
        for value in (neighbors(node_id) if projected is None else projected[node_id]):
            if value["id"] in pending_edges:
                if value["kind"] != "topic":
                    pending_edges[value["id"]] = value
                continue
            if value["kind"] == "topic":
                # 合并显示时保留每条归属的 ID，供整组反馈校验使用。
                key = (value["source"], value["target"], value["feedback"],
                       frozenset(item["source_id"] for item in value["evidence"]))
                if previous := topic_visual_edges.get(key):
                    references = set(previous.get("reference_ids", [previous["reference_id"]]))
                    references.add(value["reference_id"])
                    previous["reference_ids"] = sorted(references)
                    continue
            if len(pending_edges) >= edge_cap:
                truncated = True
                break
            if value["kind"] == "topic":
                topic_visual_edges[key] = value
            pending_edges[value["id"]] = value
            for endpoint in (value["source"], value["target"]):
                if endpoint != node_id:
                    queue.append((endpoint, depth + 1))
    for key, value in pending_edges.items():
        if value["source"] in nodes and value["target"] in nodes:
            edges[key] = value
    # 批量补充证据版本供详情直接核对；不把整份原文加载进图谱响应。
    source_ids = {item["source_id"] for value in edges.values() for item in value["evidence"]}
    sources = {source.id: source for source in session.scalars(select(Source).where(Source.id.in_(source_ids)))}
    for value in edges.values():
        value["evidence"] = [{**item, "version": sources[item["source_id"]].version,
                              "record_id": sources[item["source_id"]].record_id}
                             for item in value["evidence"] if item["source_id"] in sources]
    result = {"nodes": list(nodes.values()), "edges": list(edges.values()), "truncated": truncated,
              "limits": {"nodes": cap, "edges": edge_cap, "max_hops": settings.graph_max_hops, "hops": hops}}
    if focus:
        result["focus"] = seeds[0]
    return result


def node_detail(session, node_id: str, include_archived=False):
    node = node_data(session, node_id, include_archived)
    if not node:
        raise AppError("节点不存在或已归档。", "not_found", 404)
    kind, identifier = node_id.split(":", 1)
    cap = get_settings().graph_max_nodes
    detail = {"node": node, "timeline": [], "truncated": False, "summary": None,
              "summary_label": None, "preview": None, "previews": [],
              "preview_status": "not_applicable", "media_record_id": None, "capture_count": None}
    if kind == "resource":
        resource = session.get(Resource, identifier)
        capture_ids = select(CaptureInput.record_id).join(Record).where(
            CaptureInput.resource_id == identifier, CaptureInput.version == Record.version,
            CaptureInput.origin != "notes", CaptureInput.included.is_(True),
            *active_record_filters(include_archived))
        records = list(session.scalars(select(Record).where(Record.id.in_(capture_ids)).order_by(
            Record.created_at.desc(), Record.id).limit(cap + 1)))
        detail["capture_count"] = session.scalar(select(func.count()).select_from(Record).where(
            Record.id.in_(capture_ids)))
        detail.update(url=resource.url, timeline=[record_out(record) for record in records[:cap]],
                      truncated=len(records) > cap)
        # 同一混合收藏的其他来源不能借用为当前资源的封面或摘要。
        inputs = list(session.scalars(select(CaptureInput).join(Record).where(
            CaptureInput.record_id.in_([r.id for r in records[:cap]]),
            CaptureInput.version == Record.version, CaptureInput.resource_id == identifier,
            CaptureInput.included.is_(True), CaptureInput.origin != "notes")))
        ids = {item.id for item in inputs}
        source = session.scalar(select(Source).join(Record).where(
            input_in_version(Record.version).in_(ids), source_in_version(Record.version)).order_by(
                Record.created_at.desc(), Source.ordinal, Source.id).limit(1))
        if source and source.text.strip():
            detail.update(summary=source.text[:get_settings().relation_summary_chars], summary_label="原文摘录")
        # 只在有界时间线内查找最新可用画面，完整次数由上面的SQL单独统计。
        rows = {(row.record_id, row.version): row for row in session.scalars(select(RecordPreview).join(Record).where(
            RecordPreview.record_id.in_([r.id for r in records[:cap]]), RecordPreview.version == Record.version))}
        fallback = None
        for record in records[:cap]:
            row = rows.get((record.id, record.version))
            media = detail_media(session, record, row, ids)
            if fallback is None:
                fallback = media
            if media["preview"]:
                detail.update(media)
                break
        else:
            if fallback:
                detail.update(fallback)
    elif kind == "record":
        record = session.get(Record, identifier)
        analysis = session.scalar(select(Analysis).where(Analysis.record_id == identifier,
            Analysis.version == record.version).order_by(Analysis.created_at.desc(), Analysis.id).limit(1))
        detail["record"] = record_out(record, analysis)
        detail["timeline"] = [detail["record"]]
        detail.update(summary=analysis.summary if analysis else None, summary_label="收藏摘要" if analysis else None)
        row = session.scalar(select(RecordPreview).where(RecordPreview.record_id == identifier,
                                                       RecordPreview.version == record.version))
        detail.update(detail_media(session, record, row))
    elif kind == "wiki":
        page = session.get(WikiPage, identifier)
        detail["content"] = current_page_content(session, page, active_source_ids(session, page.source_ids))
    return detail


def detail_media(session, record, row, input_ids=None):
    """只读取已有本地预览；访问图谱不联网、不抽帧、不派发生成任务。"""
    from wiki_app.modules.library.previews import image_path, public_items

    items = [item for item in (public_items(session, row) if row and row.items else [])
             if input_ids is None or item["id"] in input_ids]
    for item in items:
        if item["thumbnail_url"]:
            try:
                image_path(session, record.id, record.version, item["id"])
            except AppError:
                item.update(thumbnail_url=None, status="unavailable", error_code="preview_missing",
                            error_message="预览文件不存在，可到收藏详情重试预览。")
    ready = next((item for item in items if item["thumbnail_url"]), None)
    # 资源状态只由匹配来源计算，不能受到同一收藏中其他附件的成功状态影响。
    status = "partial" if ready and any(item.get("error_code") for item in items) else "ready" if ready else (
        "pending" if not row or row.status == "pending" else "unavailable" if items else "not_applicable")
    return {"preview": ready, "previews": items, "preview_status": status, "media_record_id": record.id}
