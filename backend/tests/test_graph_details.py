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
from wiki_app.models import (
    Analysis,
    CaptureInput,
    CapturePart,
    Record,
    RecordPreview,
    RecordTopic,
    Relation,
    Source,
    Topic,
    WikiPage,
    now,
)
from wiki_app.modules.capture.topic_aliases import topic_id
from wiki_app.modules.capture.topics import sync_topics
from wiki_app.modules.knowledge.service import title_key
from wiki_app.modules.library import previews
from wiki_app.modules.processing import graph
from wiki_app.schemas import TopicEvidence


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


def test_each_graph_node_has_a_short_and_full_title(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    saved = client.post("/api/records", json={"title": "可辨认的原始标题", "content": "图谱读取四种节点标题。"}).json()
    execute(client, saved["id"])
    suffix = "中的内容版本、证据定位、人工反馈以及旧引用保留方式和完整的验收测试结果分析"
    names = {kind: title + suffix for kind, title in {
        "record": "原始收藏", "resource": "与原始收藏对应的资源标题", "topic": "主题标题",
        "wiki": "如何核对证据？与原始收藏相关的知识页面",
    }.items()}
    with db.transaction() as session:
        session.get(Record, saved["id"]).title = names["record"]
        for part in session.scalars(select(CapturePart).join(CaptureInput).where(CaptureInput.record_id == saved["id"])):
            part.metadata_json = {**part.metadata_json, "title": names["resource"]}
        session.scalar(select(Topic)).name = names["topic"]
        session.scalar(select(WikiPage)).title = names["wiki"]
    nodes = client.get("/api/graph", params={"focus": "record:" + saved["id"]}).json()["nodes"]
    assert {node["kind"] for node in nodes} == names.keys()
    for node in nodes:
        assert node["full_label"] == names[node["kind"]].replace("？", "?")
        assert len(node["label"]) <= 36 and node["label"].endswith("…")
        assert node["full_label"].startswith(node["label"][:-1])
        kind, identifier = node["id"].split(":")
        assert client.get(f"/api/graph/nodes/{kind}/{identifier}").json()["node"] == node


def test_unnamed_resources_use_readable_distinct_names(client):
    response = client.post("/api/captures", data={
        "text": "这段收藏原文描述实验背景。\nhttps://example.com/a\nhttps://example.com/b",
    })
    assert response.status_code == 201
    result = client.get("/api/graph", params={"focus": "record:" + response.json()["id"]}).json()
    labels = {node["label"] for node in result["nodes"] if node["kind"] == "resource"}
    assert "这段收藏原文描述实验背景" in labels
    assert len({label for label in labels if label.startswith("example.com · ")}) == 2


def test_existing_topic_aliases_share_graph_identity_and_keep_feedback_handles(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    saved = client.post("/api/captures", data={"text": "检索与生成的来源可以核对。"}).json()
    record = execute(client, saved["id"])
    source_id = record["sources"][0]["id"]
    old_ids, link_ids = [], []
    with db.transaction() as session:
        for name in ("RAG", "Retrieval-Augmented Generation"):
            alias = Topic(name=name, name_key=title_key(name))
            session.add(alias)
            session.flush()
            link = RecordTopic(record_id=saved["id"], version=1, scope="record", topic_id=alias.id,
                               source_ids=[source_id])
            session.add(link)
            session.flush()
            old_ids.append(alias.id)
            link_ids.append(link.id)

    canonical = "topic:" + topic_id("检索增强生成")
    for name in ("检索增强生成", "retrieval augmented generation", "ＲＡＧ"):
        state = client.get("/api/graph", params={"q": name, "hops": 1}).json()
        topics = [node for node in state["nodes"] if node["kind"] == "topic"]
        assert [(node["id"], node["label"]) for node in topics] == [(canonical, "检索增强生成")]
        assert "RAG" in topics[0]["aliases"]
    for identifier in [*old_ids, canonical.split(":")[1]]:
        detail = client.get("/api/graph/nodes/topic/" + identifier).json()
        assert detail["node"]["id"] == canonical
        state = client.get("/api/graph", params={"focus": "topic:" + identifier}).json()
        assert state["focus"] == canonical
        edge, = [edge for edge in state["edges"] if edge["target"] == canonical]
        assert edge["reference_id"] in link_ids and edge["reference_ids"] == sorted(link_ids)
        assert edge["evidence"] == [{"record_id": saved["id"], "version": 1, "source_id": source_id}]

    feedback_path = "/api/graph/topics/" + link_ids[1]
    grouped = {"feedback": "accepted", "reference_ids": link_ids}
    assert client.patch(feedback_path, json=grouped).status_code == 200
    assert client.patch(feedback_path, json=grouped).status_code == 200
    state = client.get("/api/graph", params={"focus": canonical}).json()
    edge, = [edge for edge in state["edges"] if edge["target"] == canonical]
    assert edge["reference_ids"] == sorted(link_ids) and edge["feedback"] == "accepted"

    # 重试旧组的反馈时，新增的同证据归属已被认可，无需重复写入。
    with db.transaction() as session:
        name = "Retrieval Augmented Generation"
        extra_topic = Topic(name=name, name_key=title_key(name))
        session.add(extra_topic)
        session.flush()
        extra_link = RecordTopic(record_id=saved["id"], version=1, scope="record", topic_id=extra_topic.id,
                                 source_ids=[source_id], feedback="accepted")
        session.add(extra_link)
        session.flush()
        extra_id = extra_link.id
    assert client.patch(feedback_path, json=grouped).status_code == 200
    with db.transaction() as session:
        session.delete(session.get(RecordTopic, extra_id))

    assert client.patch("/api/graph/topics/" + link_ids[0], json={"feedback": "suggested"}).status_code == 200
    assert client.patch(feedback_path, json=grouped).status_code == 409
    state = client.get("/api/graph", params={"focus": canonical}).json()
    assert sorted((edge["reference_id"], edge["feedback"]) for edge in state["edges"] if edge["target"] == canonical) == sorted(
        zip(link_ids, ["suggested", "accepted"]))
    assert client.patch("/api/graph/topics/" + link_ids[0], json={"feedback": "ignored"}).status_code == 200
    with db.transaction() as session:
        assert [session.get(RecordTopic, link).feedback for link in link_ids] == ["ignored", "accepted"]
        assert all(session.get(Topic, identifier) is not None for identifier in old_ids)
        assert session.get(Topic, canonical.split(":")[1]) is None
        analysis = session.scalar(select(Analysis).where(Analysis.record_id == saved["id"]))
        analysis.topics = ["检索增强生成"]
        analysis.topic_evidence = [{"topic": "检索增强生成", "source_ids": [source_id]}]
        sync_topics(session, analysis)
        assert all(session.get(RecordTopic, link).active for link in link_ids)


def test_directional_record_relations_keep_separate_feedback_ids(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    saved = [client.post("/api/captures", data={"text": text}).json()
             for text in ("检索增强生成的实验记录。", "重排序候选结果的统计分析。")]
    records = [execute(client, item["id"]) for item in saved]
    first, second = (record["id"] for record in records)
    evidence = [{"source_id": source["id"], "quote": source["text"]}
                for record in records for source in record["sources"]]
    refs = {}
    with db.transaction() as session:
        for source, target in ((first, second), (second, first)):
            relation = Relation(record_id=source, target_id=target, kind="extends",
                                explanation="扩展主题范围", evidence=evidence)
            session.add(relation)
            session.flush()
            refs[relation.id] = ("record:" + source, "record:" + target)
    query = {"focus": "record:" + first}
    state = client.get("/api/graph", params=query).json()
    assert {edge["reference_id"]: (edge["source"], edge["target"]) for edge in state["edges"]
            if edge["kind"] == "relation" and edge["label"] == "extends"} == refs
    checked, other = refs
    assert client.patch("/api/relations/" + checked, json={"feedback": "ignored"}).status_code == 200
    state = client.get("/api/graph", params=query).json()
    assert {edge["reference_id"] for edge in state["edges"] if edge["label"] == "extends"} == {other}


def test_topic_extraction_is_idempotent_and_only_merges_confirmed_aliases(client, monkeypatch):
    topics = ["RAG", "检索增强生成", "Java（语言）", "Java（岛屿）", "RAG（项目状态）"]

    def complete(*args):
        draft = fake_complete(*args)
        if args[1].startswith("analyze"):
            source_id = args[3]["sources"][0]["id"]
            return draft.model_copy(update={"topics": topics, "topic_evidence": [
                TopicEvidence(topic=name, source_ids=[source_id]) for name in topics
            ]})
        return draft

    monkeypatch.setattr(graph.llm, "complete", complete)
    saved = client.post("/api/captures", data={"text": "别名的主题归属来自这段原文。"}).json()
    execute(client, saved["id"])
    query = {"focus": "record:" + saved["id"], "hops": 2}
    initial = client.get("/api/graph", params=query).json()
    labels = {node["label"] for node in initial["nodes"] if node["kind"] == "topic"}
    assert labels == {"检索增强生成", "Java(语言)", "Java(岛屿)", "RAG(项目状态)"}
    canonical = "topic:" + topic_id("检索增强生成")
    aliases = [edge for edge in initial["edges"] if edge["target"] == canonical]
    assert len(aliases) == 2 and all(len(edge["evidence"]) == 1 for edge in aliases)
    with db.transaction() as session:
        analysis = session.scalar(select(Analysis).where(Analysis.record_id == saved["id"]))
        sync_topics(session, analysis)
        assert session.scalar(select(func.count()).select_from(Topic)) == 4
    assert client.get("/api/graph", params=query).json() == initial

    checked = next(edge for edge in aliases if edge["source"] == query["focus"])
    assert client.patch("/api/graph/topics/" + checked["reference_id"], json={"feedback": "accepted"}).status_code == 200
    topics[:] = ["Retrieval-Augmented Generation"]
    assert client.post("/api/records/" + saved["id"] + "/reread").status_code == 200
    execute(client, saved["id"])
    refreshed = client.get("/api/graph", params=query).json()
    assert any(edge["target"] == canonical and edge["feedback"] == "accepted" for edge in refreshed["edges"])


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
