"""浏览器测试专用入口：独立数据库和明确注入的离线模型，不参与正式部署。"""

import atexit
import io
import os
import re
import threading
import time
from datetime import timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import uvicorn
import yaml
from langgraph.checkpoint.memory import InMemorySaver
from media_fixtures import prepare_tools
from PIL import Image
from sqlalchemy import delete, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

prepare_tools()

workspace = Path(__file__).resolve().parents[2]
folder = workspace / "data" / "browser-tests" / str(uuid4())
folder.mkdir(parents=True)
raw = yaml.safe_load(Path(os.environ.get("WIKI_CONFIG_FILE", workspace / "config.yaml")).read_text(encoding="utf-8"))
raw["paths"].update(data_dir=str(folder / "files"), log_dir=str(folder / "logs"))
raw["models"]["embeddings_enabled"] = False
raw["llm"]["llm_model"] = "offline-browser-test"
raw["llm"]["daily_token_limit"] = 50000
raw["review"]["review_insights_enabled"] = False
config = folder / "config.yaml"
config.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
from cryptography.fernet import Fernet  # noqa: E402

os.environ.update(WIKI_CONFIG_FILE=str(config), WIKI_RUNTIME="host",
                  POSTGRES_PASSWORD="test-only", API_TOKEN="", LLM_API_KEY="",
                  MODEL_CREDENTIAL_KEY=Fernet.generate_key().decode())

from test_workflow import fake_complete  # noqa: E402

from wiki_app import db, models  # noqa: E402
from wiki_app.config import get_settings  # noqa: E402
from wiki_app.errors import AppError  # noqa: E402

# 提供 TEST_DATABASE_URL 时用随机 PostgreSQL schema 验收，不触碰 public 资料。
if test_url := os.environ.get("TEST_DATABASE_URL"):
    schema = os.environ.get("BROWSER_TEST_SCHEMA", "wiki_browser_" + uuid4().hex)
    if not re.fullmatch(r"wiki_browser_[a-f0-9]{32}", schema):
        raise ValueError("浏览器测试 schema 名称无效")
    admin = db.build_engine(test_url)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    target_url = make_url(test_url).update_query_dict({"options": f"-csearch_path={schema},public"})
    db.engine = db.build_engine(target_url.render_as_string(hide_password=False))

    def cleanup_schema():
        db.engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin.dispose()

    atexit.register(cleanup_schema)
else:
    # 无 PostgreSQL 的纯页面 CI 保留原来的独立 SQLite 装配。
    db.engine = db.build_engine("sqlite+pysqlite:///" + str(folder / "test.db"))
db.SessionLocal = sessionmaker(db.engine, expire_on_commit=False)
from wiki_app.integrations import extraction, link_preview, platform_video, web  # noqa: E402
from wiki_app.main import app  # noqa: E402
from wiki_app.modules.capture.service import create_capture, current_inputs  # noqa: E402
from wiki_app.modules.processing import graph  # noqa: E402
from wiki_app.modules.review.service import generate_daily  # noqa: E402

with db.engine.begin() as connection:
    if test_url:
        connection = connection.execution_options(schema_translate_map={None: schema})
    db.Base.metadata.create_all(connection)


def complete_browser(run_id, stage, instruction, payload, schema):
    if stage == "wiki":
        for point in payload["analysis"]["points"]:
            if point["text"] == "Rerank 在检索后对候选结果重新排序。保留面试复盘中的具体问题。":
                response = fake_complete(run_id, stage, instruction, payload, schema).model_dump()
                current = next((page for page in payload["existing_pages"] if page["title"] == "Rerank"), None)
                response["pages"][0]["page_id"] = current["id"] if current else None
                response["pages"].append({"title": "重排序评估", "sections": [{
                    "heading": "评估方法", "content": "从同一份原文继续读重排序评估。", "source_ids": point["source_ids"],
                }, {
                    "heading": "导读", "content": "重排序发生在检索之后。下面会介绍如何评估它对排序的影响。",
                    "source_ids": point["source_ids"],
                }]})
                return schema.model_validate(response)
            linked = re.fullmatch(r"Rerank 关联验收 (desktop|mobile) ([0-9a-f-]{36})。", point["text"])
            if linked:
                return schema.model_validate({"pages": [{
                    "title": f"候选重排序案例 {linked[1]}",
                    "sections": [{"heading": "候选排序示例", "content": f"[Rerank](/wiki/{linked[2]})",
                                  "source_ids": point["source_ids"]}],
                }], "reason": ""})
            match = re.fullmatch(r"原文响应测速 (desktop|mobile)。", point["text"])
            if not match:
                continue
            return schema.model_validate({"pages": [{
                "title": f"原文响应测速 {match[1]}",
                "sections": [{"heading": "测速证据", "content": "核对这段原文。",
                              "source_ids": point["source_ids"]}],
            }], "reason": ""})
    return fake_complete(run_id, stage, instruction, payload, schema)


graph.llm.complete = complete_browser
from wiki_app.modules.model_management import runtime as model_runtime  # noqa: E402

# 仅浏览器进程注入响应；管理、凭据、修订和计量仍走产品接口。
model_runtime.chat = lambda *args: {"text": '{"ok":true}', "usage": {
    "input_tokens": 10, "output_tokens": 2, "total_tokens": 12}}
model_runtime.embedding = lambda config, key, texts: ([[1.0] + [0.0] * 1023 for _ in texts], {})
saver = InMemorySaver()


@app.post("/api/test-only/budget-reset")
def reset_browser_budget():
    """仅测试装配提供，隔离桌面/手机验收的额度审批，不进入正式API。"""
    with db.transaction() as session:
        session.execute(delete(models.TokenBudgetApproval))
        session.execute(delete(models.TokenBudgetAlert))
    return {"status": "ok"}

# 浏览器验收使用明确的网页/视频/OCR 替身，不访问真实网站或占用用户 GPU。
web_attempts = {}


def read_test_webpage(url):
    """临时失败替身用于浏览器验收逐来源重试，其余来源不受影响。"""
    web_attempts[url] = web_attempts.get(url, 0) + 1
    if "/retry-fixture-" in url and web_attempts[url] == 1:
        raise AppError("测试来源首次读取失败。", "fetch_failed")
    return {"url": url, "text": "Rerank 离线示例网页原文。", "coverage": "测试网页正文。"}


from wiki_app.integrations import ego_session  # noqa: E402
from wiki_app.modules.capture import parts as capture_parts  # noqa: E402

original_discover = capture_parts.discover_input
original_part = capture_parts.read_content_part
media_attempts = {}


def discover_fixture(record, item):
    if item.kind != "url":
        return original_discover(record, item)
    result = read_test_webpage(item.url)
    if "mixed-parts-fixture" in item.url:
        values = [capture_parts.descriptor("body", "text", "网页正文", text=result["text"], method="web"),
                  capture_parts.descriptor("media:0", "remote_audio", "音轨 1", url=item.url)]
    else:
        values = [capture_parts.descriptor("body", "text", "网页正文", text=result["text"], method="web")]
    return values, {"title": "离线验收页面", "url": item.url}, {}


def read_fixture_part(record, item, part, credentials):
    if part.kind != "remote_audio":
        return original_part(record, item, part, credentials)
    media_attempts[record.id] = media_attempts.get(record.id, 0) + 1
    if media_attempts[record.id] == 1:
        raise AppError("离线验收：音轨需要浏览器授权。", "browser_authorization_required")
    return [{"text": "Rerank 已完成的音轨转写。", "method": "asr", "locator": {"start": 0, "end": 2}}], []


capture_parts.discover_input = discover_fixture
capture_parts.read_content_part = read_fixture_part
ego_session.probe_connection = lambda: {"provider": "ego", "status": "connected", "enabled": True}
extraction.inference = lambda kind, key: {"segments": [{"text": "Rerank 截图识别验收。", "start": 0.5, "end": 2.0}]}
# 封面链路也明确离线，避免验收时访问真实平台或下载媒体。
platform_video.platform_metadata = lambda *args: {"thumbnail": "https://media-fixture.invalid/cover.png", "duration": 120}


def fixture_cover(url, **kwargs):
    if url != "https://media-fixture.invalid/cover.png":
        raise AppError("测试禁止访问其他封面地址。")
    output = io.BytesIO()
    Image.new("RGB", (800, 450), "#506ca4").save(output, format="PNG")
    return output.getvalue(), url, "utf-8"


web.fetch_bytes = fixture_cover


def fixture_page(url):
    # 普通页面也只使用明确的离线数据；失败场景不触发真实外网或浏览器。
    if "preview-fail" in url:
        raise AppError("测试预览来源暂不可用，请稍后重试。", "preview_unavailable")
    canonical = "https://www.douyin.com/video/123456789" if "douyin.com" in url else url
    html = '<body>离线网页快照验收正文。</body>' if "snapshot-fixture" in url else '<meta property="og:image" content="https://media-fixture.invalid/cover.png">'
    return link_preview.PageMetadata(html, canonical), canonical


def fixture_render(url):
    if "preview-fail" in url:
        raise AppError("测试预览来源暂不可用，请稍后重试。", "preview_unavailable")
    body, _, _ = fixture_cover("https://media-fixture.invalid/cover.png")
    return {"url": url, "html": "<body>离线网页快照验收正文。</body>", "screenshot": body}


link_preview.static_page = fixture_page
link_preview.render_page = fixture_render

# 只在这个独立测试数据库准备旧资料，验证回顾无需等待真实的十四天。
with db.transaction() as session:
    for index in range(3):
        record = create_capture(session, text=f"回顾验收旧资料 {index + 1}，保留当时的知识记录。")
        record.created_at = models.now() - timedelta(days=30 + index)
        record.status = "completed"
        record.coverage = {"status": "complete", "source_count": 1, "details": []}
        for item in current_inputs(session, record):
            item.status = "succeeded"
            session.add(models.Source(record_id=record.id, version=1, input_id=item.id,
                                      origin=item.origin, ordinal=0, text=item.text, method="user_text",
                                      locator={"kind": "original_text"}, search_text=item.text))
        for run in session.scalars(select(models.ProcessingRun).where(models.ProcessingRun.record_id == record.id)):
            run.status, run.stage = "completed", "completed"
# 固定到本地当日的生成时间，CI 在凌晨运行也能验证卡片，不依赖真实时刻。
generate_daily(models.now().astimezone(ZoneInfo(get_settings().review_timezone)).replace(hour=9, minute=0))


def worker():
    while True:
        from wiki_app.modules.model_management.scheduling import tick

        tick()
        with db.SessionLocal() as session:
            ids = list(
                session.scalars(
                    select(models.ProcessingRun.id).where(models.ProcessingRun.status == "queued")
                )
            )
        for run_id in ids:
            graph.execute_run(run_id, saver)
        from wiki_app.modules.library.previews import generate, pending

        for identifier in pending():
            generate(identifier)
        time.sleep(0.3)


if __name__ == "__main__":
    threading.Thread(target=worker, daemon=True).start()
    settings = get_settings()
    uvicorn.run(app, host=settings.api_host, port=settings.api_port)
