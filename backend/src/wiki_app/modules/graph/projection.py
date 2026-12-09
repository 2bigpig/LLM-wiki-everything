"""Build and write the rebuildable Neo4j graph projection."""

from collections import defaultdict
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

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
from wiki_app.modules.graph.service import valid_evidence
from wiki_app.modules.knowledge.discovery import wiki_link_relations
from wiki_app.modules.knowledge.service import current_page_source_ids

PROJECTION_SOURCE = "llm-wiki"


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


def _node(kind: str, identifier: str, **properties) -> NodeRow:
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
            created_at=record.created_at.isoformat(),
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
        records_by_resource[item.resource_id].append(visible_records[item.record_id])
    for (source, target), input_ids in capture_inputs.items():
        value = _edge("CAPTURES", source, target, input_ids=input_ids)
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
        Relation.record_id.in_(visible_records), Relation.target_id.in_(visible_records),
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
        if not valid_evidence(session, relation.evidence):
            continue
        edge = _edge(
            "RELATED", f"record:{relation.record_id}", f"record:{relation.target_id}", relation.id,
            relation_id=relation.id, relation_kind=relation.kind, feedback=relation.feedback,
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
            for source_id in ids:
                source = sources.get(source_id)
                if source and source.record_id in visible_records:
                    citations[(f"record:{source.record_id}", f"wiki:{page.id}")].append(source_id)
            for (source_node, target_node), evidence_ids in citations.items():
                edge = _edge(
                    "CITES", source_node, target_node,
                    evidence_ids=evidence_ids, wiki_version=page.version,
                )
                edges[edge.key] = edge

    for page_id in readable_pages:
        for target_id, direction in wiki_link_relations(session, page_id):
            if direction != "outgoing" or target_id not in readable_pages:
                continue
            edge = _edge("LINKS_TO", f"wiki:{page_id}", f"wiki:{target_id}", page_id,
                         wiki_version=readable_pages[page_id].version)
            edges[edge.key] = edge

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


def _write_generation(transaction, projection: GraphProjection):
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


def write_projection(projection: GraphProjection):
    driver = get_driver()
    if driver is None:
        raise Neo4jUnavailable("Neo4j 未启用。")
    from wiki_app.config import get_settings

    settings = get_settings()
    with driver.session(database=settings.neo4j.database) as session:
        for kind, label in _LABELS.items():
            _run(session, f"""
                CREATE CONSTRAINT llm_wiki_{kind}_id IF NOT EXISTS
                FOR (node:{label}) REQUIRE node.id IS UNIQUE
            """)
        session.execute_write(_write_generation, projection)
    return {
        "generation": projection.generation,
        "nodes": len(projection.nodes),
        "edges": len(projection.edges),
    }


def rebuild(session: Session):
    return write_projection(build_projection(session))
