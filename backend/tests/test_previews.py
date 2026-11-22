"""预览的真实位图/FFmpeg、版本隔离与公网封面安全，不依赖 LLM/GPU。"""

import asyncio
import io
import socket
import sys
from email.message import Message
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from media_fixtures import make_media
from PIL import Image
from sqlalchemy import func, select
from test_capture_postgres import native  # noqa: F401

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations import link_preview, platform_video, web
from wiki_app.integrations.storage import storage_path
from wiki_app.main import app
from wiki_app.models import Attachment, Record, RecordPreview, Source
from wiki_app.modules.library import previews


def image_bytes():
    output = io.BytesIO()
    Image.new("RGB", (800, 400), "#466bbb").save(output, format="PNG")
    return output.getvalue()


def finish_record(identifier):
    with db.transaction() as session:
        session.get(Record, identifier).status = "waiting_configuration"


def generate_for(identifier):
    finish_record(identifier)
    for task_id in previews.pending():
        previews.generate(task_id)


def test_mixed_images_failure_fallback_version_and_path_validation(client, monkeypatch):
    saved = client.post("/api/captures", data={"text": "Rerank 混合预览"}, files=[
        ("files", ("broken.png", b"not an image", "image/png")),
        ("files", ("real.png", image_bytes(), "image/png")),
        ("files", ("notes.txt", b"original notes", "text/plain")),
    ]).json()
    identifier = saved["id"]
    # GET 既不能联网也不能抽帧，当前无预览时为 null。
    monkeypatch.setattr(web, "fetch_bytes", lambda *a, **kw: pytest.fail("列表不能联网"))
    assert client.get("/api/records").json()["items"][0]["preview"] is None
    generate_for(identifier)
    detail = client.get("/api/records/" + identifier).json()
    assert detail["preview"]["label"] == "real.png"
    assert len(detail["previews"]) == 2
    assert detail["previews"][0]["thumbnail_url"] is None
    url = detail["preview"]["thumbnail_url"]
    response = client.get(url)
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
    thumb = Image.open(io.BytesIO(response.content))
    assert thumb.size == (640, 320) and not thumb.getexif()
    assert "storage_key" not in str(detail["previews"])
    other = client.post("/api/captures", data={"text": "其他收藏"}).json()["id"]
    assert client.get(url.replace(identifier, other)).status_code == 404
    assert client.get(url.replace("/previews/1/", "/previews/999/")).status_code == 404
    assert client.get("/api/records?kind=mixed").json()["items"][0]["preview"]["thumbnail_url"] == url
    # 新版本独立准备，历史图片继续可读，不改变旧的来源ID或原件。
    client.post(f"/api/records/{identifier}/reread")
    assert client.get(f"/api/records/{identifier}").json()["preview"] is None
    generate_for(identifier)
    assert client.get(url).status_code == 200
    with db.SessionLocal() as session:
        assert session.scalar(select(func.count()).select_from(RecordPreview).where(
            RecordPreview.record_id == identifier)) == 2
        assert session.scalar(select(func.count()).select_from(Attachment).where(
            Attachment.record_id == identifier)) == 3
    # 元数据遭破坏也不能越过该记录的预览子目录。
    with db.transaction() as session:
        row = session.scalar(select(RecordPreview).where(RecordPreview.record_id == identifier, RecordPreview.version == 1))
        items = [dict(i) for i in row.items]
        items[1]["thumbnail_key"] = "config.yaml"
        row.items = items
    assert client.get(url).status_code == 404


def test_real_video_frame_reuse_and_missing_file(client, tmp_path, monkeypatch):
    folder = make_media(tmp_path / "fixtures")
    saved = client.post("/api/captures", files={"files": (
        "clip.mp4", (folder / "sample.mp4").read_bytes(), "video/mp4")}).json()
    identifier = saved["id"]
    generate_for(identifier)
    detail = client.get(f"/api/records/{identifier}").json()
    assert detail["preview"]["kind"] == "video" and detail["preview"]["duration_seconds"] >= 3
    item = detail["previews"][0]
    assert client.get(item["thumbnail_url"]).status_code == 200
    assert client.get(item["media_url"], headers={"Range": "bytes=0-31"}).status_code == 206
    with db.transaction() as session:
        attachment = session.get(Attachment, item["attachment_id"])
        key = "derived/existing-frame.png"
        storage_path(key).parent.mkdir(parents=True, exist_ok=True)
        storage_path(key).write_bytes(image_bytes())
        session.add(Source(record_id=identifier, version=1, origin=attachment.id, ordinal=0,
            text="已采样画面", search_text="画面", method="video_ocr",
            locator={"attachment_id": attachment.id, "frame": key}))
    original_command = previews.media.command
    monkeypatch.setattr(previews.media, "command", lambda *a, **kw: pytest.fail("已有帧不再抽取"))
    assert client.post(f"/api/records/{identifier}/previews/retry").status_code == 200
    generate_for(identifier)
    monkeypatch.setattr(previews.media, "command", original_command)
    with db.transaction() as session:
        source = session.scalar(select(Source).where(Source.record_id == identifier))
        source.locator = {"attachment_id": item["attachment_id"]}
        storage_path(attachment.storage_key).unlink()
    client.post(f"/api/records/{identifier}/previews/retry")
    generate_for(identifier)
    assert client.get(f"/api/records/{identifier}").json()["preview_status"] == "partial"
    assert client.get(item["media_url"]).status_code == 404


def test_subtitle_only_platform_local_cover_and_no_video_download(client, monkeypatch):
    saved = client.post("/api/captures", data={"text": "https://youtu.be/preview-one\nhttps://youtu.be/preview-two"}).json()
    calls = []
    def metadata(url, record_id, version):
        calls.append(url)
        if url.endswith("one"):
            raise AppError("获取失败")
        return {"thumbnail": "https://images.example.com/cover.png", "duration": 120}
    monkeypatch.setattr(platform_video, "platform_metadata", metadata)
    def no_page(*args):
        raise AppError("测试来源没有封面。", "preview_unavailable")
    monkeypatch.setattr(link_preview, "static_page", no_page)
    monkeypatch.setattr(link_preview, "render_page", no_page)
    monkeypatch.setattr(web, "fetch_bytes", lambda *a, **kw: (image_bytes(), "https://images.example.com/cover.png", "utf-8"))
    generate_for(saved["id"])
    detail = client.get("/api/records/" + saved["id"]).json()
    assert len(calls) == 2
    assert detail["preview"]["source_url"].endswith("two")
    assert detail["previews"][1]["media_url"] is None
    assert client.get(detail["preview"]["thumbnail_url"]).status_code == 200
    assert detail["attachments"] == []
    client.post(f"/api/records/{saved['id']}/archive")
    assert client.post(f"/api/records/{saved['id']}/previews/retry").status_code == 400
    assert not previews.pending()


def test_platform_metadata_is_cached_and_never_downloads_media(environment, monkeypatch):
    calls = []
    monkeypatch.setattr(platform_video, "public_address", lambda *a: "93.184.216.34")
    def downloader(args, timeout):
        calls.append(args)
        folder = platform_video.platform_folder(args[-1], "record", 1)
        (folder / "source.info.json").write_text('{"thumbnail":"https://example.com/a.jpg","duration":5}')
    monkeypatch.setattr(platform_video, "run_downloader", downloader)
    assert platform_video.platform_metadata("https://youtu.be/one", "record", 1)["duration"] == 5
    platform_video.platform_metadata("https://youtu.be/one", "record", 1)
    assert len(calls) == 1 and "--skip-download" in calls[0]
    assert platform_video.platform_folder("https://youtu.be/one", "record", 1) != platform_video.platform_folder("https://youtu.be/two", "record", 1)


def test_thumbnail_pixel_limit_and_reject_non_bitmap(environment, configure):
    configure(processing={"image_max_pixels": 100000})
    with pytest.raises(AppError):
        previews.thumbnail(io.BytesIO(image_bytes()), storage_path("derived/limited.jpg"))
    with pytest.raises(Exception):
        previews.thumbnail(io.BytesIO(b'<svg onload="alert(1)"/>'), storage_path("derived/svg.jpg"))
    assert not storage_path("derived/svg.jpg").exists()


def test_external_cover_redirect_type_and_byte_limits(monkeypatch):
    headers = Message()
    headers["Content-Type"] = "image/png"
    response = MagicMock(status=302, headers=headers)
    response.getheader.side_effect = lambda name, default="": {"Location": "http://private.example/cover"}.get(name, default)
    monkeypatch.setattr(web.http.client, "HTTPConnection", lambda *a, **kw: SimpleNamespace(
        request=lambda *a, **kw: None, getresponse=lambda: response, close=lambda: None))
    monkeypatch.setattr(web.socket, "create_connection", lambda *a, **kw: MagicMock())
    monkeypatch.setattr(web.socket, "getaddrinfo", lambda host, *a, **kw: [(
        socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1" if host == "private.example" else "93.184.216.34", 80))])
    with pytest.raises(AppError, match="公网"):
        web.fetch_bytes("http://public.example/cover", accepted=("image/",))
    response.status = 200
    headers.replace_header("Content-Type", "text/html; fake=image/png")
    response.getheader.side_effect = lambda *a: "text/html; fake=image/png"
    with pytest.raises(AppError) as error:
        web.fetch_bytes("http://public.example/cover", accepted=("image/",))
    assert error.value.code == "unsupported_content"
    headers.replace_header("Content-Type", "image/png")
    response.getheader.side_effect = lambda *a: "image/png"
    response.read.return_value = b"12345"
    with pytest.raises(AppError) as error:
        web.fetch_bytes("http://public.example/cover", max_bytes=4, accepted=("image/",))
    assert error.value.code == "too_large"


def test_preview_postgres_real_queue_and_concurrent_backfill(native):  # noqa: F811
    """真实 PostgreSQL 随机 schema + 队列消费；不触碰用户资料或队列。"""
    from concurrent.futures import ThreadPoolExecutor

    import procrastinate
    from alembic import command

    engine, config = native
    # 必须显式创建隔离表；create_all 的 checkfirst 会看见 public 表并跳过。
    command.upgrade(config, "head")
    db.prepare_runtime_schema(engine)
    db.prepare_runtime_schema(engine)
    with TestClient(app) as client:
        identifier = client.post("/api/captures", files={"files": ("real.png", image_bytes(), "image/png")}).json()["id"]
        finish_record(identifier)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: previews.pending(), range(2)))
        with db.SessionLocal() as session:
            assert session.scalar(select(func.count()).select_from(RecordPreview)) == 1
            task_id = session.scalar(select(RecordPreview.id))
        queue = procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=get_settings().postgres_dsn))
        @queue.task(queue="preview_verify")
        def generate(preview_id):
            from wiki_app.worker import prepare_preview

            prepare_preview.func(preview_id)
        async def consume():
            async with queue.open_async():
                await queue.schema_manager.apply_schema_async()
                await generate.configure(lock=task_id, queueing_lock=task_id).defer_async(preview_id=task_id)
                await queue.run_worker_async(queues=["preview_verify"], wait=False, concurrency=1,
                    install_signal_handlers=False, listen_notify=False)
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None) as runner:
            runner.run(consume())
        detail = client.get(f"/api/records/{identifier}").json()
        assert detail["preview_status"] == "ready"
        assert client.get(detail["preview"]["thumbnail_url"]).status_code == 200
