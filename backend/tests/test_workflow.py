"""验证业务结果而非图的连接方式：恢复、引用、编辑保护和幂等。"""

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select

from wiki_app import db
from wiki_app.models import Analysis, ProcessingRun, Relation, Source, WikiRevision
from wiki_app.modules.processing import graph


def fake_complete(run_id, stage, instruction, payload, schema):
    """离线测试替身仅在测试注入，运行中的产品不会伪造分析结果。"""
    if stage.startswith("analyze"):
        sources = payload["sources"]
        return schema.model_validate(
            {
                "kind": "learning",
                "summary": "Rerank 用于候选重排序。",
                "topics": ["Rerank"],
                "points": [{"text": sources[0]["text"], "source_ids": [sources[0]["id"]]}],
                "observations": "建议结合面试记录复习。",
            }
        )
    if stage == "relate":
        source, target = payload["current"][0], payload["candidates"][0]
        return schema.model_validate(
            {
                "relations": [
                    {
                        "target_id": target["record_id"],
                        "kind": "same_topic",
                        "explanation": "两份资料讨论候选重排序。",
                        "source_id": source["id"],
                        "target_source_id": target["id"],
                        "source_quote": source["text"][:8],
                        "target_quote": target["text"][:8],
                    }
                ]
            }
        )
    existing = payload["existing_pages"]
    return schema.model_validate(
        {
            "pages": [
                {
                    "page_id": existing[0]["id"] if existing else None,
                    "title": "Rerank",
                    "sections": [
                        {
                            "heading": "关键知识",
                            "content": "综合已有候选重排序资料。",
                            # 同一个浏览器测试库会持续积累引用；保留新证据并遵守单节上限。
                            "source_ids": [s["id"] for s in payload["sources"]][-30:],
                        }
                    ],
                }
            ],
            "reason": "",
        }
    )


def save_and_run(client, text="Rerank 在检索后对候选结果重新排序。", saver=None):
    result = client.post("/api/records", json={"content": text})
    assert result.status_code == 201, result.text
    record_id = result.json()["id"]
    run_id = client.get("/api/records/" + record_id).json()["runs"][0]["id"]
    graph.execute_run(run_id, saver or InMemorySaver())
    return record_id, run_id


def test_automatic_pipeline_provenance_and_repeat_safety(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    saver = InMemorySaver()
    first, run_id = save_and_run(client, saver=saver)
    detail = client.get("/api/records/" + first).json()
    assert detail["status"] == "completed"
    assert detail["sources"][0]["text"].startswith("Rerank")
    assert detail["analyses"][0]["points"][0]["source_ids"] == [detail["sources"][0]["id"]]
    graph.execute_run(run_id, saver)
    second, _ = save_and_run(client, "Rerank 能补充向量检索候选的相关性判断。")
    page = client.get("/api/wiki").json()["items"][0]
    assert page["evidence_count"] == 2
    assert client.get(f"/api/wiki/{page['id']}").json()["version"] == 2
    assert len(client.get("/api/records/" + second).json()["relations"]) == 1
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(Analysis)) == 2
        assert session.scalar(select(func.count()).select_from(WikiRevision)) == 2


def test_record_edit_withdraws_current_edges_and_preserves_wiki_history(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    identifier, _ = save_and_run(client)
    old = client.get("/api/records/" + identifier).json()
    source_id = old["sources"][0]["id"]
    page_id = client.get("/api/wiki").json()["items"][0]["id"]
    graph_url = "/api/graph?focus=record:" + identifier
    assert any(edge["kind"] == "citation" for edge in client.get(graph_url).json()["edges"])
    payload = {"version": 1, "title": "新标题", "content": "Rerank 需要在检索后对候选进行排序。",
               "notes": "", "purpose": "auto"}
    assert client.put("/api/records/" + identifier, json=payload).json()["version"] == 2
    assert client.put("/api/records/" + identifier, json=payload).status_code == 409
    assert all(edge["kind"] != "citation" for edge in client.get(graph_url).json()["edges"])
    wiki = client.get("/api/wiki/" + page_id).json()
    assert wiki["evidence"]["citations"] == []
    assert client.get(f"/api/wiki/{page_id}/citations/{source_id}").status_code == 404
    updated = client.get("/api/records/" + identifier).json()
    assert updated["knowledge_update_required"] and len(updated["runs"]) == 1
    assert updated["pages"][0]["affected"] and updated["knowledge_diff"]["body"]["after"]
    assert wiki["knowledge_status"] == "pending_update"
    confirmation = client.post(f"/api/records/{identifier}/update-knowledge", json={"content_version": 2})
    assert confirmation.status_code == 200
    graph.execute_run(confirmation.json()["id"], InMemorySaver())
    wiki = client.get("/api/wiki/" + page_id).json()
    current_ids = {citation["source_id"] for citation in wiki["evidence"]["citations"]}
    assert current_ids and source_id not in current_ids
    assert any(edge["kind"] == "citation" for edge in client.get(graph_url).json()["edges"])
    history = client.get("/api/wiki/" + page_id + "/revisions/1").json()
    assert source_id in history["source_ids"]


def test_wiki_current_sections_follow_crud_and_history_remains_available(client, monkeypatch):
    from wiki_app.modules.knowledge.service import apply_wiki
    from wiki_app.schemas import WikiDraft

    def complete(*args):
        if args[1] == "wiki":
            return args[-1].model_validate({"pages": [], "reason": "此测试手工建立已验证 Wiki"})
        return fake_complete(*args)

    monkeypatch.setattr(graph.llm, "complete", complete)
    first, first_run = save_and_run(client, "独立原件 A，含失效后不应继续出现的结论。")
    second, second_run = save_and_run(client, "独立原件 B，含应继续显示的验证结论。")
    refs = [client.get("/api/records/" + item).json()["sources"][0]["id"] for item in (first, second)]
    with db.transaction() as session:
        sources = {identifier: session.get(Source, identifier) for identifier in refs}
        page = apply_wiki(session, WikiDraft.model_validate({"title": "两类验证", "sections": [
            {"heading": "共用节标题", "content": "被撤回的结论", "source_ids": refs},
            {"heading": "共用节标题", "content": "有独立验证依据的结论", "source_ids": [refs[1]]},
        ]}), first_run, sources, {})
        identifier = page.id
        apply_wiki(session, WikiDraft.model_validate({"title": page.title, "page_id": page.id, "sections": [
            {"heading": "共用节标题", "content": "新增摘要", "source_ids": [refs[1]]},
        ]}), second_run, sources, {page.id: page.version})

    path = "/api/wiki/" + identifier
    assert "有独立验证依据的结论" in client.get(path).text
    result = client.post("/api/records/" + first + "/trash", json={"version": 1})
    assert result.is_success, result.text
    page = client.get(path)
    assert page.json()["knowledge_status"] == "pending_update"
    assert "被撤回的结论" not in page.text
    assert "有独立验证依据的结论" in page.text
    assert "被撤回的结论" in client.get(path + "/revisions/1").json()["generated"]
    assert "被撤回的结论" not in client.get(path + "/export").text
    graph_response = client.get("/api/graph", params={"focus": "wiki:" + identifier}).json()
    assert [item["source_id"] for edge in graph_response["edges"] if edge["kind"] == "citation"
            for item in edge["evidence"]] == [refs[1]]
    assert client.post("/api/trash/" + first + "/restore").is_success
    assert "被撤回的结论" in client.get(path).text


def test_invalid_optional_relation_does_not_block_wiki(client, monkeypatch):
    from wiki_app.errors import ModelInvalidOutput

    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    save_and_run(client)
    def complete(*args):
        if args[1] == "relate":
            raise ModelInvalidOutput("缺少必填字段")
        return fake_complete(*args)

    monkeypatch.setattr(graph.llm, "complete", complete)
    record, _ = save_and_run(client, "Rerank 校验检索结果相关性并检查候选顺序。")
    detail = client.get("/api/records/" + record).json()
    assert detail["status"] == "completed"
    assert "缺少必填字段" in detail["coverage"]["relation_note"]
    assert detail["analyses"] and detail["pages"] and not detail["relations"]


def test_optional_relations_keep_only_the_candidates_with_valid_evidence(client, monkeypatch):
    def mixed(*args):
        result = fake_complete(*args)
        if args[1] == "relate":
            bad = result.relations[0].model_copy(update={"kind": "contradicts", "target_source_id": "invented"})
            return result.model_copy(update={"relations": [bad, *result.relations]})
        return result

    monkeypatch.setattr(graph.llm, "complete", mixed)
    save_and_run(client)
    identifier, _ = save_and_run(client, "Rerank 可以对候选结果进行二次排序。")
    detail = client.get("/api/records/" + identifier).json()
    assert detail["status"] == "completed" and detail["pages"]
    assert len(detail["relations"]) == 1 and detail["relations"][0]["kind"] == "same_topic"
    assert "1 条关联未通过原文核验" in detail["coverage"]["relation_note"]


def test_graph_label_simplification_and_topic_changes_keep_record_identity(client, monkeypatch):
    def initial(*args):
        result = fake_complete(*args)
        return result.model_copy(update={"topics": ["旧排序主题"]}) if args[1] == "analyze:0" else result

    monkeypatch.setattr(graph.llm, "complete", initial)
    title = "https://v.douyin.com/graph-sample/"
    saved = client.post("/api/records", json={"title": title, "content": "示例说明如何验证排序结果。"}).json()
    identifier = saved["id"]
    path = "/api/records/" + identifier
    node_id = "record:" + identifier
    before_analysis = client.get("/api/graph/nodes/record/" + identifier).json()
    assert before_analysis["node"]["label"] == "示例说明如何验证排序结果"

    graph.execute_run(client.get(path).json()["runs"][0]["id"], InMemorySaver())
    state = client.get("/api/graph", params={"focus": node_id}).json()
    assert any(node["id"] == node_id and node["label"] == "旧排序主题" for node in state["nodes"])
    assert client.get(path).json()["title"] == title

    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    graph.execute_run(client.post(path + "/reanalyze").json()["id"], InMemorySaver())
    state = client.get("/api/graph", params={"focus": node_id}).json()
    assert any(node["id"] == node_id and node["label"] == "Rerank" for node in state["nodes"])
    assert all(node["label"] != "旧排序主题" for node in state["nodes"])
    assert not client.get("/api/graph", params={"q": "旧排序主题"}).json()["nodes"]


def test_graph_keeps_distinctive_title_when_collection_has_a_topic(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    title = "混合检索实验复盘：候选召回率、重排序结果以及不同语料分块策略下的指标对比与错误案例分析"
    saved = client.post("/api/records", json={"title": title, "content": "记录重排序实验的实际结果。"}).json()
    path = "/api/records/" + saved["id"]
    graph.execute_run(client.get(path).json()["runs"][0]["id"], InMemorySaver())

    node_id = "record:" + saved["id"]
    nodes = client.get("/api/graph", params={"focus": node_id}).json()["nodes"]
    label = next(node["label"] for node in nodes if node["id"] == node_id)
    assert label.startswith("混合检索实验复盘") and label.endswith("…"), label
    assert client.get(path).json()["title"] == title


def test_wiki_reuses_page_by_verified_relation_when_topic_title_changes(client, monkeypatch):
    seen = []
    def complete(*args):
        if args[1] == "analyze:0" and "版本补充" in args[3]["sources"][0]["text"]:
            return fake_complete(*args).model_copy(update={"topics": ["候选重排序使用条件"]})
        if args[1] == "wiki":
            seen.append([item["id"] for item in args[3]["existing_pages"]])
        return fake_complete(*args)

    monkeypatch.setattr(graph.llm, "complete", complete)
    save_and_run(client)
    original = client.get("/api/wiki").json()["items"][0]
    save_and_run(client, "Rerank 版本补充：限制候选项数量可以降低运行成本。")
    assert seen == [[], [original["id"]]]
    pages = client.get("/api/wiki").json()["items"]
    assert len(pages) == 1 and pages[0]["id"] == original["id"] and pages[0]["evidence_count"] == 2


def test_wiki_uses_a_compact_draft_after_confirmed_truncation(client, monkeypatch):
    from wiki_app.errors import ModelOutputTruncated

    def complete(*args):
        if args[1] == "wiki":
            raise ModelOutputTruncated()
        return fake_complete(*args)

    monkeypatch.setattr(graph.llm, "complete", complete)
    record, _ = save_and_run(client)
    detail = client.get("/api/records/" + record).json()
    assert detail["status"] == "completed" and detail["analyses"] and detail["pages"]


def test_analysis_splits_a_confirmed_truncated_group(monkeypatch):
    from wiki_app.errors import ModelOutputTruncated

    stages = []
    def complete(run, stage, instruction, payload, schema):
        stages.append(stage)
        if len(payload["sources"]) > 1:
            raise ModelOutputTruncated()
        return fake_complete(run, stage, instruction, payload, schema)

    monkeypatch.setattr(graph.llm, "complete", complete)
    documents = [{"id": str(index), "text": str(index)} for index in range(2)]
    parts = graph.analyze_group("sample-run", "analyze:0", "整理", {}, documents)
    assert [part.points[0].source_ids for part in parts] == [["0"], ["1"]]
    assert stages == ["analyze:0", "analyze:0:split0", "analyze:0:split1"]


def test_no_key_preserves_extraction_then_resumes(client, monkeypatch):
    saver = InMemorySaver()
    record_id, run_id = save_and_run(client, saver=saver)
    detail = client.get("/api/records/" + record_id).json()
    assert detail["status"] == "waiting_configuration"
    assert detail["sources"] and not detail["analyses"]
    original = detail["sources"][0]["id"]
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    monkeypatch.setattr(
        graph, "extract_record", lambda *args: pytest.fail("恢复不应再次读取已成功的原件")
    )
    assert client.post(f"/api/records/{record_id}/retry").status_code == 200
    graph.execute_run(run_id, saver)
    detail = client.get("/api/records/" + record_id).json()
    assert detail["status"] == "completed" and detail["sources"][0]["id"] == original


def test_wiki_personal_edit_survives_ai_update_and_restore(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    save_and_run(client)
    page_id = client.get("/api/wiki").json()["items"][0]["id"]
    page = client.get(f"/api/wiki/{page_id}").json()
    response = client.put(
        f"/api/wiki/{page['id']}",
        json={"version": page["version"], "personal": "我在面试里没解释清楚。"},
    )
    assert response.status_code == 200
    assert (
        client.put(
            f"/api/wiki/{page['id']}", json={"version": 1, "personal": "过期修改"}
        ).status_code
        == 409
    )
    save_and_run(client, "Rerank 的计算成本需要结合候选数量评估。")
    updated = client.get(f"/api/wiki/{page['id']}").json()
    assert updated["personal"] == "我在面试里没解释清楚。" and updated["version"] == 3
    restore_url = f"/api/wiki/{page['id']}/restore"
    request = {"version": 3, "revision": 2}
    preview = client.post(restore_url + "/preview", json=request)
    assert preview.is_success, preview.text
    response = client.post(restore_url, json={**request, "token": preview.json()["token"]})
    assert response.is_success, response.text
    restored = response.json()
    assert restored["version"] == 4 and restored["personal"] == updated["personal"]
    assert "revisions" not in client.get(f"/api/wiki/{page['id']}").json()
    assert len(client.get(f"/api/wiki/{page['id']}/revisions").json()["items"]) == 4
    exported = client.get(f"/api/wiki/{page['id']}/export")
    assert "我在面试里没解释清楚" in exported.text and "来源索引" in exported.text


def test_concurrent_personal_edit_keeps_both_updates(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    save_and_run(client)
    page = client.get("/api/wiki").json()["items"][0]

    def concurrent(*args):
        if args[1] == "wiki":
            assert (
                client.put(
                    f"/api/wiki/{page['id']}", json={"version": 1, "personal": "生成期间的人工修改"}
                ).status_code
                == 200
            )
        return fake_complete(*args)

    monkeypatch.setattr(graph.llm, "complete", concurrent)
    record_id, _ = save_and_run(client, "Rerank 也需要进行离线评测。")
    updated = client.get(f"/api/wiki/{page['id']}").json()
    assert updated["personal"] == "生成期间的人工修改" and updated["version"] == 3
    assert client.get("/api/records/" + record_id).json()["status"] == "completed"


def test_invalid_citations_do_not_publish_analysis(client, monkeypatch):
    def invalid(*args):
        result = fake_complete(*args)
        result.points[0].source_ids = ["invented-id"]
        return result

    monkeypatch.setattr(graph.llm, "complete", invalid)
    record_id, _ = save_and_run(client)
    detail = client.get("/api/records/" + record_id).json()
    assert detail["status"] == "failed" and not detail["analyses"] and not detail["pages"]


def test_ignored_relation_is_retained_on_reanalysis(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    first_id, _ = save_and_run(client)
    record_id, _ = save_and_run(client, "Rerank 面试回答需要讲清楚输入输出。")
    relation = client.get("/api/records/" + record_id).json()["relations"][0]
    assert (
        client.patch("/api/relations/" + relation["id"], json={"feedback": "ignored"}).status_code
        == 200
    )
    run = client.post(f"/api/records/{record_id}/reanalyze").json()
    graph.execute_run(run["id"], InMemorySaver())
    first_run = client.post(f"/api/records/{first_id}/reanalyze").json()
    graph.execute_run(first_run["id"], InMemorySaver())
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(Relation)) == 1
        assert session.get(Relation, relation["id"]).feedback == "ignored"


def test_search_includes_terms_late_in_a_source_chunk(client):
    text = " ".join(f"term{index:03}" for index in range(110)) + " pivottail"
    record_id, _ = save_and_run(client, text)
    results = client.get("/api/search?q=pivottail").json()["items"]
    assert any(result["record_id"] == record_id for result in results)


def test_uploaded_text_is_read_and_original_is_downloadable(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    text = "Rerank 文本附件中的原始记录。"
    response = client.post(
        "/api/records/upload", files={"files": ("学习笔记.txt", text.encode(), "text/plain")}
    )
    assert response.status_code == 201
    record_id = response.json()["id"]
    detail = client.get("/api/records/" + record_id).json()
    graph.execute_run(detail["runs"][0]["id"], InMemorySaver())
    detail = client.get("/api/records/" + record_id).json()
    assert detail["status"] == "completed"
    assert detail["sources"][0]["locator"]["filename"] == "学习笔记.txt"
    assert detail["sources"][0]["text"] == text
    assert client.get("/api/files/" + detail["attachments"][0]["id"]).content == text.encode()


def test_docx_paragraph_and_table_remain_traceable(client, monkeypatch):
    from io import BytesIO

    from docx import Document

    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    document = Document()
    document.add_paragraph("Rerank 文档中的原始段落。")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "候选数量", "影响计算成本"
    output = BytesIO()
    document.save(output)
    saved = client.post(
        "/api/records/upload",
        files={"files": ("资料.docx", output.getvalue(), "application/octet-stream")},
    ).json()
    detail = client.get("/api/records/" + saved["id"]).json()
    graph.execute_run(detail["runs"][0]["id"], InMemorySaver())
    detail = client.get("/api/records/" + saved["id"]).json()
    assert detail["status"] == "completed"
    assert any(source["locator"].get("paragraph") == 1 for source in detail["sources"])
    assert any("影响计算成本" in source["text"] for source in detail["sources"])


def test_cancel_during_model_call_keeps_sources_without_publishing(client, monkeypatch):
    def stop_before_publish(*args):
        if args[1].startswith("analyze"):
            assert client.post(f"/api/runs/{args[0]}/cancel").status_code == 200
        return fake_complete(*args)

    monkeypatch.setattr(graph.llm, "complete", stop_before_publish)
    record_id, _ = save_and_run(client)
    detail = client.get("/api/records/" + record_id).json()
    assert detail["status"] == "cancelled"
    assert detail["sources"] and not detail["analyses"] and not detail["pages"]


def test_old_source_remains_traceable_after_edit_and_archive(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    record_id, _ = save_and_run(client)
    old = client.get("/api/records/" + record_id).json()["sources"][0]
    changed = client.put(
        f"/api/records/{record_id}",
        json={
            "version": 1,
            "title": "新理解",
            "content": "新的 Rerank 记录。",
            "notes": "",
            "purpose": "note",
        },
    )
    assert changed.status_code == 200
    stale = client.get("/api/sources/" + old["id"]).json()
    assert stale["stale"] and stale["text"] == old["text"]
    assert client.post(f"/api/records/{record_id}/archive").status_code == 200
    assert client.get("/api/records").json()["total"] == 0
    assert client.get("/api/sources/" + old["id"]).status_code == 200
    with db.SessionLocal() as session:
        assert all(
            r.status in ("completed", "cancelled") for r in session.scalars(select(ProcessingRun))
        )


def test_metadata_edit_and_identical_save_do_not_queue(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    identifier, run_id = save_and_run(client)
    url = f"/api/records/{identifier}"
    original = client.get(url).json()
    page = client.get("/api/wiki").json()["items"][0]
    payload = {key: original[key] for key in ("version", "title", "content", "notes", "purpose")}
    assert client.put(url, json=payload).json()["version"] == original["version"]
    payload.update(title="NewMetaTitle", private_notes="MyPrivateOnlyNote")
    updated = client.put(url, json=payload).json()
    assert updated["version"] == 2 and updated["content_version"] == 1
    assert not updated["knowledge_update_required"]
    detail = client.get(url).json()
    assert [run["id"] for run in detail["runs"]] == [run_id]
    assert detail["sources"] == [{**original["sources"][0], "record_title": "NewMetaTitle"}]
    from wiki_app.modules.search.service import retrieve

    assert [hit["record_id"] for hit in retrieve("NewMetaTitle")] == [identifier]
    assert retrieve("MyPrivateOnlyNote") == []
    assert client.get("/api/wiki").json()["items"][0] == page


@pytest.mark.parametrize("error", [False, True])
def test_wiki_without_remaining_evidence_waits_or_retires(client, monkeypatch, error):
    from wiki_app.errors import AppError
    from wiki_app.integrations import web

    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    identifier, _ = save_and_run(client)
    record_url = f"/api/records/{identifier}"
    page_id = client.get("/api/wiki").json()["items"][0]["id"]
    page_url = f"/api/wiki/{page_id}"
    page = client.get(page_url).json()
    first_revision = client.get(page_url + "/revisions/1").json()
    assert first_revision["source_ids"] == [row["source_id"] for row in page["evidence"]["citations"]]
    personal = client.put(page_url, json={"version": page["version"], "personal": "我的独立笔记"}).json()

    def fetch(url):
        if error:
            raise AppError("测试来源不可访问", "network_error")
        return "<title>仅标题</title>", url

    monkeypatch.setattr(web, "fetch_html", fetch)
    monkeypatch.setattr(graph.llm, "complete", lambda *args: pytest.fail("没有有效证据时不能调用模型"))
    updated = client.put(record_url, json={
        "version": 1, "title": "更新为仅链接", "content": "https://example.com/no-body",
        "notes": "", "purpose": "auto",
    }).json()
    assert client.get(page_url).json()["knowledge_status"] == "pending_update"
    confirmed = client.post(record_url + "/update-knowledge", json={"content_version": updated["content_version"]})
    graph.execute_run(confirmed.json()["id"], InMemorySaver())
    result = client.get(page_url).json()
    assert result["personal"] == personal["personal"]
    if error:
        assert result["knowledge_status"] == "pending_update"
        assert client.get(record_url).json()["runs"][0]["error"]
    else:
        assert result["knowledge_status"] == "no_evidence"
        assert client.get(page_url + "/revisions").json()["items"][0]["actor"] == "system"
    assert result["body"] == {"kind": "empty"} and not result["evidence"]["citations"]
    history = client.get(page_url + "/revisions/1").json()
    assert history["generated"] == first_revision["generated"] and history["source_ids"] == first_revision["source_ids"]


def test_edit_while_running_and_repeated_save_confirm_latest_only(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    identifier = client.post("/api/records", json={"content": "Rerank 最初的候选证据。"}).json()["id"]
    url = f"/api/records/{identifier}"
    before = client.get(url).json()
    pending_data = {"version": before["version"], "title": before["title"], "notes": "", "purpose": "auto"}
    superseded = before["runs"][0]["id"]

    def edit_during_analyze(*args):
        if args[1].startswith("analyze"):
            assert client.put(url, json={**pending_data, "content": "Rerank 中间编辑。"}).status_code == 200
        return fake_complete(*args)

    monkeypatch.setattr(graph.llm, "complete", edit_during_analyze)
    graph.execute_run(superseded, InMemorySaver())
    mid = client.get(url).json()
    assert mid["runs"][0]["status"] == "cancelled" and not mid["analyses"]
    latest = client.put(url, json={**pending_data, "version": mid["version"], "content": "Rerank 最终证据。"}).json()
    assert client.post(url + "/update-knowledge", json={"content_version": mid["content_version"]}).status_code == 409
    update = {"content_version": latest["content_version"]}
    first = client.post(url + "/update-knowledge", json=update)
    second = client.post(url + "/update-knowledge", json=update)
    assert first.json()["id"] == second.json()["id"]
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    graph.execute_run(first.json()["id"], InMemorySaver())
    detail = client.get(url).json()
    assert [source["text"] for source in detail["sources"] if not source["stale"]] == ["Rerank 最终证据。"]
    assert len(detail["runs"]) == 2


def test_punctuation_edit_preserves_wiki_source_and_first_queued_run(client, monkeypatch):
    calls = []

    def complete(*args):
        calls.append(args[1])
        return fake_complete(*args)

    monkeypatch.setattr(graph.llm, "complete", complete)
    text = "周末准备。"
    record_id, run_id = save_and_run(client, text)
    url = f"/api/records/{record_id}"
    detail = client.get(url).json()
    page = client.get("/api/wiki").json()["items"][0]
    citation = client.get(f"/api/wiki/{page['id']}").json()["evidence"]["citations"][0]
    original_source_url = "/api/sources/" + citation["source_id"]
    calls.clear()

    def edit(path, current):
        fields = {key: current[key] for key in ("version", "title", "notes", "purpose")}
        return client.put(path, json={**fields, "content": "周末，准备。"}).json()

    saved = edit(url, detail)
    assert (saved["original_version"], saved["content_version"]) == (2, 1)
    assert saved["knowledge_reuse"] and not saved["knowledge_update_required"]
    current = client.get(url).json()
    assert current["content"] == "周末，准备。" and current["analyses"][0]["version"] == 1
    assert current["analyses"][0]["original_version"] == current["runs"][0]["original_version"] == 1
    assert [run["id"] for run in current["runs"]] == [run_id]
    assert client.get("/api/wiki").json()["items"][0] == page
    assert client.get(original_source_url).json()["text"] == text
    assert calls == []
    explicit = client.post(url + "/reread").json()
    assert explicit["version"] == explicit["original_version"] == 2
    graph.execute_run(explicit["id"], InMemorySaver())
    assert client.get(url).json()["analyses"][0]["original_version"] == 2
    assert client.get(original_source_url).json()["text"] == text

    waiting = client.post("/api/records", json={"content": "周末准备。"}).json()
    waiting_url = "/api/records/" + waiting["id"]
    queued = client.get(waiting_url).json()["runs"][0]
    assert edit(waiting_url, waiting)["status"] == "queued"
    graph.execute_run(queued["id"], InMemorySaver())
    after = client.get(waiting_url).json()
    assert [(run["id"], run["status"]) for run in after["runs"]] == [(queued["id"], "completed")]
    assert [source["text"] for source in after["sources"]] == [text]
    field_values = {key: after[key] for key in ("version", "title", "notes", "purpose")}
    response = client.put(waiting_url, json={**field_values, "content": "周末，准备一百五十克咖啡。"})
    assert response.json()["knowledge_update_required"]
    assert client.get(waiting_url).json()["knowledge_diff"]["body"]["before"] == "周末，准备。"


def test_run_retry_binds_current_task_and_archiving_is_idempotent(client):
    saved = client.post("/api/records", json={"content": "初始配比十五克。"}).json()
    path = "/api/records/" + saved["id"]
    old = client.get(path).json()["runs"][0]
    values = {key: saved[key] for key in ("version", "title", "notes", "purpose")}
    edited = client.put(path, json={**values, "content": "新配比一百五十克。", "update_knowledge": True}).json()
    assert edited["status"] == "queued" and edited["content_version"] == 2
    current = next(run for run in client.get(path).json()["runs"] if run["version"] == 2)
    assert client.post("/api/runs/" + old["id"] + "/retry").json()["code"] == "superseded"
    stop = client.post("/api/runs/" + current["id"] + "/cancel").json()
    assert stop["status"] == "cancelled" and stop["scheduled_for"] is None and stop["error"] is None
    current = client.get(path).json()["runs"][0]
    retry = "/api/runs/" + current["id"] + "/retry"
    receipt = {"updated_at": current["updated_at"]}
    for _ in range(2):
        assert client.post(retry, json=receipt).json()["id"] == current["id"]
    client.post("/api/runs/" + current["id"] + "/cancel")
    assert client.post(retry, json=receipt).json()["status"] == "cancelled"
    for _ in range(2):
        assert client.post(path + "/archive?archived=true").json()["archived"]
    assert client.post(retry).json()["code"] == "archived"
    assert all(run["archived"] for run in client.get("/api/runs").json()["items"])
    assert not client.post(path + "/archive?archived=false").json()["archived"]
    assert client.get(path).json()["status"] == "cancelled"


def test_running_stop_drains_current_stage_without_starting_later_stages(client, monkeypatch):
    saved = client.post("/api/records", json={"content": "运行中的任务用于测试停止。"}).json()
    path = "/api/records/" + saved["id"]
    run_id = client.get(path).json()["runs"][0]["id"]

    def complete(*args):
        assert args[1] == "analyze:0"
        stopping = client.post("/api/runs/" + run_id + "/cancel").json()
        assert stopping["status"] == "stopping" and stopping["scheduled_for"] is None
        return fake_complete(*args)

    monkeypatch.setattr(graph.llm, "complete", complete)
    graph.execute_run(run_id, InMemorySaver())
    detail = client.get(path).json()
    assert detail["status"] == detail["runs"][0]["status"] == "cancelled"
    assert detail["runs"][0]["finished_at"] and not detail["analyses"] and not detail["pages"]


def test_identifier_search_requires_whole_match_and_respects_archive(client, monkeypatch):
    monkeypatch.setattr(graph.llm, "complete", fake_complete)
    record, _ = save_and_run(client, "内部编号 QAWIKI-731 的参考资料。")
    assert not client.get("/api/search", params={"q": "海底火山形成的板块构造"}).json()["items"]
    assert not client.get("/api/search", params={"q": "QAWIKINOMATCH9V7M4K2Z"}).json()["items"]
    assert not client.get("/api/search", params={"q": "QAWIKI-73"}).json()["items"]
    assert client.get("/api/search", params={"q": "qawiki-731"}).json()["items"][0]["record_id"] == record
    assert client.post("/api/records/" + record + "/archive?archived=true").is_success
    assert not client.get("/api/search", params={"q": "QAWIKI-731"}).json()["items"]
