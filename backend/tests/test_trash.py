from sqlalchemy import select

from wiki_app import db
from wiki_app.models import Attachment, FileRemoval, Record, Source, WikiPage, WikiRepair
from wiki_app.modules.library import trash
from wiki_app.schemas import WikiDrafts


def seed(client):
    # 同一视频两次收藏，模拟不同的实际读取结果；不访问平台或调用厂商。
    ids = [client.post("/api/records", json={"url": "https://example.org/same",
                                            "content": word}).json()["id"] for word in ("第一次", "第二次")]
    with db.transaction() as session:
        sources = [Source(record_id=rid, version=1, origin="body", ordinal=0, text="出处" + rid,
                          method="asr") for rid in ids]
        session.add_all(sources)
        session.flush()
        shared = WikiPage(title="混合", title_key="mixed", generated="原生成结论", personal="个人笔记",
                          source_ids=[s.id for s in sources], version=1)
        single = WikiPage(title="独有", title_key="single", generated="独有结论", personal="保留笔记",
                          source_ids=[sources[0].id], version=1)
        attachment = Attachment(record_id=ids[0], filename="片段.txt", storage_key="uploads/test-trash.txt",
                                media_type="text/plain", size=4, sha256="x" * 64)
        session.add_all([shared, single, attachment])
        session.flush()
        return *ids, sources[0].id, sources[1].id, shared.id, single.id, attachment.id


def test_trash_manual_restore_and_purge(client, environment):
    first, second, removed, kept, shared, single, attachment = seed(client)
    path = "/api/records/" + first
    impact = client.get(path + "/delete-impact").json()
    assert impact["pages"] == 2 and len(impact["other_captures"]) == 1
    assert client.post(path + "/trash", json={"version": 9}).status_code == 409
    for _ in range(2):
        assert client.post(path + "/trash", json={"version": 1}).is_success
    assert client.get(path).status_code == client.get("/api/files/" + attachment).status_code == 404
    assert client.get("/api/sources/" + removed).status_code == 404
    assert all(row["id"] != first for row in client.get("/api/records?archived=true").json()["items"])
    graph = client.get("/api/graph", params={"include_archived": True}).json()
    assert not any(node["id"] == "record:" + first for node in graph["nodes"])
    assert client.get("/api/records/" + second).is_success
    mixed = client.get("/api/wiki/" + shared).json()
    assert mixed["repair"]["status"] == "manual" and mixed["evidence"]["citations"] == []
    only = client.get("/api/wiki/" + single).json()
    assert only["body"] == {"kind": "empty"} and only["personal"] == "保留笔记"
    assert client.post("/api/wiki/" + shared + "/repair").json()["status"] == "queued"
    assert client.post("/api/trash/" + first + "/restore").is_success
    assert client.get(path).is_success and client.get("/api/wiki/" + shared).json()["repair"] is None
    assert client.get("/api/wiki/" + single).json()["body"]["markdown"] == "独有结论"
    assert client.post(path + "/trash", json={"version": 3}).is_success
    entry = client.get("/api/trash").json()["items"][0]
    file = environment / "uploads/test-trash.txt"
    file.parent.mkdir(exist_ok=True)
    file.write_text("test")
    assert client.delete("/api/trash/" + first + "?version=1").status_code == 409
    assert client.delete("/api/trash/" + first, params={"version": entry["version"]}).is_success
    with db.transaction() as session:
        assert session.get(Record, first) is None and session.get(Source, kept)
        assert session.scalar(select(FileRemoval.storage_key)) == "uploads/test-trash.txt"
        trash.remove_files(session, 10)
    assert not file.exists()
    assert client.get("/api/trash").json()["total"] == 0


def test_wiki_retains_only_independently_supported_passages(client):
    first, _, removed, kept, shared, legacy, _ = seed(client)
    with db.transaction() as session:
        page = session.get(WikiPage, shared)
        page.sections = [
            {"heading": "RAG 导读", "content": "联合证据结论", "source_ids": [removed, kept]},
            {"heading": "RAG 导读", "content": "独立证据结论", "source_ids": [kept]},
        ]
        page.generated = "联合证据结论\n\n独立证据结论"
    path = f"/api/wiki/{shared}"
    assert "联合证据结论" in client.get(path).text
    assert client.get(f"/api/wiki/{legacy}").json()["body"]["markdown"] == "独有结论"
    assert client.post(f"/api/records/{first}/trash", json={"version": 1}).is_success
    for content in (client.get(path).text, client.get(path + "/export").text):
        assert "独立证据结论" in content and "联合证据结论" not in content
    assert client.get(f"/api/wiki/{legacy}").json()["body"] == {"kind": "empty"}
    assert client.get(f"{path}/citations/{removed}").json()["code"] == "citation_unavailable"
    assert client.get(f"{path}/citations/{kept}").json()["source_id"] == kept
    assert client.post(f"/api/trash/{first}/restore").is_success
    assert "联合证据结论" in client.get(path).text


def test_incorrect_auto_repair_and_late_write(client, monkeypatch):
    first, _, _, kept, shared, _, _ = seed(client)
    path = "/api/records/" + first
    monkeypatch.setattr(trash, "revision_config", lambda *_: {})
    def answer(*args, **kwargs):
        assert [s["id"] for s in args[4]["sources"]] == [kept]
        return WikiDrafts.model_validate({"pages": [{"page_id": shared, "title": "混合", "sections": [
            {"heading": "复核", "content": "剩余证据支持的结论", "source_ids": [kept]}]}]})
    def restore_during_request(*args, **kwargs):
        result = answer(*args, **kwargs)
        assert client.post("/api/trash/" + first + "/restore").is_success
        return result
    monkeypatch.setattr(trash.llm, "request", restore_during_request)
    assert client.post(path + "/trash", json={"version": 1, "incorrect": True}).is_success
    trash.repair(shared)
    assert client.get("/api/wiki/" + shared).json()["body"]["markdown"] == "原生成结论"
    monkeypatch.setattr(trash.llm, "request", answer)
    assert client.post(path + "/trash", json={"version": 3, "incorrect": True}).is_success
    trash.repair(shared)
    trash.repair(shared)
    wiki = client.get("/api/wiki/" + shared).json()
    passage = wiki["body"]["sections"][0]["paragraphs"][0]
    assert passage["markdown"] == "剩余证据支持的结论" and passage["citation_ids"] == [kept]
    assert wiki["personal"] == "个人笔记" and wiki["version"] == 2
    with db.SessionLocal() as session:
        assert session.get(WikiRepair, shared) is None


def test_repair_queue_obeys_window_and_budget(client, monkeypatch):
    import asyncio
    import sys
    from datetime import timedelta

    import procrastinate
    import pytest

    from wiki_app.config import get_settings
    from wiki_app.models import now
    from wiki_app.modules.model_management import budget, scheduling
    from wiki_app.queue_lifecycle import enqueue_once
    from wiki_app.queue_schema import upgrade_queue

    if db.engine.dialect.name != "postgresql":
        pytest.skip("验证真实 PostgreSQL 队列")
    first, _, _, _, shared, _, _ = seed(client)
    assert client.post(f"/api/records/{first}/trash", json={"version": 1, "incorrect": True}).is_success
    queue = procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=get_settings().postgres_dsn))

    @queue.task(queue="pipeline")
    def process(page_id):
        trash.repair(page_id)

    async def check():
        async with queue.open_async():
            await queue.schema_manager.apply_schema_async()
            upgrade_queue(get_settings().postgres_dsn)
            def enqueue():
                return enqueue_once(process, f"wiki-repair:{shared}", model=WikiRepair,
                                    identifier=shared, status="queued", argument="page_id")
            assert enqueue() and enqueue() is None
            item = await queue.job_manager.fetch_job(["pipeline"], worker_id=None)
            assert item.task_kwargs == {"page_id": shared}
            monkeypatch.setattr(scheduling, "is_open", lambda *_: False)
            process(**item.task_kwargs)
            with db.transaction() as session:
                assert session.get(WikiRepair, shared).status == "waiting_schedule"
                assert not trash.pending_repairs(session, 10)
            monkeypatch.setattr(scheduling, "is_open", lambda *_: True)
            with db.transaction() as session:
                assert trash.pending_repairs(session, 10) == [shared]
            monkeypatch.setattr(trash, "revision_config", lambda *_: {})
            def exhausted(*args, **kwargs):
                raise budget.DailyBudgetExceeded(now() + timedelta(days=1))
            monkeypatch.setattr(trash.llm, "request", exhausted)
            process(**item.task_kwargs)
            with db.transaction() as session:
                assert session.get(WikiRepair, shared).status == "budget_exceeded"
                monkeypatch.setattr(budget, "status", lambda *_: {"blocked": True})
                assert not trash.pending_repairs(session, 10)
                monkeypatch.setattr(budget, "status", lambda *_: {"blocked": False})
                assert trash.pending_repairs(session, 10) == [shared]
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None) as runner:
        runner.run(check())
