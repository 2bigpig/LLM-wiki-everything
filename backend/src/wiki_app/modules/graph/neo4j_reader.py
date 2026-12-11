"""从当前 Neo4j 投影读取单跳邻居，复用 PostgreSQL 的公共图谱响应组装。"""

from collections import Counter, defaultdict
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from wiki_app.config import get_settings
from wiki_app.integrations.neo4j import Neo4jUnavailable, read_transaction
from wiki_app.models import Relation
from wiki_app.modules.graph.outbox import projection_revision
from wiki_app.modules.graph.projection import PROJECTION_SOURCE
from wiki_app.modules.graph.service import graph_data, graph_edge

_STATE = """
MATCH (state:WikiProjectionState {source: $source})
RETURN state.revision AS revision, state.generation AS generation
"""


class GraphReadSkipped(Neo4jUnavailable):
    """查询在约定的 Neo4j 读取范围外，或当前投影无法匹配业务快照。"""


def _projected_rows(revision: str, identifiers: list[str]):
    config = get_settings()
    with read_transaction() as tx:
        # 一次查询取得版本、根节点及邻居。保留无边根节点，区分空结果和投影缺失。
        snapshot = tx.run("""
            MATCH (state:WikiProjectionState {source: $source, revision: $revision})
            WITH state.generation AS generation
            CALL (generation) {
                UNWIND $identifiers AS id
                MATCH (root:Record {id: id, _source: $source, _generation: generation})
                OPTIONAL MATCH (root)-[edge:CAPTURES|BELONGS_TO|CITES|RELATED]-(other)
                WHERE edge._source = $source AND edge._generation = generation
                  AND other._source = $source AND other._generation = generation
                  AND (type(edge) = 'RELATED' OR startNode(edge) = root)
                WITH root, edge, other LIMIT $limit
                RETURN collect({
                    root: root.id, captures: root.capture_candidates, topics: root.topic_candidates,
                    relations: root.relation_candidates, expected: root.projected_neighbors,
                    kind: type(edge), other: other.id,
                    metadata: properties(edge)
                }) AS rows
            }
            RETURN generation, rows
        """, identifiers=identifiers, source=PROJECTION_SOURCE, revision=revision,
            limit=config.graph_max_edges + len(identifiers) + 1).single()
        if snapshot is None:
            raise GraphReadSkipped("projection_stale")
        roots = {row["root"]: row for row in snapshot["rows"]}
        rows = [row for row in snapshot["rows"] if row["kind"] is not None]
        if len(rows) > config.graph_max_edges:
            raise GraphReadSkipped("edge_limit")
        counts = Counter(row["root"] for row in rows)
        if set(roots) != set(identifiers) or any(
            any(type(root[key]) is not int or root[key] < 0 for key in ("captures", "topics", "relations", "expected"))
            or counts[identifier] != root["expected"] for identifier, root in roots.items()
        ):
            raise Neo4jUnavailable("projection_incomplete")
        if any(root["captures"] > config.graph_max_nodes or root["topics"] > config.graph_max_nodes
               or root["relations"] > config.graph_max_edges for root in roots.values()):
            raise GraphReadSkipped("degree_limit")
        # Neo4j 默认读已提交。期间发生重建时，返回的邻居可能不完整。
        state = tx.run(_STATE, source=PROJECTION_SOURCE).single()
        if state is None or state["generation"] != snapshot["generation"]:
            raise GraphReadSkipped("projection_changed")
    return rows


def _row_order(row):
    data = row["metadata"]
    if row["kind"] == "BELONGS_TO":
        return (0, 0.0, data["reference_id"])
    if row["kind"] == "CITES":
        return (1, -datetime.fromisoformat(data["updated_at"]).timestamp(), row["other"])
    return (2, -datetime.fromisoformat(data["created_at"]).timestamp(), data["relation_id"])


def _values(metadata, key, expected_type):
    values = metadata[key]
    if not isinstance(values, list) or any(type(value) is not expected_type for value in values):
        raise ValueError(key)
    return values


def _validated_rows(rows):
    for row in rows:
        try:
            kind = row["kind"]
            data = row["metadata"]
            if not isinstance(row["other"], str):
                raise ValueError("other")
            if kind == "CAPTURES":
                inputs = _values(data, "input_ids", str)
                positions = _values(data, "positions", int)
                if not inputs or len(inputs) != len(positions):
                    raise ValueError("positions")
            elif kind == "BELONGS_TO":
                if not isinstance(data["reference_id"], str) or not isinstance(data["feedback"], str):
                    raise ValueError("topic")
                _values(data, "evidence_ids", str)
            elif kind == "CITES":
                _values(data, "evidence_ids", str)
                _row_order(row)
            elif kind == "RELATED":
                if not isinstance(data["relation_id"], str):
                    raise ValueError("relation_id")
                _row_order(row)
            else:
                raise ValueError("relationship")
        except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
            raise Neo4jUnavailable("projection_invalid") from exc
    return rows


def _neighbors(session: Session, seeds: list[str]):
    groups = {seed: [] for seed in seeds}
    rows = _validated_rows(_projected_rows(projection_revision(session), [seed.removeprefix("record:") for seed in seeds]))
    identifiers = {row["metadata"]["relation_id"] for row in rows if row["kind"] == "RELATED"}
    relations = {row.id: row for row in session.scalars(select(Relation).where(Relation.id.in_(identifiers)))} if identifiers else {}
    if set(relations) != identifiers:
        raise GraphReadSkipped("projection_incomplete")

    captures = defaultdict(list)
    citation_counts = defaultdict(int)
    ranked = []
    for row in rows:
        metadata = row["metadata"]
        root = "record:" + row["root"]
        other = row["other"]
        kind = row["kind"]
        if kind == "CAPTURES":
            for position, identifier in zip(metadata["positions"], metadata["input_ids"], strict=True):
                captures[root].append((position, identifier, other))
            continue
        if kind == "BELONGS_TO":
            value = graph_edge(
                root, "topic:" + other, "topic", "主题归属", reference=metadata["reference_id"],
                evidence=[{"source_id": key} for key in metadata["evidence_ids"]],
                feedback=metadata["feedback"], explanation="来自该收藏的主题整理；资源主题仅使用该来源的支持片段。",
            )
        elif kind == "CITES":
            citation_counts[root] += len(metadata["evidence_ids"])
            value = graph_edge(
                root, "wiki:" + other, "citation", "Wiki 引用",
                evidence=[{"source_id": key} for key in metadata["evidence_ids"]],
                explanation="系统事实：Wiki 引用了这次收藏的当前来源。",
            )
        else:
            relation = relations[metadata["relation_id"]]
            value = graph_edge(
                "record:" + relation.record_id, "record:" + relation.target_id,
                "relation", relation.kind, reference=relation.id, evidence=relation.evidence,
                feedback=relation.feedback, explanation=relation.explanation,
            )
        ranked.append((_row_order(row), root, value))
    if any(count > get_settings().graph_max_edges for count in citation_counts.values()):
        raise GraphReadSkipped("citation_limit")
    for root, values in captures.items():
        for _, identifier, other in sorted(values):
            groups[root].append(graph_edge(
                root, "resource:" + other, "capture", "收藏来源", reference=identifier,
                explanation="系统事实：这次收藏包含该内容资源。",
            ))
    for _, root, value in sorted(ranked, key=lambda item: item[0]):
        groups[root].append(value)
    return groups


def graph_data_from_neo4j(session: Session, *, focus=None, q="", hops=None, kinds=None,
                          since=None, until=None, include_archived=False):
    # 保留多跳、跨类型聚焦和带搜索/时间/归档条件的原有查询语义。
    depth = get_settings().graph_default_hops if hops is None else hops
    if depth != 1 or focus and not focus.startswith("record:") or q.strip() or since or until or include_archived:
        raise GraphReadSkipped("query_scope")
    return graph_data(session, focus=focus, hops=hops, kinds=kinds,
                      load_neighbors=lambda seeds: _neighbors(session, seeds))
