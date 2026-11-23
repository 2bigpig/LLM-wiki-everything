"""图谱详情只读验收：使用TEST_DATABASE_URL的隔离schema，不联网或调用LLM。"""

import io
from datetime import timedelta

from PIL import Image
from sqlalchemy import func, select
from test_capture_graph_review import execute
from test_previews import generate_for
from test_workflow import fake_complete

from wiki_app import db
from wiki_app.integrations.storage import storage_path
from wiki_app.models import Record, RecordPreview, Source, now
from wiki_app.modules.library import previews
from wiki_app.modules.processing import graph


def picture(color):
    output = io.BytesIO()
    Image.new("RGB", (96, 48), color).save(output, "PNG")
    return output.getvalue()


def capture(client, files, **values):
    result = client.post("/api/captures", data=values,
                        files=[("files", (name, data, "image/png")) for name, data in files])
    assert result.status_code == 201, result.text
    return client.get("/api/records/" + result.json()["id"]).json()


def resource_detail(client, resource_id, **params):
    response = client.get("/api/graph/nodes/resource/" + resource_id, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_resource_preview_matches_input_not_mixed_record_cover(client, monkeypatch):
    record = capture(client, [("first.png", picture("blue")), ("second.png", picture("gray"))])
    generate_for(record["id"])
    second = next(item for item in record["inputs"] if item["label"] == "second.png")
    # 混合收藏的整体摘要不得作为某一个附件的摘要；只取精确来源摘录。
    with db.transaction() as session:
        session.add(Source(record_id=record["id"], input_id=second["id"], version=1,
                           origin="test", ordinal=0, text="第二张图的独立原文", method="ocr", locator={}))
    monkeypatch.setattr(previews, "generate", lambda *a: (_ for _ in ()).throw(AssertionError("图谱不能生成预览")))
    detail = resource_detail(client, second["resource_id"])
    assert detail["preview"]["label"] == "second.png"
    assert len(detail["previews"]) == 1 and detail["previews"][0]["id"] == second["id"]
    assert detail["summary"] == "第二张图的独立原文" and detail["summary_label"] == "原文摘录"
    assert client.get(detail["preview"]["thumbnail_url"]).status_code == 200
    assert detail["capture_count"] == 1 and detail["media_record_id"] == record["id"]


def test_resource_count_is_complete_when_timeline_is_truncated(client, configure):
    configure(graph={"graph_max_nodes": 10})
    records = [capture(client, [("same.png", picture("blue"))], notes=str(index)) for index in range(12)]
    identifier = next(item["resource_id"] for item in records[-1]["inputs"] if item["kind"] == "file")
    with db.SessionLocal() as session:
        task = session.scalar(select(RecordPreview.id).where(RecordPreview.record_id == records[-2]["id"]))
    previews.generate(task)
    detail = resource_detail(client, identifier)
    assert detail["capture_count"] == 12 and len(detail["timeline"]) == 10 and detail["truncated"]
    assert detail["media_record_id"] == records[-2]["id"] and detail["preview_status"] == "ready"
    client.post("/api/records/" + records[0]["id"] + "/archive")
    assert resource_detail(client, identifier)["capture_count"] == 11
    assert resource_detail(client, identifier, include_archived=True)["capture_count"] == 12


def test_missing_preview_is_unavailable_and_read_does_not_change_tasks(client):
    record = capture(client, [("gone.png", picture("gray"))])
    generate_for(record["id"])
    with db.SessionLocal() as session:
        row = session.scalar(select(RecordPreview).where(RecordPreview.record_id == record["id"]))
        storage_path(row.items[0]["thumbnail_key"]).unlink()
        before = session.scalar(select(func.count()).select_from(RecordPreview))
    detail = resource_detail(client, record["inputs"][0]["resource_id"])
    assert detail["preview"] is None and detail["preview_status"] == "unavailable"
    assert detail["previews"][0]["error_code"] == "preview_missing"
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(RecordPreview)) == before
        assert session.scalar(select(RecordPreview.status)) == "ready"


def test_record_summary_and_all_node_details_keep_existing_contract(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    saved = client.post("/api/captures", data={"text": "Rerank 独立图谱验收。"}).json()
    record = execute(client, saved["id"])
    nodes = client.get("/api/graph?hops=2").json()["nodes"]
    assert {node["kind"] for node in nodes} == {"record", "resource", "topic", "wiki"}
    for node in nodes:
        kind, identifier = node["id"].split(":")
        detail = client.get(f"/api/graph/nodes/{kind}/{identifier}").json()
        assert detail["node"] == node
        assert {"preview", "previews", "preview_status", "summary", "capture_count"} <= detail.keys()
        if kind == "record":
            assert detail["summary"] == record["analyses"][0]["summary"]
            assert detail["timeline"][0]["id"] == saved["id"]
        if kind == "wiki":
            assert detail["content"] and detail["preview"] is None


def test_historical_preview_version_and_other_resource_cannot_leak(client):
    record = capture(client, [("broken.png", b"invalid"), ("good.png", picture("blue"))])
    generate_for(record["id"])
    broken = next(item for item in record["inputs"] if item["label"] == "broken.png")
    with db.transaction() as session:
        current = session.scalar(select(RecordPreview).where(RecordPreview.record_id == record["id"]))
        session.add(RecordPreview(record_id=record["id"], version=0, status="ready", items=current.items))
    detail = resource_detail(client, broken["resource_id"])
    assert detail["preview"] is None and detail["preview_status"] == "unavailable"
    assert len(detail["previews"]) == 1 and detail["previews"][0]["label"] == "broken.png"


def test_overview_graph_revision_tracks_changes_but_not_reads(client):
    def revision():
        response = client.get("/api/overview")
        assert response.status_code == 200
        return response.json()["graph_revision"]

    empty = revision()
    assert revision() == empty
    record = capture(client, [("revision.png", picture("blue"))])
    saved = revision()
    assert saved != empty and revision() == saved
    generate_for(record["id"])
    ready = revision()
    assert ready != saved
    resource_detail(client, record["inputs"][0]["resource_id"])
    assert revision() == ready
    client.post("/api/records/" + record["id"] + "/archive")
    assert revision() != ready


def test_topic_feedback_updates_revision_only_when_value_changes(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    saved = client.post("/api/captures", data={"text": "Rerank 图谱反馈。"}).json()
    execute(client, saved["id"])
    edge = next(edge for edge in client.get("/api/graph?hops=2").json()["edges"] if edge["kind"] == "topic")
    before = client.get("/api/overview").json()["graph_revision"]
    path = "/api/graph/topics/" + edge["reference_id"]
    assert client.patch(path, json={"feedback": "accepted"}).status_code == 200
    after = client.get("/api/overview").json()["graph_revision"]
    assert after != before
    assert client.patch(path, json={"feedback": "accepted"}).status_code == 200
    assert client.get("/api/overview").json()["graph_revision"] == after


def test_revision_detects_updates_below_the_latest_timestamp(client):
    first = client.post("/api/captures", data={"text": "较早记录"}).json()
    second = client.post("/api/captures", data={"text": "较晚记录"}).json()
    with db.transaction() as session:
        session.get(Record, second["id"]).updated_at = now() + timedelta(days=1)
    before = client.get("/api/overview").json()["graph_revision"]
    with db.transaction() as session:
        session.get(Record, first["id"]).title = "原记录已更新"
    assert client.get("/api/overview").json()["graph_revision"] != before
