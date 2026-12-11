"""Build and write the rebuildable Neo4j graph projection."""

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.integrations.neo4j import Neo4jUnavailable, get_driver
from wiki_app.models import (
    CaptureInput,
    Record,
    RecordTopic,
    Relation,
    Resource,
    Source,
    Topic,
    WikiPage,
)
from wiki_app.modules.capture.evidence import active_source_ids
from wiki_app.modules.capture.topic_aliases import CANONICAL_KEYS, TOPIC_NAMES, topic_id
from wiki_app.modules.graph.outbox import projection_revision
from wiki_app.modules.graph.service import valid_evidence
from wiki_app.modules.knowledge.discovery import wiki_link_relations
from wiki_app.modules.knowledge.service import current_page_source_ids

PROJECTION_SOURCE = "llm-wiki"
_REBUILD_LOCK = 81020261210


@dataclass(frozen=True)
class NodeRow:
    kind: str
    identifier: str
    properties: dict


@dataclass(frozen=True)
class EdgeRow:
    kind: str
    source: str
    target: str
    key: str
    properties: dict


@dataclass(frozen=True)
class GraphProjection:
    generation: str
    nodes: tuple[NodeRow, ...]
    edges: tuple[EdgeRow, ...]


def _node(kind: str, identifier: str, /, **properties) -> NodeRow:
    # 节点类别按位置传入，资源自身的 kind 保留在节点属性中。
    return NodeRow(kind, identifier, properties)


def _edge(kind: str, source: str, target: str, reference: str = "", **properties) -> EdgeRow:
    key = ":".join((kind, source, target, reference))
    return EdgeRow(kind, source, target, key, properties)


def _record_visible(record: Record) -> bool:
    return not record.archived and record.deleted_at is None


def build_projection(session: Session, generation: str | None = None) -> GraphProjection:
    generation = generation or uuid4().hex
    records = list(session.scalars(select(Record).where(Record.deleted_at.is_(None))))
    visible_records = {record.id: record for record in records if _record_visible(record)}
    nodes: dict[tuple[str, str], NodeRow] = {}
    edges: dict[str, EdgeRow] = {}

    for record in visible_records.values():
        nodes[("record", record.id)] = _node(
            "record", record.id, title=record.title, version=record.version,
            created_at=record.created_at.isoformat(), capture_candidates=0,
            topic_candidates=0, relation_candidates=0, projected_neighbors=0,
        )

    inputs = list(session.scalars(
        select(CaptureInput).join(Record, Record.id == CaptureInput.record_id).where(
            CaptureInput.version == Record.version,
            CaptureInput.included.is_(True), CaptureInput.origin != "notes",
            Record.id.in_(visible_records), *(
                [Record.deleted_at.is_(None), Record.archived.is_(False)]
            ),
        )
    ))
    resource_ids = {item.resource_id for item in inputs}
    resources = list(session.scalars(select(Resource).where(Resource.id.in_(resource_ids)))) if resource_ids else []
    for resource in resources:
        nodes[("resource", resource.id)] = _node(
            "resource", resource.id, kind=resource.kind, label=resource.label, url=resource.url or "",
        )
    inputs_by_id = {item.id: item for item in inputs}
    records_by_resource: dict[str, list[Record]] = defaultdict(list)
    capture_inputs: dict[tuple[str, str], list[str]] = defaultdict(list)
    for item in inputs:
        source = f"record:{item.record_id}"
        target = f"resource:{item.resource_id}"
        capture_inputs[(source, target)].append(item.id)
        nodes[("record", item.record_id)].properties["capture_candidates"] += 1
        records_by_resource[item.resource_id].append(visible_records[item.record_id])
    for (source, target), input_ids in capture_inputs.items():
        value = _edge("CAPTURES", source, target, input_ids=input_ids,
                      positions=[inputs_by_id[item_id].position for item_id in input_ids])
        edges[value.key] = value
    for resource_id, values in records_by_resource.items():
        ordered = sorted({record.id: record for record in values}.values(), key=lambda item: (item.created_at, item.id))
        for previous, current in zip(ordered, ordered[1:], strict=False):
            value = _edge("RECAPTURED", f"record:{previous.id}", f"record:{current.id}", resource_id,
                          resource_id=resource_id)
            edges[value.key] = value

    source_ids = set()
    links = list(session.scalars(
        select(RecordTopic).join(Record, Record.id == RecordTopic.record_id).where(
            RecordTopic.active.is_(True), RecordTopic.feedback != "ignored",
            RecordTopic.version == Record.version, Record.id.in_(visible_records),
        )
    ))
    source_ids.update(source_id for link in links for source_id in link.source_ids)
    relations = list(session.scalars(select(Relation).where(
        Relation.feedback != "ignored",
        or_(Relation.record_id.in_(visible_records), Relation.target_id.in_(visible_records)),
    )))
    source_ids.update(item["source_id"] for relation in relations for item in relation.evidence)
    pages = list(session.scalars(select(WikiPage)))
    source_ids.update(page_source_id for page in pages for page_source_id in page.source_ids)
    source_ids.update(
        source_id
        for page in pages
        for section in (page.sections or [])
        if isinstance(section, dict)
        for source_id in section.get("source_ids", [])
    )
    active = active_source_ids(session, source_ids)
    sources = {
        source.id: source for source in session.scalars(select(Source).where(Source.id.in_(active)))
    }

    topic_nodes: dict[str, set[str]] = defaultdict(set)
    for link in links:
        if link.scope == "record":
            nodes[("record", link.record_id)].properties["topic_candidates"] += 1
        evidence = [{"source_id": source_id} for source_id in link.source_ids]
        if (evidence or link.scope != "record") and not valid_evidence(session, evidence):
            continue
        topic = session.get(Topic, link.topic_id)
        if not topic:
            continue
        canonical = CANONICAL_KEYS.get(topic.name_key, topic.name_key)
        canonical_id = topic_id(canonical) if canonical in TOPIC_NAMES else topic.id
        topic_nodes[canonical_id].add(topic.name)
        source_node = f"record:{link.record_id}"
        if link.scope != "record":
            item = inputs_by_id.get(link.scope)
            if not item:
                continue
            source_node = f"resource:{item.resource_id}"
        edge = _edge(
            "BELONGS_TO", source_node, f"topic:{canonical_id}", link.id,
            reference_id=link.id, feedback=link.feedback, evidence_ids=list(link.source_ids),
            record_version=link.version,
        )
        edges[edge.key] = edge
    for identifier, aliases in topic_nodes.items():
        canonical = next((name for name in TOPIC_NAMES if topic_id(name) == identifier), identifier)
        nodes[("topic", identifier)] = _node(
            "topic", identifier, name=TOPIC_NAMES.get(canonical, (canonical,))[0],
            aliases=sorted(aliases),
        )

    for relation in relations:
        endpoints = {relation.record_id, relation.target_id}
        for record_id in endpoints & visible_records.keys():
            nodes[("record", record_id)].properties["relation_candidates"] += 1
        if not endpoints <= visible_records.keys() or not valid_evidence(session, relation.evidence):
            continue
        edge = _edge(
            "RELATED", f"record:{relation.record_id}", f"record:{relation.target_id}", relation.id,
            relation_id=relation.id, relation_kind=relation.kind, feedback=relation.feedback,
            created_at=relation.created_at.isoformat(),
            evidence_ids=[item["source_id"] for item in relation.evidence],
        )
        edges[edge.key] = edge

    readable_pages = {}
    for page in pages:
        ids = current_page_source_ids(page, active)
        if ids:
            readable_pages[page.id] = page
            nodes[("wiki", page.id)] = _node(
                "wiki", page.id, title=page.title, version=page.version,
            )
            citations: dict[tuple[str, str], list[str]] = defaultdict(list)
            for source_id in page.source_ids:
                if source_id not in ids:
                    continue
                source = sources.get(source_id)
                if source and source.record_id in visible_records:
                    citations[(f"record:{source.record_id}", f"wiki:{page.id}")].append(source_id)
            for (source_node, target_node), evidence_ids in citations.items():
                edge = _edge(
                    "CITES", source_node, target_node,
                    evidence_ids=sorted(evidence_ids), wiki_version=page.version,
                    updated_at=page.updated_at.isoformat(),
                )
                edges[edge.key] = edge

    for page_id in readable_pages:
        for target_id, direction in wiki_link_relations(session, page_id):
            if direction != "outgoing" or target_id not in readable_pages:
                continue
            edge = _edge("LINKS_TO", f"wiki:{page_id}", f"wiki:{target_id}", page_id,
                         wiki_version=readable_pages[page_id].version)
            edges[edge.key] = edge

    # 根节点保存已发布的一跳边数。读取时即使版本匹配，也能检测缺边。
    for edge in edges.values():
        if edge.kind in ("CAPTURES", "BELONGS_TO", "CITES", "RELATED") and edge.source.startswith("record:"):
            nodes[("record", edge.source.removeprefix("record:"))].properties["projected_neighbors"] += 1
        if edge.kind == "RELATED" and edge.source != edge.target:
            nodes[("record", edge.target.removeprefix("record:"))].properties["projected_neighbors"] += 1
    return GraphProjection(generation, tuple(nodes.values()), tuple(edges.values()))


_LABELS = {
    "record": "Record",
    "resource": "Resource",
    "topic": "Topic",
    "wiki": "WikiPage",
}
_RELATIONSHIPS = ("CAPTURES", "RECAPTURED", "BELONGS_TO", "RELATED", "CITES", "LINKS_TO")


def _run(transaction, query: str, **parameters):
    transaction.run(query, **parameters).consume()


def _reserve_generation(transaction):
    # 序号由 Neo4j 持久化。PostgreSQL 重启或恢复后不会复用旧序号。
    return transaction.run("""
        MERGE (state:WikiProjectionState {source: $source})
        SET state.issued_order = coalesce(state.issued_order, state.write_order, 0) + 1
        RETURN state.issued_order AS write_order, state.revision AS revision
    """, source=PROJECTION_SOURCE).single(strict=True)


def _write_generation(transaction, projection: GraphProjection, revision: str, write_order: int):
    # Neo4j 持有自己的写锁，因此 PostgreSQL 连接丢失后旧任务也不能覆盖新快照。
    state = transaction.run("""
        MATCH (state:WikiProjectionState {source: $source})
        SET state.fence = coalesce(state.fence, 0) + 1
        RETURN state.issued_order AS issued_order, state.write_order AS write_order
    """, source=PROJECTION_SOURCE).single(strict=True)
    if state["write_order"] == write_order:
        return False
    if state["issued_order"] != write_order:
        raise Neo4jUnavailable("本次图谱重建已被更新的任务替代。")
    for kind, label in _LABELS.items():
        rows = [
            {"id": node.identifier, "properties": node.properties}
            for node in projection.nodes if node.kind == kind
        ]
        if rows:
            _run(transaction, f"""
                UNWIND $rows AS row
                MERGE (node:{label} {{id: row.id}})
                SET node += row.properties,
                    node._source = $source,
                    node._generation = $generation
            """, rows=rows, source=PROJECTION_SOURCE, generation=projection.generation)
    for kind in _RELATIONSHIPS:
        rows = [
            {"source": edge.source.split(":", 1)[1], "target": edge.target.split(":", 1)[1],
             "key": edge.key, "properties": edge.properties,
             "source_kind": edge.source.split(":", 1)[0], "target_kind": edge.target.split(":", 1)[0]}
            for edge in projection.edges if edge.kind == kind
        ]
        for source_kind, source_label in _LABELS.items():
            for target_kind, target_label in _LABELS.items():
                selected = [row for row in rows if row["source_kind"] == source_kind
                            and row["target_kind"] == target_kind]
                if not selected:
                    continue
                _run(transaction, f"""
                    UNWIND $rows AS row
                    MATCH (source:{source_label} {{id: row.source}})
                    MATCH (target:{target_label} {{id: row.target}})
                    MERGE (source)-[edge:{kind} {{key: row.key}}]->(target)
                    SET edge += row.properties,
                        edge._source = $source,
                        edge._generation = $generation
                """, rows=selected, source=PROJECTION_SOURCE, generation=projection.generation)
    _run(transaction, """
        MATCH ()-[edge]->()
        WHERE edge._source = $source AND edge._generation <> $generation
        DELETE edge
    """, source=PROJECTION_SOURCE, generation=projection.generation)
    _run(transaction, """
        MATCH (node)
        WHERE node._source = $source AND node._generation <> $generation
        DETACH DELETE node
    """, source=PROJECTION_SOURCE, generation=projection.generation)
    _run(transaction, """
        MATCH (state:WikiProjectionState {source: $source})
        SET state.revision = $revision, state.write_order = $write_order,
            state.generation = $generation
    """, source=PROJECTION_SOURCE, revision=revision, write_order=write_order,
         generation=projection.generation)
    return True


@contextmanager
def _projection_connection():
    # 同一连接同时持锁和读快照，多个 Worker 等锁时也不会耗尽两份连接。
    with db.engine.connect() as connection:
        connection.exec_driver_sql("SELECT pg_advisory_lock(%s)", (_REBUILD_LOCK,))
        try:
            connection.commit()
            yield connection
        finally:
            if not connection.invalidated:
                try:
                    connection.rollback()
                    connection.exec_driver_sql("SELECT pg_advisory_unlock(%s)", (_REBUILD_LOCK,))
                except Exception:
                    connection.invalidate()
                    raise


def rebuild(*, force: bool = True):
    driver = get_driver()
    if driver is None:
        raise Neo4jUnavailable("Neo4j 未启用。")
    settings = get_settings()
    # 手动回填和 Worker 共用顺序。先拿锁和序号，再打开只读快照。
    with _projection_connection() as source, driver.session(database=settings.neo4j.database) as target:
        _run(target, """
            CREATE CONSTRAINT llm_wiki_projection_source IF NOT EXISTS
            FOR (state:WikiProjectionState) REQUIRE state.source IS UNIQUE
        """)
        reserved = target.execute_write(_reserve_generation)
        with Session(source.execution_options(isolation_level="REPEATABLE READ", postgresql_readonly=True)) as session:
            revision = projection_revision(session)
            if not force and reserved["revision"] == revision:
                return {"applied": False}
            projection = build_projection(session)
        for kind, label in _LABELS.items():
            _run(target, f"""
                CREATE CONSTRAINT llm_wiki_{kind}_id IF NOT EXISTS
                FOR (node:{label}) REQUIRE node.id IS UNIQUE
            """)
        applied = target.execute_write(_write_generation, projection, revision, reserved["write_order"])
    return {
        "generation": projection.generation,
        "nodes": len(projection.nodes),
        "edges": len(projection.edges),
        "applied": applied,
    }
