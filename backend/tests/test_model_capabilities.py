import pytest

from wiki_app.errors import AppError
from wiki_app.integrations import llm
from wiki_app.modules.model_management import capabilities
from wiki_app.modules.processing.model_batches import analysis_groups, wiki_payload
from wiki_app.schemas import WikiDrafts


def test_catalog_metadata_and_manual_limit(client, monkeypatch):
    connection = client.post("/api/model-settings/connections", json={
        "name": "Google", "provider": "google", "protocol": "google",
        "base_url": "https://generativelanguage.googleapis.com",
    }).json()
    path = f"/api/model-settings/connections/{connection['id']}/capabilities"
    model = "gemini-2.5-flash"
    catalog = client.post(path, json={"model": model}).json()
    assert catalog["limits"]["output"] > 0
    assert catalog["origins"]["output"] == "catalog"
    assert not catalog["shared_context"]
    monkeypatch.setattr(capabilities, "native_limits", lambda *_: {"input": 32_768, "output": 8192})
    monkeypatch.setattr(capabilities, "refresh_catalog", lambda: None)
    live = client.post(path, json={"model": model, "refresh": True}).json()
    assert live["limits"]["input"] == 32768 and live["origins"]["input"] == "provider"
    draft = {"name": "我的 Gemini", "connection_id": connection["id"], "model": model,
             "max_output_tokens": 6000, "limit_overrides": {"input": 16_384}}
    assert client.post("/api/model-settings/models", json=draft).status_code == 201
    assert client.post("/api/model-settings/models", json={**draft, "max_output_tokens": 9000}).status_code == 400
    saved = client.get("/api/model-settings").json()["models"][0]
    assert saved["capabilities"]["limits"]["input"] == 16384
    assert saved["capabilities"]["origins"]["input"] == "manual"
    assert saved["capabilities"]["limits"]["output"] == 8192


def test_model_json_drops_only_unrecognized_output_fields():
    result = {"text": '{"diagnostic":"忽略","pages":[{"title":"备份","extra":1,"sections":['
                      '{"heading":"校验","content":"核对归档摘要","source_ids":["s1"],"unexpected":2}]}]}'}
    clean = llm.validate_json(result, WikiDrafts)
    assert clean["pages"][0]["sections"] == [{"heading": "校验", "content": "核对归档摘要", "source_ids": ["s1"]}]
    assert "diagnostic" not in clean and "extra" not in clean["pages"][0]


def test_budget_counts_schema_and_keeps_evidence_when_splitting():
    budget = llm.PromptBudget(output_limit=2000, input_limit=6000, shared_window=8000)
    sources = [{"id": "one", "text": "测试输入分组" * 500, "locator": {"start": 4}}]
    batches = list(analysis_groups(sources, budget, "按来源分析", {"coverage": {}}))
    pieces = [piece for group in batches for piece in group]
    assert len(batches) >= 2
    assert "".join(item["text"] for item in pieces) == sources[0]["text"]
    assert all(item["id"] == "one" and item["locator"] == {"start": 4} for item in pieces)
    with pytest.raises(AppError, match="输入上限"):
        budget.allowance("字" * 6000)
    window = llm.PromptBudget(output_limit=9000, shared_window=11000)
    used, permitted = window.allowance("字" * 1200)
    assert used + permitted == 11000
    assert permitted < 9000


def test_wiki_request_keeps_old_and_new_required_citations():
    payload = {"analysis": {"points": [{"text": "重要", "source_ids": ["new"]}]},
               "existing_pages": [{"source_ids": ["old"]}],
               "sources": [{"id": sid, "text": "段" * size}
                           for sid, size in (("old", 20), ("new", 40), ("extra", 5000))]}
    budget = llm.PromptBudget(output_limit=2400, input_limit=8500)
    result = wiki_payload(payload, budget, "生成 Wiki", WikiDrafts)
    assert [item["id"] for item in result["sources"]] == ["old", "new"]
    assert result["existing_pages"] == payload["existing_pages"]
