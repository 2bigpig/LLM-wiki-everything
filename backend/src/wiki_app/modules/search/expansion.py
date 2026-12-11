"""把混合检索首个命中片段作为图谱起点，保留可回退的原始排序。"""

import logging

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.integrations.neo4j import Neo4jUnavailable
from wiki_app.modules.graph.search_evidence import evidence_for_hop
from wiki_app.modules.search.service import identifier_query

logger = logging.getLogger(__name__)


def expand_search(query: str, items: list[dict], limit: int, max_hops: int):
    config = get_settings().neo4j
    if (not items or limit < 2 or max_hops == 0 or identifier_query(query)
            or not config.enabled or config.read_mode != "neo4j"):
        return items, {"status": "skipped", "hops": 0}

    seed = items[0]
    hops = 1
    try:
        with db.read_snapshot() as session:
            first = evidence_for_hop(session, seed, 1, get_settings().search_candidates)
            second = []
            # 一跳还只有一份外部资料时，再找第二份独立资料；空前沿无法继续。
            if max_hops == 2 and limit >= 3 and len({hit["record_id"] for hit in first}) == 1:
                hops = 2
                second = evidence_for_hop(session, seed, 2, get_settings().search_candidates)
    except Neo4jUnavailable as exc:
        logger.info("搜索图谱回退 attempted_hops=%d reason=%s", hops, type(exc).__name__)
        return items, {"status": "fallback", "hops": 0, "attempted_hops": hops}

    # 同一资料优先展示一条证据，保留首个直接命中和原有候选的相对顺序。
    baseline = {hit["id"]: hit for hit in items}
    promoted = {}
    records = {seed["record_id"]}
    for depth, candidates in ((1, first), (2, second)):
        for hit in candidates:
            if hit["record_id"] in records or len(promoted) >= min(limit - 1, 4):
                continue
            records.add(hit["record_id"])
            promoted[hit["id"]] = {**baseline.get(hit["id"], hit), "graph_hops": depth}
    ranked = [seed, *promoted.values(), *(hit for hit in items[1:] if hit["id"] not in promoted)]
    return ranked[:limit], {"status": "expanded", "hops": hops, "promoted": len(promoted)}
