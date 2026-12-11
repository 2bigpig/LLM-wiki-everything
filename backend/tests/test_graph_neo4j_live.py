"""真实 PostgreSQL 与独立 Neo4j 的回填、事件同步和读取验收。"""

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from urllib.parse import urlsplit

import pytest
from neo4j.exceptions import Neo4jError
from sqlalchemy import select

from wiki_app import db
from wiki_app.integrations.neo4j import Neo4jUnavailable, close_driver, get_driver
from wiki_app.models import (
    GraphProjectionEvent,
    RecordTopic,
    Relation,
    Source,
    Topic,
    WikiPage,
    now,
)
from wiki_app.modules.graph.outbox import event_id_for, recover_failed, request_projection
from wiki_app.modules.graph.projection import (
    NodeRow,
    _reserve_generation,
    _write_generation,
    build_projection,
    rebuild,
)
from wiki_app.modules.knowledge import service as knowledge
from wiki_app.schemas import RelationDraft
from wiki_app.worker import project_graph_event


@pytest.fixture
def neo4j_target(configure, monkeypatch, environment):
    uri, password = os.getenv("TEST_NEO4J_URI"), os.getenv("TEST_NEO4J_PASSWORD")
    if not uri or not password or not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("需要 TEST_DATABASE_URL 和独立测试 Neo4j 的连接信息")
    target = urlsplit(uri)
    monkeypatch.setenv("NEO4J_PASSWORD", password)
    configure(neo4j={"enabled": True, "host": target.hostname, "port": target.port or 7687,
                     "projection_mode": "active", "connect_timeout_seconds": 2})
    close_driver()
    try:
        get_driver().verify_connectivity()
        yield
    finally:
        close_driver()


def _projection_contents():
    driver = get_driver()
    nodes, _, _ = driver.execute_query(
        "MATCH (n {_source: 'llm-wiki'}) RETURN labels(n)[0] AS label, n.id AS id, n.kind AS kind ORDER BY label, id"
    )
    edges, _, _ = driver.execute_query("""
        MATCH (a)-[r {_source: 'llm-wiki'}]->(b)
        RETURN type(r) AS kind, r.key AS key, a.id AS source, b.id AS target,
               r.evidence_ids AS evidence ORDER BY key
    """)
    return [row.data() for row in nodes], [row.data() for row in edges]


def _seed(client):
    records = [
        client.post("/api/records", json={"title": title, "content": "图谱测试来源",
                                          "url": "https://example.com/" + title}).json()["id"]
        for title in ("first", "second")
    ]
    with db.transaction() as session:
        first, second = records
        source = Source(record_id=first, version=1, origin="body", ordinal=0, text="图谱测试来源", method="text")
        topic = Topic(name="Neo4j 验收", name_key="neo4j验收")
        session.add_all([source, topic])
        session.flush()
        session.add_all([
            RecordTopic(record_id=first, version=1, scope="record", topic_id=topic.id,
                        source_ids=[source.id]),
            Relation(record_id=first, target_id=second, kind="extends", explanation="证据方向",
                     evidence=[{"source_id": source.id, "quote": source.text}]),
            WikiPage(title="图谱验收 Wiki", title_key="图谱验收wiki", generated="图谱测试来源",
                     version=1, source_ids=[source.id]),
        ])
    return records


def test_real_projection_backfill_and_read_modes(neo4j_target, client, configure, caplog):
    first, second = _seed(client)
    query = {"focus": "record:" + first}
    baseline = client.get("/api/graph", params=query).json()
    assert {"topic", "citation", "relation", "capture"} <= {edge["kind"] for edge in baseline["edges"]}

    configure(neo4j={"read_mode": "neo4j"})
    assert client.get("/api/graph", params=query).headers["X-Graph-Backend"] == "postgres"
    first_run = rebuild()
    nodes, edges = _projection_contents()
    assert first_run["nodes"] == len(nodes)
    assert first_run["edges"] == len(edges) == len({edge["key"] for edge in edges})
    assert len(nodes) == len({(node["label"], node["id"]) for node in nodes})
    assert any(node["label"] == "Resource" and node["kind"] == "url" for node in nodes)
    assert any(edge["kind"] == "RELATED" and (edge["source"], edge["target"]) == (first, second)
               and edge["evidence"] for edge in edges)
    assert rebuild()["applied"]
    assert _projection_contents() == (nodes, edges)

    with caplog.at_level(logging.INFO, logger="wiki_app.modules.graph.router"):
        configure(neo4j={"read_mode": "shadow"})
        shadow = client.get("/api/graph", params=query)
    assert shadow.headers["X-Graph-Backend"] == "postgres"
    assert shadow.json() == baseline
    assert "影子对账一致" in caplog.text

    configure(neo4j={"read_mode": "neo4j"})
    response = client.get("/api/graph", params=query)
    assert response.headers["X-Graph-Backend"] == "neo4j"
    assert response.json() == baseline
    assert client.get("/api/graph").headers["X-Graph-Backend"] == "neo4j"
    for params in ({"hops": 2}, {"q": "first"}, {"include_archived": True}, {"since": "2020-01-01T00:00:00Z"}):
        assert client.get("/api/graph", params=params).headers["X-Graph-Backend"] == "postgres"

    assert client.post(f"/api/records/{first}/archive").is_success
    assert client.get("/api/graph").headers["X-Graph-Backend"] == "postgres"
    event_id = event_id_for("record", first)
    original_port = urlsplit(os.environ["TEST_NEO4J_URI"]).port or 7687
    configure(neo4j={"port": 1})
    close_driver()
    project_graph_event.func(event_id)
    with db.transaction() as session:
        event = session.get(GraphProjectionEvent, event_id)
        assert event.status == "pending" and event.attempts == 1 and event.error
        # 无需等待实际退避间隔，重启后的消费者按同一到期规则领取。
        event.scheduled_for = now()
    configure(neo4j={"port": original_port})
    close_driver()
    project_graph_event.func(event_id)
    after = client.get("/api/graph")
    assert after.headers["X-Graph-Backend"] == "neo4j"
    assert all(node["id"] != "record:" + first for node in after.json()["nodes"])
    assert client.post(f"/api/records/{first}/archive").is_success
    project_graph_event.func(event_id)
    assert client.get("/api/graph", params=query).json() == baseline
    project_graph_event.func(event_id)
    with db.SessionLocal() as session:
        assert session.get(GraphProjectionEvent, event_id).status == "processed"

    configure(neo4j={"port": 1})
    close_driver()
    failed = client.get("/api/graph", params=query)
    assert failed.headers["X-Graph-Backend"] == "postgres" and failed.json() == baseline
    configure(neo4j={"port": original_port, "read_mode": "postgres"})
    close_driver()
    rolled_back = client.get("/api/graph", params=query)
    assert rolled_back.headers["X-Graph-Backend"] == "postgres" and rolled_back.json() == baseline


def test_failed_and_superseded_writes_leave_the_committed_graph_intact(neo4j_target, client):
    _seed(client)
    rebuild()
    before = _projection_contents()
    with db.read_snapshot() as session:
        stale = build_projection(session)
    with get_driver().session() as session:
        old = session.execute_write(_reserve_generation)["write_order"]
        latest = session.execute_write(_reserve_generation)["write_order"]
        with pytest.raises(Neo4jUnavailable, match="替代"):
            session.execute_write(_write_generation, stale, "superseded", old)
        # Neo4j 属性不能存储字典。事务中已有合法写入时也必须整体回滚。
        broken = replace(stale, nodes=(*stale.nodes, NodeRow("record", "partial", {"title": "partial"}),
                                      NodeRow("resource", "invalid", {"invalid": {"nested": True}})))
        with pytest.raises(Neo4jError):
            session.execute_write(_write_generation, broken, "invalid", latest)
    assert _projection_contents() == before
    assert rebuild()["applied"]
    assert _projection_contents() == before


@pytest.mark.parametrize("action", ["REMOVE edge.positions", "SET edge.positions = 'invalid'", "DELETE edge"])
def test_damaged_projection_falls_back_to_postgres(neo4j_target, client, configure, action):
    first, _ = _seed(client)
    query = {"focus": "record:" + first}
    expected = client.get("/api/graph", params=query).json()
    rebuild()
    configure(neo4j={"read_mode": "neo4j"})
    assert client.get("/api/graph", params=query).headers["X-Graph-Backend"] == "neo4j"

    # 仅破坏独立测试图谱，保留版本标记以模拟投影损坏。
    get_driver().execute_query(
        "MATCH (:Record {id: $id})-[edge:CAPTURES]->() WITH edge LIMIT 1 " + action, id=first,
    )
    response = client.get("/api/graph", params=query)
    assert response.status_code == 200
    assert response.headers["X-Graph-Backend"] == "postgres"
    assert response.json() == expected


def test_neo4j_catches_up_after_a_failed_event_exhausts_retries(neo4j_target, client, configure):
    first, _ = _seed(client)
    rebuild()
    configure(neo4j={"read_mode": "neo4j", "port": 1}, worker={"worker_max_attempts": 1})
    close_driver()
    assert client.post(f"/api/records/{first}/archive").is_success
    event_id = event_id_for("record", first)
    project_graph_event.func(event_id)
    with db.transaction() as session:
        event = session.get(GraphProjectionEvent, event_id)
        assert event.status == "failed"
        assert recover_failed(session, 10) == 0
        event.scheduled_for = now()
    with db.transaction() as session:
        assert recover_failed(session, 10) == 1
    configure(neo4j={"port": urlsplit(os.environ["TEST_NEO4J_URI"]).port or 7687})
    close_driver()
    project_graph_event.func(event_id)
    response = client.get("/api/graph")
    assert response.headers["X-Graph-Backend"] == "neo4j"
    assert all(node["id"] != "record:" + first for node in response.json()["nodes"])
    with db.SessionLocal() as session:
        assert session.get(GraphProjectionEvent, event_id).status == "processed"


def test_concurrent_opposite_relations_both_commit(client, monkeypatch):
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("需要 PostgreSQL 验证事务竞争")
    records = [client.post("/api/records", json={"content": value}).json()["id"]
               for value in ("独立证据第一条", "独立证据第二条")]
    with db.transaction() as session:
        sources = [Source(record_id=identifier, version=1, origin="body", ordinal=0,
                          text=value, method="text")
                   for identifier, value in zip(records, ("独立证据第一条", "独立证据第二条"), strict=True)]
        session.add_all(sources)

    gate = Barrier(2)
    original_request = knowledge.request_projection

    def synchronized_request(session, *args, **kwargs):
        event = original_request(session, *args, **kwargs)
        if not session.info.get("first_projection_request"):
            session.info["first_projection_request"] = True
            gate.wait(timeout=10)
        return event

    monkeypatch.setattr(knowledge, "request_projection", synchronized_request)

    def save(first, second):
        source, target = sources[first], sources[second]
        draft = RelationDraft(
            target_id=target.record_id, kind="extends", explanation="独立方向",
            source_id=source.id, target_source_id=target.id,
            source_quote=source.text, target_quote=target.text,
        )
        with db.transaction() as session:
            knowledge.save_relation(session, source.record_id, draft, {source.id: source},
                                    {target.id: {"record_id": target.record_id, "text": target.text}})

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(save, 0, 1), pool.submit(save, 1, 0)]
        for task in tasks:
            task.result(timeout=15)
    result = client.get("/api/graph").json()
    directions = {(edge["source"], edge["target"]) for edge in result["edges"] if edge["kind"] == "relation"}
    first, second = ["record:" + identifier for identifier in records]
    assert directions == {(first, second), (second, first)}


def test_concurrent_first_request_merges_without_conflict(environment):
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("需要 PostgreSQL 验证事务竞争")
    start = Barrier(2)

    def register(reason):
        with db.transaction() as session:
            start.wait(timeout=5)
            request_projection(session, "record", "fresh", reason=reason)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(register, reason) for reason in ("capture", "topic")]
        for future in futures:
            future.result(timeout=10)
    with db.SessionLocal() as session:
        events = list(session.scalars(select(GraphProjectionEvent)))
    assert len(events) == 1 and set(events[0].payload["reasons"]) == {"capture", "topic"}


def test_search_evidence_requires_anchored_current_sources(neo4j_target, client):
    from wiki_app.modules.graph.search_evidence import evidence_for_hop

    first, bridge, last, unrelated = [
        client.post("/api/records", json={"content": title}).json()["id"]
        for title in ("seed", "bridge", "destination", "unsupported")
    ]
    with db.transaction() as session:
        seed, other_chunk, bridge_entry, bridge_exit, destination, unsupported = [
            Source(record_id=record, version=1, origin="body", ordinal=index, text=value, method="text")
            for index, (record, value) in enumerate((
                (first, "search match"), (first, "other chunk"), (bridge, "bridge entry"),
                (bridge, "bridge exit"), (last, "answer chunk"), (unrelated, "unrelated chunk"),
            ))
        ]
        session.add_all([seed, other_chunk, bridge_entry, bridge_exit, destination, unsupported])
        session.flush()
        for left, right in ((seed, bridge_entry), (bridge_exit, destination), (other_chunk, unsupported)):
            session.add(Relation(record_id=left.record_id, target_id=right.record_id, kind="extends", explanation="test",
                                 evidence=[{"source_id": item.id, "quote": item.text} for item in (left, right)]))
        # 旧的单端证据仍可在图谱查看，搜索扩展需要两端均有当前证据。
        session.add(Relation(record_id=first, target_id=unrelated, kind="complements", explanation="test",
                             evidence=[{"source_id": seed.id, "quote": seed.text}]))
        hit = {"id": seed.id, "record_id": first}
    rebuild()
    with db.read_snapshot() as session:
        assert [row["id"] for row in evidence_for_hop(session, hit, 1, 10)] == [bridge_entry.id]
        assert [row["id"] for row in evidence_for_hop(session, hit, 2, 10)] == [destination.id]
        rebuild()
        with pytest.raises(Neo4jUnavailable, match="projection_changed"):
            evidence_for_hop(session, hit, 2, 10)

    get_driver().execute_query("""
        MATCH (record:Record {id: $id}) SET record.version = record.version + 1
    """, id=bridge)
    with db.read_snapshot() as session, pytest.raises(Neo4jUnavailable, match="projection_stale"):
        evidence_for_hop(session, hit, 2, 10)
