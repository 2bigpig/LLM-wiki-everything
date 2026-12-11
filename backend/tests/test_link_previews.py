"""真实图片加受控HTTP/页面替身验证通用预览；真实抖音单独验收，不在测试中冒充成功。"""

import asyncio
import json
import os
import socket
import subprocess
import sys
from urllib.parse import quote

import pytest
from sqlalchemy import func, select
from test_previews import image_bytes

from wiki_app import db
from wiki_app.errors import AppError
from wiki_app.integrations import link_preview, web
from wiki_app.integrations.preview_browser import render
from wiki_app.models import CaptureInput, ProcessingRun, Record, RecordPreview
from wiki_app.modules.capture.rules import link_identity, recognize
from wiki_app.modules.graph.outbox import projection_revision
from wiki_app.modules.library import previews


def prepare_all():
    for identifier in previews.pending():
        previews.generate(identifier)


def test_metadata_formats_and_douyin_identity():
    url = "https://www.douyin.com/video/123456789"
    data = {"loaderData": {"video": {"aweme_id": "123456789", "video": {"cover": {"url_list": ["https://images.example/real.jpg"]}, "origin_cover": {"url_list": ["https://images.example/first-frame.jpg"]}}},
        "other": {"aweme_id": "999", "video": {"cover": {"url_list": ["https://images.example/wrong.jpg"]}}}}}
    html = f'<script id="RENDER_DATA">{quote(json.dumps(data))}</script><meta property="og:image" content="/cover.jpg">'
    items = link_preview.PageMetadata(html, url).candidates()
    assert items == ["https://images.example/real.jpg", "https://images.example/first-frame.jpg", "https://www.douyin.com/cover.jpg"]
    assert link_identity("https://www.iesdouyin.com/share/video/123456789/?region=CN") == ("douyin:123456789", url)
    assert recognize("分享 https://v.douyin.com/abc/")["links"][0]["kind"] == "video"
    assert not link_preview.is_douyin("https://douyin.com.attacker.example/video/123")
    generic = '<script type="application/ld+json">{"@type":"VideoObject","thumbnailUrl":"/a.png"}</script>'
    assert link_preview.PageMetadata(generic, "https://example.com/page").candidates() == ["https://example.com/a.png"]


@pytest.mark.parametrize("body", ["<title>安全验证</title><body>请完成验证</body>",
    "<title>Access denied</title>", "<body>登录后才能观看</body>"])
def test_challenge_and_login_are_not_previews(body):
    assert link_preview.PageMetadata(body, "https://example.com").blocked


def test_fake_ip_message_keeps_network_protection(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(
        socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.18.0.172", 443))])
    with pytest.raises(AppError) as exc:
        web.public_address("v.douyin.com", 443)
    assert exc.value.code == "fake_ip" and "DNS" in str(exc.value)


def test_browser_egress_rejects_private_http_and_https():
    import time

    import httpx

    from wiki_app.integrations.browser_network import public_browser_network

    with public_browser_network(time.monotonic() + 5) as (proxy, errors):
        with httpx.Client(proxy=proxy, trust_env=False, timeout=2) as client:
            assert client.get("http://127.0.0.1/private").status_code == 403
            with pytest.raises(httpx.ProxyError):
                client.get("https://127.0.0.1/private")
        assert len(errors) == 2 and all(error.code == "unsafe_url" for error in errors)


def test_capture_queues_preview_without_waiting_for_pipeline_and_unifies_resource(client, monkeypatch):
    canonical = "https://www.douyin.com/video/123456789"
    monkeypatch.setattr(link_preview, "static_page", lambda url: (
        link_preview.PageMetadata('<meta property="og:image" content="https://images.example/a.jpg">', canonical), canonical))
    monkeypatch.setattr(web, "fetch_bytes", lambda *a, **kw: (image_bytes(), "https://images.example/a.jpg", "utf-8"))
    identifiers = []
    for code in ("first", "second"):
        response = client.post("/api/captures", data={"text": f"不同收藏原因 https://v.douyin.com/{code}/"},
            headers={"Idempotency-Key": code})
        identifiers.append(response.json()["id"])
    with db.read_snapshot() as session:
        revision_before = projection_revision(session)
    prepare_all()
    with db.SessionLocal() as session:
        assert projection_revision(session) != revision_before
        resources = list(session.scalars(select(CaptureInput.resource_id).where(
            CaptureInput.record_id.in_(identifiers), CaptureInput.kind == "url")))
        assert len(set(resources)) == 1
        assert all(run.status == "queued" for run in session.scalars(select(ProcessingRun)))
    for identifier in identifiers:
        detail = client.get("/api/records/" + identifier).json()
        assert detail["preview_status"] == "ready"
        assert detail["preview"]["origin"] == "platform_cover"
        assert detail["preview"]["source_url"] == canonical
        assert "v.douyin.com" in detail["content"]
        assert client.get(detail["preview"]["thumbnail_url"]).status_code == 200


def test_dynamic_snapshot_and_text_not_applicable(client, monkeypatch):
    monkeypatch.setattr(link_preview, "static_page", lambda url: (link_preview.PageMetadata("<body>原文</body>", url), url))
    calls = []
    def render(url):
        calls.append(url)
        return {"url": url, "html": "<body>正常文章内容</body>", "screenshot": image_bytes()}
    monkeypatch.setattr(link_preview, "render_page", render)
    identifier = client.post("/api/captures", data={"text": "https://example.com/story"}).json()["id"]
    text_id = client.post("/api/captures", data={"text": "只有文字"}).json()["id"]
    prepare_all()
    detail = client.get("/api/records/" + identifier).json()
    assert detail["preview"]["origin"] == "page_screenshot"
    assert detail["preview"]["media_url"] is None
    assert client.get("/api/records/" + text_id).json()["preview_status"] == "not_applicable"
    assert calls == ["https://example.com/story"]


def test_retry_changes_thumbnail_url_only_when_picture_changes(client, monkeypatch):
    import io

    from PIL import Image

    picture = [image_bytes()]
    monkeypatch.setattr(link_preview, "static_page", lambda url: (
        link_preview.PageMetadata('<meta property="og:image" content="https://images.example/a.png">', url), url))
    monkeypatch.setattr(web, "fetch_bytes", lambda *a, **kw: (picture[0], "https://images.example/a.png", "utf-8"))
    identifier = client.post("/api/captures", data={"text": "https://example.com/change"}).json()["id"]
    prepare_all()
    old = client.get(f"/api/records/{identifier}").json()["preview"]["thumbnail_url"]
    buffer = io.BytesIO()
    Image.new("RGB", (800, 400), "#b55c44").save(buffer, format="PNG")
    picture[0] = buffer.getvalue()
    client.post(f"/api/records/{identifier}/previews/retry")
    prepare_all()
    new = client.get(f"/api/records/{identifier}").json()["preview"]["thumbnail_url"]
    assert "?v=" in new and old != new
    assert client.get(new).status_code == 200


def test_legacy_empty_ready_requeues_once_and_failure_is_visible(client, monkeypatch):
    identifier = client.post("/api/captures", data={"text": "https://v.douyin.com/old/"}).json()["id"]
    with db.transaction() as session:
        row = session.scalar(select(RecordPreview).where(RecordPreview.record_id == identifier))
        row.status, row.items, row.generation_revision = "ready", [], 0
    def blocked(*args):
        raise AppError("域名 v.douyin.com 被解析为代理 Fake-IP，请调整DNS后重试。", "fake_ip")
    monkeypatch.setattr(link_preview, "static_page", blocked)
    prepare_all()
    detail = client.get("/api/records/" + identifier).json()
    assert detail["preview_status"] == "unavailable"
    assert detail["previews"][0]["error_code"] == "fake_ip"
    assert not previews.pending()
    assert client.post(f"/api/records/{identifier}/previews/retry").json()["status"] == "pending"
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(Record)) == 1


def test_real_browser_renders_metadata_and_rejects_challenge(monkeypatch, configure):
    """真实Chrome执行动态脚本，网络由明确替身供给；不访问任何外部站点。"""
    pytest.importorskip("playwright")
    configure(preview={"browser_timeout_seconds": 5})
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = '<title>文章标题</title><body><article>' + '可以阅读的真实文章内容。' * 20 + '</article><script>setTimeout(()=>{let m=document.createElement("meta");m.setAttribute("property","og:image");m.content="https://cdn.example/cover.jpg";document.head.append(m)},100)</script></body>'
            if "/challenge" in self.path:
                body = '<title>安全验证</title><body>请完成验证</body>'
            self.send_response(200)
            self.send_header("Content-Type", "text/html;charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    original_connect = socket.create_connection
    # 仅这个测试把已校验的虚拟公网目标连接到自建离线HTTP服务。
    monkeypatch.setattr(web, "public_address", lambda *a: "93.184.216.34")
    monkeypatch.setattr(socket, "create_connection", lambda address, **kwargs:
        original_connect(("127.0.0.1", server.server_port) if address[0] == "93.184.216.34" else address, **kwargs))
    try:
        result = asyncio.run(render("http://preview.example/article"))
        assert link_preview.PageMetadata(result["html"], result["url"]).candidates() == ["https://cdn.example/cover.jpg"]
        assert result.get("screenshot")
        with pytest.raises(AppError) as error:
            asyncio.run(render("http://preview.example/challenge"))
        assert error.value.code == "page_blocked"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.skipif(os.name != "nt", reason="验证本机Windows Job回收浏览器子进程树")
def test_browser_hard_timeout_cleans_owned_tree(monkeypatch, configure, tmp_path):
    from test_launcher_windows import assert_exited

    configure(preview={"browser_timeout_seconds": 0.1})
    marker = tmp_path / "preview-grandchild.pid"
    real_popen = subprocess.Popen
    child_code = f'import os,time; from pathlib import Path; Path({str(marker)!r}).write_text(str(os.getpid())); time.sleep(60)'
    parent_code = f'import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",{child_code!r}]); time.sleep(60)'
    owned = []
    def start(args, **options):
        process = real_popen([sys.executable, "-c", parent_code], **options)
        owned.append(process)
        return process
    monkeypatch.setattr(link_preview.subprocess, "Popen", start)
    with pytest.raises(AppError) as error:
        link_preview.render_page("https://example.com/")
    assert error.value.code == "preview_timeout"
    assert marker.exists() and owned[0].poll() is not None
    assert_exited(int(marker.read_text()))
