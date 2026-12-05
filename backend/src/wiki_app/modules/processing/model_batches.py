"""按模型估算输入分组，窗口不足时保留来源和定位。"""

import json

from wiki_app.errors import AppError
from wiki_app.integrations import llm
from wiki_app.schemas import AnalysisDraft


def capacity(budget, instruction, payload, schema, field):
    room = budget.planning_limit - budget.measure(llm.prompt(instruction, {**payload, field: []}, schema))
    if room <= 0:
        raise AppError("模型输入窗口太小，无法容纳整理指令和结构化输出说明。", "context_limit", 400)
    return room


def item_size(budget, item):
    return budget.count(json.dumps(item, sort_keys=True, ensure_ascii=False)) + 2


def split_source(source, room, budget):
    if item_size(budget, source) <= room:
        yield source
        return
    rest = source["text"]
    while rest:
        low, high = 0, len(rest)
        while high > low:
            mid = (low + high + 1) // 2
            piece = {**source, "text": rest[:mid]}
            if item_size(budget, piece) <= room:
                low = mid
            else:
                high = mid - 1
        if not low:
            raise AppError("模型输入窗口无法容纳单条来源及定位信息。", "context_limit", 400)
        yield {**source, "text": rest[:low]}
        rest = rest[low:]


def pack(items, room, budget):
    group, size = [], 0
    for item in items:
        cost = item_size(budget, item)
        if cost > room:
            raise AppError("单组结果超过模型输入上限，无法继续综合。", "context_limit", 400)
        if group and size + cost > room:
            yield group
            group, size = [], 0
        group.append(item)
        size += cost
    if group:
        yield group


def analysis_groups(sources, budget, instruction, payload):
    # 有大上下文的模型仍按输出能力约束单组规模，避免一组堆入远超提纲能覆盖的资料。
    room = min(capacity(budget, instruction, payload, AnalysisDraft, "sources"),
               max(8192, budget.output_limit * 8))
    return pack((part for source in sources for part in split_source(source, room, budget)), room, budget)


def merge_analysis(run_id, parts, budget, instruction):
    if not budget or budget.planning_limit is None:
        return llm.complete(run_id, "analyze:merge", instruction, {"parts": parts}, AnalysisDraft)
    room = capacity(budget, instruction, {}, AnalysisDraft, "parts")
    level = 0
    while len(parts) > 1:
        batches = list(pack(parts, room, budget))
        if len(batches) == len(parts):
            raise AppError("分组分析已保留，但模型输入窗口无法继续合并。请换用更大输入窗口的模型。",
                           "context_limit", 400)
        combined = []
        for index, batch in enumerate(batches):
            if len(batch) == 1:
                combined.append(batch[0])
                continue
            stage = "analyze:merge" if level == 0 and len(batches) == 1 else f"analyze:merge:{level}:{index}"
            result = llm.complete(run_id, stage, instruction, {"parts": batch}, AnalysisDraft)
            allowed = evidence_ids(batch)
            if evidence_ids([result.model_dump()]) - allowed:
                llm.invalidate_result(run_id, stage)
                raise AppError("综合分析引用了本组未提供的来源。", "invalid_evidence", 502)
            combined.append(result.model_dump())
        parts = combined
        level += 1
    return AnalysisDraft.model_validate(parts[0])


def evidence_ids(parts):
    return {sid for part in parts for field in ("points", "topic_evidence")
            for entry in part.get(field, []) for sid in entry["source_ids"]}


def wiki_payload(payload, budget, instruction, schema):
    """已有页面正文和引用、当前要点引用优先，原始全量证据仍留在收藏。"""
    if not budget or budget.planning_limit is None:
        return payload
    if budget.measure(llm.prompt(instruction, payload, schema)) <= budget.planning_limit:
        return payload
    room = capacity(budget, instruction, payload, schema, "sources")
    mandatory = {sid for page in payload["existing_pages"] for sid in page["source_ids"]}
    mandatory |= evidence_ids([payload["analysis"]])
    focused = [source for source in payload["sources"]
               if mandatory.intersection([source["id"], *source.get("equivalent_source_ids", [])])]
    if not focused:
        focused = payload["sources"]
    if sum(item_size(budget, item) for item in focused) <= room:
        return {**payload, "sources": focused}

    # 每条优先证据获得一段可核对的原文；完整原件仍在证据表里。
    excerpts = []
    per_source = room // max(1, len(focused))
    if per_source > 0:
        for source in focused:
            container = dict(source, text="")
            if item_size(budget, container) >= per_source:
                continue
            excerpts.append(next(split_source(source, per_source, budget)))
    if not excerpts:
        raise AppError("模型窗口无法容纳 Wiki 的必要引用。分析和旧版本已保留。", "context_limit", 400)
    return {**payload, "sources": excerpts}
