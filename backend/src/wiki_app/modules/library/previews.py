"""本地媒体预览与版本隔离；失败不改变原件、来源状态或 LLM 任务。"""

import hashlib
import io
import logging
import math
import threading
import time
from contextlib import contextmanager
from uuid import NAMESPACE_URL, uuid5

from PIL import Image, ImageOps
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations import link_preview, media, platform_video, web
from wiki_app.integrations.storage import storage_path
from wiki_app.models import Attachment, CaptureInput, Record, RecordPreview, Source, now
from wiki_app.modules.capture.evidence import input_in_version, source_in_version
from wiki_app.modules.graph.outbox import request_projection

logger = logging.getLogger(__name__)
GENERATION_REVISION = 2


def request_preview(session, record_id, version, retry=False):
    """确定性ID配合任务锁，同一版本只保留一份预览待办。"""
    identifier = str(uuid5(NAMESPACE_URL, f"preview:{record_id}:{version}"))
    row = session.get(RecordPreview, identifier)
    if row is None:
        row = RecordPreview(id=identifier, record_id=record_id, version=version, status="pending", items=[])
        # 多个 Worker 同时补齐历史待办，冲突仅回滚这个保存点。
        try:
            with session.begin_nested():
                session.add(row)
                session.flush()
        except IntegrityError:
            row = session.get(RecordPreview, identifier)
            if row is None:
                raise  # 只吸收相同待办竞争，外键/结构错误不能伪装为成功。
    elif retry and row.status != "pending":
        row.status = "pending"
        row.items = [{**item, "reused": False} for item in row.items]
    return row


def reuse_previews(session, record, old_version, pairs):
    """新版本沿用已登记的旧封面，暂不为待确认的新链接派发网络任务。"""
    old = session.scalar(select(RecordPreview).where(
        RecordPreview.record_id == record.id, RecordPreview.version == old_version,
    ))
    if not old:
        return
    row = request_preview(session, record.id, record.version)
    row.items = [
        {**item, "id": pairs[item["id"]][1].id, "reused": True,
         "thumbnail_version": item.get("thumbnail_version", old_version)}
        for item in old.items if item["id"] in pairs and item.get("thumbnail_key")
    ]


def pending():
    """Worker 分批为历史资料准备待办；GET 列表绝不访问外网或运行抽帧。"""
    with db.transaction() as session:
        records = session.scalars(select(Record).where(Record.archived.is_(False), Record.status != "pending_update",
            ~select(RecordPreview.id).where(RecordPreview.record_id == Record.id,
                RecordPreview.version == Record.version).exists())
            .order_by(Record.created_at.desc()).limit(get_settings().dispatch_batch_size))
        for record in records:
            request_preview(session, record.id, record.version)
        # 只补齐当前版本的旧链接预览，修订号确保失败后不会每轮无限重试。
        for row in session.scalars(select(RecordPreview).join(Record).where(
            RecordPreview.version == Record.version, Record.archived.is_(False), Record.status != "pending_update",
            RecordPreview.generation_revision < GENERATION_REVISION, RecordPreview.status != "pending",
            select(CaptureInput.id).where(CaptureInput.record_id == Record.id,
                CaptureInput.version == Record.version, CaptureInput.kind == "url",
                CaptureInput.included.is_(True)).exists()).limit(get_settings().dispatch_batch_size)):
            row.status = "pending"
    with db.SessionLocal() as session:
        return list(session.scalars(select(RecordPreview.id).join(Record).where(
            RecordPreview.status == "pending", RecordPreview.version == Record.version,
            Record.archived.is_(False), Record.status != "pending_update").limit(get_settings().dispatch_batch_size)))


def thumbnail(source, target):
    """只接受可解码位图；限制像素并重新编码，剥离脚本、外链和EXIF。"""
    settings = get_settings()
    with Image.open(source) as original:
        if original.format not in ("JPEG", "PNG", "WEBP") or original.width * original.height > settings.image_max_pixels:
            raise AppError("封面格式或像素数量不支持。", "preview_unavailable")
        image = ImageOps.exif_transpose(original).convert("RGB")
        image.thumbnail((settings.preview.thumbnail_width, settings.preview.thumbnail_width))
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".tmp")
        image.save(temporary, format="JPEG", quality=settings.preview.jpeg_quality)
        temporary.replace(target)


def video_frame(attachment, target, sources):
    """优先复用本附件已有OCR帧；缺少时只抽取一帧，不触发推理。"""
    for source in sources:
        if source.locator.get("attachment_id") == attachment.id and source.locator.get("frame"):
            path = storage_path(source.locator["frame"])
            if path.is_file():
                thumbnail(path, target)
                return None
    info = media.probe(storage_path(attachment.storage_key))
    if not info["video"]:
        raise AppError("未取得视频画面。", "preview_unavailable")
    target.parent.mkdir(parents=True, exist_ok=True)
    frame = target.with_suffix(".frame.jpg")
    try:
        media.command(["ffmpeg", "-nostdin", "-v", "error", "-y", "-ss", str(min(1, info["duration"] / 2)),
            "-i", str(storage_path(attachment.storage_key)), "-frames:v", "1", "-vf",
            f"scale={get_settings().preview.thumbnail_width}:-2", str(frame)])
        thumbnail(frame, target)
    finally:
        frame.unlink(missing_ok=True)
    return info["duration"]


def generate(identifier):
    """每个候选独立失败，主封面由第一个成功候选决定；不污染知识证据。"""
    with db.SessionLocal() as session:
        row = session.get(RecordPreview, identifier)
        if not row or row.status != "pending":
            return
        record = session.get(Record, row.record_id)
        if not record or record.archived or record.version != row.version or record.status == "pending_update":
            return
        inputs = list(session.scalars(select(CaptureInput).where(CaptureInput.record_id == record.id,
            CaptureInput.version == row.version, CaptureInput.included.is_(True)).order_by(CaptureInput.position)))
        attachments = {a.id: a for a in session.scalars(select(Attachment).where(Attachment.record_id == record.id))}
        rows = list(session.execute(select(Source, input_in_version(row.version)).where(
            Source.record_id == record.id, source_in_version(row.version),
        )))
        sources = [source for source, _ in rows]
        previous = {value["id"]: value for value in row.items}
    items = []
    for item in inputs:
        old = previous.get(item.id)
        if old and old.get("reused") and old.get("thumbnail_key") and storage_path(old["thumbnail_key"]).is_file():
            items.append(old)
            continue
        attachment = attachments.get(item.attachment_id)
        if item.kind == "url":
            # 已下载的平台媒体只能通过同一来源的证据定位，不能误配其他视频。
            matched = next((attachments.get(s.locator.get("attachment_id")) for s, input_id in rows
                if input_id == item.id and s.locator.get("attachment_id") in attachments
                and attachments[s.locator["attachment_id"]].media_type.startswith("video/")), None)
            attachment = matched or attachment
            is_video = matched or platform_video.is_platform_video(item.url or "") or link_preview.is_douyin(item.url or "")
            kind = "video" if is_video else "image"
        elif attachment and attachment.media_type.startswith(("image/", "video/")):
            kind = "video" if attachment.media_type.startswith("video/") else "image"
        else:
            continue
        value = {"id": item.id, "kind": kind, "label": attachment.filename if attachment else item.label,
            "attachment_id": attachment.id if attachment else None, "source_url": item.url if item.kind == "url" else None,
            "thumbnail_key": None, "duration_seconds": None, "status": "unavailable",
            "origin": ("platform_cover" if kind == "video" else "page_image") if item.kind == "url" else (
                "uploaded_image" if kind == "image" else "video_frame"),
            "error_code": None, "error_message": None}
        target = storage_path(f"derived/previews/{record.id}/v{row.version}/{item.id}.jpg")
        try:
            if attachment:
                if kind == "image":
                    thumbnail(storage_path(attachment.storage_key), target)
                else:
                    value["duration_seconds"] = video_frame(attachment, target, sources)
            else:
                prepare_url(item.url, record, row.version, value, target)
            value["thumbnail_key"] = target.relative_to(get_settings().data_dir.resolve()).as_posix()
            value["thumbnail_digest"] = hashlib.sha256(target.read_bytes()).hexdigest()[:12]
            value["status"] = "ready"
        except Exception as exc:
            value["error_code"] = exc.code if isinstance(exc, AppError) else "preview_failed"
            value["error_message"] = str(exc) if isinstance(exc, AppError) else "预览暂时无法生成，请检查原件或稍后重试。"
            old = previous.get(item.id)
            if old and old.get("thumbnail_key") and storage_path(old["thumbnail_key"]).is_file():
                # 重试失败仍保留上次可读画面，不把已成功的来源清空。
                for key in ("thumbnail_key", "thumbnail_digest", "thumbnail_version", "origin", "duration_seconds"):
                    value[key] = old.get(key)
                value["status"] = "ready"
            logger.warning("预览未完成 record_id=%s input_id=%s error=%s", record.id, item.id, type(exc).__name__)
        items.append(value)
    with db.transaction() as session:
        current = session.get(Record, record.id, with_for_update=True)
        stored = session.get(RecordPreview, identifier)
        if not stored or not current or current.deleted_at:
            return
        stored.items = items
        successes = any(i["thumbnail_key"] for i in items)
        stored.status = "not_applicable" if not items else "partial" if successes and any(i["error_code"] for i in items) else "ready" if successes else "unavailable"
        stored.generation_revision = GENERATION_REVISION
        if current.version == row.version and not current.archived:
            # 预览完成也是资料更新，让已打开的图谱自动取得画面。
            current.updated_at = now()
            from wiki_app.modules.capture.rules import link_identity
            from wiki_app.modules.capture.service import resource_for

            redirected = False
            for value in items:
                if value.get("source_url") and value["thumbnail_key"]:
                    identity, canonical = link_identity(value["source_url"])
                    capture = session.get(CaptureInput, value["id"])
                    resource_id = resource_for(session, "url", identity, canonical, canonical).id
                    redirected |= capture.resource_id != resource_id
                    capture.url = canonical
                    capture.resource_id = resource_id
            if redirected:
                request_projection(session, "record", current.id, current.version, reason="preview_resource_redirected")


def prepare_url(url, record, version, value, target):
    """平台元数据、网页元数据、动态页面逐层回退；无需正文或字幕成功。"""
    last_error = None

    def download(candidates, origin):
        nonlocal last_error
        for candidate in candidates:
            try:
                body, _, _ = web.fetch_bytes(candidate, accepted=("image/",))
                thumbnail(io.BytesIO(body), target)
                value["origin"] = origin
                return True
            except Exception as exc:
                last_error = exc
        return False

    if platform_video.is_platform_video(url):
        try:
            info = platform_video.platform_metadata(url, record.id, version)
            duration = info.get("duration")
            if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(duration) and duration > 0:
                value["duration_seconds"] = duration
            if info.get("thumbnail") and download([info["thumbnail"]], "platform_cover"):
                return
        except Exception as exc:
            last_error = exc
    try:
        metadata, final_url = link_preview.static_page(url)
        value["source_url"] = final_url
        if download(metadata.candidates(), "platform_cover" if link_preview.is_douyin(final_url) else "page_image"):
            return
    except Exception as exc:
        if isinstance(exc, AppError) and exc.code in ("unsafe_url", "fake_ip"):
            raise
        last_error = exc
    if get_settings().preview.browser_enabled:
        with browser_slot():
            rendered = link_preview.render_page(value["source_url"])
        final_url = rendered["url"]
        value["source_url"] = final_url
        metadata = link_preview.PageMetadata(rendered["html"], final_url)
        if download([*rendered.get("candidates", []), *metadata.candidates()], "platform_cover" if link_preview.is_douyin(final_url) else "page_image"):
            return
        if rendered.get("screenshot"):
            thumbnail(io.BytesIO(rendered["screenshot"]), target)
            value["origin"] = "page_screenshot"
            return
    if isinstance(last_error, AppError):
        raise last_error
    raise AppError("未取得可用的封面或内容快照，可以稍后重试。", "preview_unavailable")


_browser_slots = threading.BoundedSemaphore(1)


@contextmanager
def browser_slot():
    """同一个Worker和多个Worker共同限流，不占用GPU锁。"""
    if db.engine.dialect.name != "postgresql":
        with _browser_slots:
            yield
        return
    with db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        key = None
        while key is None:
            for candidate in range(406020, 406020 + get_settings().preview.browser_concurrency):
                if connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": candidate}):
                    key = candidate
                    break
            if key is None:
                time.sleep(0.2)
        try:
            yield
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})


def public_items(session, row):
    if not row:
        return []
    # 引用的附件必须属于这个收藏，客户端不能提供任意 storage_key 或外链代理地址。
    attachments = set(session.scalars(select(Attachment.id).where(Attachment.record_id == row.record_id)))
    return [{"id": value["id"], "kind": value["kind"], "label": value["label"],
        "thumbnail_url": thumbnail_url(row, value) if value.get("thumbnail_key") else None,
        "attachment_id": value.get("attachment_id") if value.get("attachment_id") in attachments else None,
        "media_url": "/api/files/" + value["attachment_id"] if value.get("attachment_id") in attachments else None,
        "source_url": value.get("source_url"), "duration_seconds": value.get("duration_seconds"),
        "origin": value.get("origin"), "status": value.get("status", "ready"),
        "error_code": value.get("error_code"), "error_message": value.get("error_message")}
        for value in row.items]


def thumbnail_url(row, value):
    """内容变化才更新URL，重试后的新图片不会被浏览器继续复用旧缓存。"""
    return f"/api/records/{row.record_id}/previews/{row.version}/{value['id']}" + (
        "?v=" + value["thumbnail_digest"] if value.get("thumbnail_digest") else "")


def for_records(session, records):
    """批量读取预览元数据，避免每个收藏再发一次请求或触发生成。"""
    if not records:
        return {}
    versions = {r.id: r.version for r in records}
    result = {}
    for row in session.scalars(select(RecordPreview).where(RecordPreview.record_id.in_(versions))):
        if row.version == versions[row.record_id]:
            # 列表不需要媒体附件地址，避免额外逐条查询。
            first = next((i for i in row.items if i.get("thumbnail_key")), None)
            if first:
                result[row.record_id] = {"kind": first["kind"], "label": first["label"],
                    "thumbnail_url": thumbnail_url(row, first),
                    "duration_seconds": first.get("duration_seconds"), "origin": first.get("origin")}
    return result


def image_path(session, record_id, version, item_id):
    if not session.get(Record, record_id):
        raise AppError("收藏不存在。", "not_found", 404)
    row = session.scalar(select(RecordPreview).where(RecordPreview.record_id == record_id, RecordPreview.version == version))
    value = next((i for i in row.items if i["id"] == item_id and i.get("thumbnail_key")), None) if row else None
    if not value:
        raise AppError("预览尚未生成。", "not_found", 404)
    path = storage_path(value["thumbnail_key"])
    thumbnail_version = value.get("thumbnail_version") or version
    expected = storage_path(f"derived/previews/{record_id}/v{thumbnail_version}")
    if not path.is_relative_to(expected) or not path.is_file():
        raise AppError("预览文件不存在。", "not_found", 404)
    return path
