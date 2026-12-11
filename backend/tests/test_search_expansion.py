"""验证图谱扩展的回退、排序与接口兼容行为。"""

from contextlib import contextmanager

from fastapi.testclient import TestClient
from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.integrations.neo4j import Neo4jUnavailable
from wiki_app.main import app
from wiki_app.modules.search import expansion


def hit(identifier, record_id):
    """构造隔离的搜索命中，不依赖实际业务资料。"""
    return {"id": identifier, "record_id": record_id, "text": identifier, "score": 1.0}


def enable_graph(configure):
    """让测试配置使用 Neo4j 读取路径。"""
    configure(neo4j={"enabled": True, "read_mode": "neo4j"})
    get_settings.cache_clear()


def read_session(monkeypatch):
    """提供无数据库副作用的图谱读取上下文。"""
    @contextmanager
    def snapshot():
        yield object()

    monkeypatch.setattr(db, "read_snapshot", snapshot)


def test_hop_zero_and_exact_identifier_skip_graph(configure, monkeypatch):
    enable_graph(configure)
    items = [hit("seed", "r1"), hit("other", "r2")]
    monkeypatch.setattr(expansion, "evidence_for_hop", lambda *args: (_ for _ in ()).throw(AssertionError()))

    unchanged, graph = expansion.expand_search("a normal query", items, 5, 0)
    assert unchanged is items
    assert graph == {"status": "skipped", "hops": 0}

    unchanged, graph = expansion.expand_search("QAWIKI-731", items, 5, 2)
    assert unchanged is items
    assert graph["status"] == "skipped"


def test_first_hop_failure_returns_original_rank(configure, monkeypatch):
    enable_graph(configure)
    read_session(monkeypatch)
    items = [hit("seed", "r1"), hit("rank-two", "r2"), hit("rank-three", "r3")]

    def fail(*args):
        raise Neo4jUnavailable("offline")

    monkeypatch.setattr(expansion, "evidence_for_hop", fail)
    result, graph = expansion.expand_search("ordinary query", items, 5, 1)
    assert result == items
    assert result is items
    assert graph == {"status": "fallback", "hops": 0, "attempted_hops": 1}


def test_adaptive_second_hop_failure_returns_original_rank(configure, monkeypatch):
    enable_graph(configure)
    read_session(monkeypatch)
    items = [hit("seed", "r1"), hit("rank-two", "r2"), hit("rank-three", "r3")]
    calls = []

    def evidence(_session, _seed, depth, _limit):
        calls.append(depth)
        if depth == 1:
            return [hit("nearby", "r2")]
        raise Neo4jUnavailable("offline on second hop")

    monkeypatch.setattr(expansion, "evidence_for_hop", evidence)
    result, graph = expansion.expand_search("ordinary query", items, 5, 2)
    assert result == items
    assert result is items
    assert calls == [1, 2]
    assert graph == {"status": "fallback", "hops": 0, "attempted_hops": 2}


def test_adaptive_hop_threshold_and_duplicate_suppression(configure, monkeypatch):
    enable_graph(configure)
    read_session(monkeypatch)
    seed, original, other = hit("seed", "r1"), hit("original", "r2"), hit("original-three", "r3")
    items = [seed, original, other]
    calls = []

    def one_record(_session, _seed, depth, _limit):
        calls.append(depth)
        return [hit("new-r2", "r2"), hit("duplicate-r2", "r2")] if depth == 1 else [
            hit("new-r3", "r3"), hit("duplicate-r3", "r3")
        ]

    monkeypatch.setattr(expansion, "evidence_for_hop", one_record)
    result, graph = expansion.expand_search("ordinary query", items, 5, 2)
    assert calls == [1, 2]
    assert [item["id"] for item in result] == ["seed", "new-r2", "new-r3", "original", "original-three"]
    assert [item["graph_hops"] for item in result[1:3]] == [1, 2]
    assert graph == {"status": "expanded", "hops": 2, "promoted": 2}

    calls.clear()

    def two_records(_session, _seed, depth, _limit):
        calls.append(depth)
        return [hit("r2-hit", "r2"), hit("r3-hit", "r3")]

    monkeypatch.setattr(expansion, "evidence_for_hop", two_records)
    result, graph = expansion.expand_search("ordinary query", items, 5, 2)
    assert calls == [1]
    assert [item["id"] for item in result] == ["seed", "r2-hit", "r3-hit", "original", "original-three"]
    assert graph == {"status": "expanded", "hops": 1, "promoted": 2}


def test_search_api_keeps_additive_fields_limit_and_semantic_on_graph_outage(monkeypatch, configure, environment):
    enable_graph(configure)
    configure(search={"search_api_limit": 4})
    get_settings.cache_clear()
    items = [hit("seed", "r1"), hit("second", "r2")]
    retrieved_limits = []
    monkeypatch.setattr("wiki_app.main.retrieve", lambda query, limit, warnings: retrieved_limits.append(limit) or items)
    monkeypatch.setattr("wiki_app.modules.model_management.service.public_status",
                        lambda _session: {"embeddings": True})

    def fail(*args):
        raise Neo4jUnavailable("offline")

    monkeypatch.setattr(expansion, "evidence_for_hop", fail)
    read_session(monkeypatch)
    with TestClient(app) as client:
        response = client.get("/api/search", params={"q": "ordinary query", "limit": 20})

    assert response.status_code == 200
    body = response.json()
    assert retrieved_limits == [4]
    assert body["items"] == items
    assert body["semantic"] is True
    assert body["warnings"] == ["图谱证据暂不可用，已返回原搜索结果。"]
    assert body["search_graph"] == {"status": "fallback", "hops": 0, "attempted_hops": 1}
