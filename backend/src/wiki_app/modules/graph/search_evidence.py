"""从 Neo4j 拓展搜索候选，使用 PostgreSQL 核实来源和关联。"""

from contextlib import contextmanager

from sqlalchemy import select
from sqlalchemy.orm import Session

from wiki_app.config import get_settings
from wiki_app.integrations.neo4j import Neo4jUnavailable, read_transaction
from wiki_app.models import Record, Relation, Source
from wiki_app.modules.capture.evidence import source_in_version
from wiki_app.modules.graph.outbox import projection_revision
from wiki_app.modules.graph.projection import PROJECTION_SOURCE
from wiki_app.modules.knowledge.service import contains_quote


@contextmanager
def _read_paths(session: Session, seed: dict, depth: int):
    revision = projection_revision(session)
    path_limit = get_settings().graph_max_edges
    if depth == 2:
        finish_path = """
            MATCH (bridge)-[second:RELATED]-(target:Record)
            WHERE target <> seed AND target <> bridge
              AND target._source = $source AND target._generation = generation
              AND second._source = $source AND second._generation = generation
            WITH [seed, bridge, target] AS path_nodes, [first, second] AS path_edges
        """
    else:
        finish_path = "WITH [seed, bridge] AS path_nodes, [first] AS path_edges"
    with read_transaction() as tx:
        # 从引用命中片段的边开始，再扩展下一跳，避免无关边占用搜索上限。
        snapshot = tx.run(f"""
            MATCH (state:WikiProjectionState {{source: $source, revision: $revision}})
            WITH state.generation AS generation
            MATCH (seed:Record {{id: $record_id, _source: $source, _generation: generation}})
            CALL (seed, generation) {{
                MATCH (seed)-[first:RELATED]-(bridge:Record)
                WHERE bridge <> seed AND bridge._source = $source AND bridge._generation = generation
                  AND first._source = $source AND first._generation = generation
                  AND (NOT first.evidence_ids IS :: LIST<STRING NOT NULL> NOT NULL
                       OR $seed_id IN first.evidence_ids)
                WITH seed, first, bridge, generation
                {finish_path}
                WITH [n IN path_nodes | [n.id, n.version]] AS records,
                     [r IN path_edges | {{
                         id: r.relation_id, evidence: r.evidence_ids,
                         owner: startNode(r).id, target: endNode(r).id,
                         feedback: r.feedback, kind: r.relation_kind
                     }}] AS edges
                ORDER BY [r IN records | r[0]], [r IN edges | r.id]
                LIMIT $limit
                RETURN collect({{records: records, edges: edges}}) AS paths
            }}
            RETURN generation, seed.version AS seed_version, paths
        """, source=PROJECTION_SOURCE, revision=revision, record_id=seed["record_id"],
            seed_id=seed["id"], limit=path_limit + 1).single()
        if snapshot is None or not isinstance(snapshot["generation"], str) or not snapshot["generation"]:
            raise Neo4jUnavailable("projection_stale")
        # 两跳搜索分两次读取，同一个业务快照内不能拼接两代投影。
        snapshot_key = (session.get_transaction(), seed["id"], revision, snapshot["generation"])
        previous = session.info.get("search_projection")
        if depth == 2 and previous and previous[:2] == snapshot_key[:2] and previous != snapshot_key:
            raise Neo4jUnavailable("projection_changed")
        if len(snapshot["paths"]) > path_limit:
            raise Neo4jUnavailable("search_path_limit")

        yield snapshot

        # Neo4j 的读已提交可能在遍历时遇到重建；两个库的版本均须仍然匹配。
        state = tx.run("""
            MATCH (state:WikiProjectionState {source: $source})
            RETURN state.revision AS revision, state.generation AS generation
        """, source=PROJECTION_SOURCE).single()
        if (state is None or state["revision"] != revision or state["generation"] != snapshot["generation"]
                or projection_revision(session) != revision):
            raise Neo4jUnavailable("projection_changed")
        if depth == 1:
            session.info["search_projection"] = snapshot_key


def _validated_hits(session, snapshot, seed, depth):
    paths = snapshot["paths"]
    record_versions = {seed["record_id"]: snapshot["seed_version"]}
    relation_ids = set()
    source_ids = {seed["id"]}
    for path in paths:
        records, edges = path["records"], path["edges"]
        if len(records) != depth + 1 or len(edges) != depth or records[0][0] != seed["record_id"]:
            raise ValueError("path")
        if len({record_id for record_id, _ in records}) != len(records):
            raise ValueError("path records")
        for record_id, version in records:
            if type(record_id) is not str or type(version) is not int:
                raise ValueError("record identity")
            if record_versions.setdefault(record_id, version) != version:
                raise ValueError("record version")
        for edge in edges:
            evidence = edge["evidence"]
            if type(edge["id"]) is not str or not isinstance(evidence, list) or any(
                type(source_id) is not str for source_id in evidence
            ):
                raise ValueError("relation evidence")
            relation_ids.add(edge["id"])
            source_ids.update(evidence)

    records = dict(session.execute(select(Record.id, Record.version).where(
        Record.id.in_(record_versions), Record.archived.is_(False), Record.deleted_at.is_(None),
    )).all())
    if records != record_versions:
        raise Neo4jUnavailable("projection_stale")
    relations = {relation.id: relation for relation in session.scalars(
        select(Relation).where(Relation.id.in_(relation_ids)).execution_options(populate_existing=True)
    )} if relation_ids else {}
    sources = {source.id: (source, title, kind) for source, title, kind in session.execute(
        select(Source, Record.title, Record.kind).join(Record, Record.id == Source.record_id).where(
            Source.id.in_(source_ids), Record.archived.is_(False), Record.deleted_at.is_(None),
            source_in_version(Record.version),
        ).execution_options(populate_existing=True)
    )}
    if sources.keys() != source_ids or relations.keys() != relation_ids:
        raise Neo4jUnavailable("projection_stale")
    if sources[seed["id"]][0].record_id != seed["record_id"]:
        raise Neo4jUnavailable("search_seed_changed")

    hits = {}
    for path in paths:
        path_records = [record_id for record_id, _ in path["records"]]
        supported = True
        for index, edge in enumerate(path["edges"]):
            left, right = path_records[index:index + 2]
            relation = relations[edge["id"]]
            if (
                (relation.record_id, relation.target_id) != (edge["owner"], edge["target"])
                or {relation.record_id, relation.target_id} != {left, right}
                or relation.feedback == "ignored" or relation.feedback != edge["feedback"]
                or relation.kind != edge["kind"]
                or [item["source_id"] for item in relation.evidence] != edge["evidence"]
            ):
                raise Neo4jUnavailable("projection_invalid")

            owned = {left: set(), right: set()}
            for item in relation.evidence:
                source = sources[item["source_id"]][0]
                quote = item.get("quote")
                if quote and not contains_quote(source.text, quote):
                    raise Neo4jUnavailable("projection_invalid")
                if source.record_id not in owned:
                    raise Neo4jUnavailable("projection_invalid")
                owned[source.record_id].add(source.id)
            # 第一条边须引用实际命中的片段。桥接资料在两条关联上均须有证据。
            if not owned[left] or not owned[right] or index == 0 and seed["id"] not in owned[left]:
                supported = False

        if supported:
            # 每份资料保留一条已核实证据，候选容量按资料分配。
            target = path_records[-1]
            source, title, kind = sources[min(owned[target])]
            hits.setdefault(target, {
                "id": source.id, "record_id": source.record_id, "record_title": title,
                "record_kind": kind, "text": source.text, "locator": source.locator, "score": 0.0,
            })
    return hits


def evidence_for_hop(session: Session, seed: dict, depth: int, limit: int) -> list[dict]:
    """返回该片段沿恰好 depth 跳关联得到的已核实证据。"""
    if depth not in (1, 2):
        raise ValueError("搜索只支持一跳或两跳关联")
    if limit <= 0:
        return []
    try:
        with _read_paths(session, seed, depth) as snapshot:
            hits = _validated_hits(session, snapshot, seed, depth)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise Neo4jUnavailable("projection_invalid") from exc
    return list(hits.values())[:limit]
