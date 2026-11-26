"""复合来源的发现和读取；一个失败分支不能回滚其他成功分支。"""

import hashlib
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from sqlalchemy import select

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations import content_discovery, ego_session, web
from wiki_app.integrations.extraction import file_parts, read_part
from wiki_app.integrations.storage import storage_path
from wiki_app.models import Attachment, CapturePart, new_id

WAIT_CODES = {"browser_authorization_required", "browser_action_required", "browser_busy", "browser_timeout", "browser_unavailable", "browser_no_content"}


def descriptor(key, kind, label, **payload):
    return {"key": key, "kind": kind, "label": label, "payload": payload}


def discover_input(record, item):
    """先生成可恢复的部分清单；Cookie始终留在返回值的临时上下文中。"""
    if item.kind == "text":
        text = item.text
        if item.origin == "body":
            text = content_discovery.user_body(text, bool(record.url))
        return [descriptor("text", "text", "收藏原因" if item.origin == "notes" else "输入文字",
            text=text, method="user_note" if item.origin == "notes" else "user_text",
            locator={"kind": "personal_note" if item.origin == "notes" else "original_text"})], {}, {}
    if item.kind == "file":
        with db.SessionLocal() as session:
            attachment = session.get(Attachment, item.attachment_id)
        if not attachment:
            raise AppError("附件记录不存在。", "file_missing")
        return file_parts(attachment), {}, {}
    url = item.url
    suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
    if suffix in (".mp4", ".webm", ".mkv", ".mov", ".m4a", ".mp3", ".wav", ".ogg", ".flac", ".m3u8", ".mpd"):
        return [descriptor("media:0", "remote_audio", "链接音轨", url=url)], {}, {}
    error = None
    discovered = {"url": url, "text": "", "media": [], "images": [], "metadata": {}, "blocked": False}
    try:
        content, final_url = web.fetch_html(url)
        discovered = content_discovery.discover_html(content, final_url)
    except AppError as exc:
        error = exc
        # 无扩展名的媒体地址也按服务端Content-Type判断，不能当网页正文读取。
        if exc.code == "unsupported_content":
            _, final_url, status, headers, _ = web.fetch_response(url, method="HEAD")
            mime = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
            if status == 200 and mime.startswith(("audio/", "video/")):
                return [descriptor("media:0", "remote_audio", "链接音轨", url=final_url)], {}, {}
    from wiki_app.integrations.link_preview import is_douyin
    from wiki_app.integrations.platform_video import is_platform_video

    if not get_settings().discovery.enabled:
        if error:
            raise error
        values = [descriptor("body", "text", "网页正文", text=discovered["text"], method="web", locator={"url": discovered["url"]})] if discovered["text"] else [
            descriptor("metadata-only", "notice", "未取得正文", message="扩展内容发现已关闭，未取得正文。")]
        return values, {**discovered["metadata"], "url": discovered["url"]}, {}
    video_page = is_platform_video(discovered["url"]) or is_douyin(discovered["url"]) or discovered.get("media_expected", False)
    dynamic = discovered["blocked"] or not discovered["text"] and not discovered["images"] or video_page and not discovered["media"]
    if get_settings().discovery.enabled and dynamic and get_settings().discovery.ego_enabled:
        try:
            rendered = ego_session.call_ego(discovered["url"])
            # 动态页面失败/空壳不能清空静态读取成功的正文和图片。
            for name in ("text", "media", "images", "subtitles", "metadata", "url", "media_expected"):
                if rendered.get(name):
                    discovered[name] = rendered[name]
            discovered.update({k: v for k, v in rendered.items() if k.startswith("_")})
            discovered["blocked"] = False
            error = None
        except AppError as exc:
            error = exc
    video_page = video_page or discovered.get("media_expected", False)
    parts = []
    if discovered["text"] and not discovered["blocked"]:
        parts.append(descriptor("body", "text", "作者配文" if video_page else "网页正文",
            text=discovered["text"], method="author_caption" if video_page else "web", locator={"url": discovered["url"]}))
    media = discovered["media"] or ([discovered["url"]] if video_page else [])
    for index, candidate in enumerate(media[:get_settings().discovery.max_media]):
        parts.append(descriptor(f"media:{index}", "remote_audio", f"音轨 {index + 1}", url=candidate,
            locator={"url": discovered["url"]}))
    for index, candidate in enumerate(discovered["images"][:get_settings().discovery.max_images]):
        parts.append(descriptor(f"image:{index}", "remote_image", f"正文图片 {index + 1}", url=candidate,
            locator={"url": discovered["url"], "image": index + 1}))
    for index, candidate in enumerate(discovered.get("subtitles", [])[:get_settings().discovery.max_media]):
        parts.append(descriptor(f"subtitles:{index}", "remote_subtitle", f"辅助字幕 {index + 1}", url=candidate,
            locator={"url": discovered["url"]}))
    if error:
        parts.append(descriptor("discovery", "discovery", "页面授权与内容发现", url=discovered["url"],
            error=error.message, error_code=error.code))
    if not parts:
        parts.append(descriptor("metadata-only", "notice", "未取得正文", message="仅取得标题或封面，未取得可分析内容。"))
    return parts, {**discovered["metadata"], "url": discovered["url"]}, {
        "cookies": discovered.get("_cookies", []), "user_agent": discovered.get("_user_agent")}


def store_parts(session, item, descriptors, metadata):
    """固定部分key，重复派发不能创建重复子部分。"""
    existing = {p.part_key: p for p in session.scalars(select(CapturePart).where(CapturePart.input_id == item.id))}
    for value in descriptors:
        if value["key"] not in existing:
            part = CapturePart(id=new_id(), input_id=item.id, part_key=value["key"], kind=value["kind"],
                label=value["label"], payload=value["payload"], metadata_json=metadata)
            session.add(part)
            existing[value["key"]] = part
    session.flush()
    return list(existing.values())


def read_content_part(record, item, part, credentials):
    """网络素材先落到本站，再交给OCR/ASR；临时凭据不复制到部分payload。"""
    payload = dict(part.payload)
    if part.kind == "discovery":
        raise AppError(payload.get("error", "内容发现需要人工处理。"), payload.get("error_code", "partial_read"))
    if part.kind == "remote_subtitle":
        from wiki_app.integrations.platform_video import parse_vtt

        body, _, _ = web.fetch_bytes(payload["url"], accepted=("text/vtt", "text/plain", "application/octet-stream"),
            headers_for_url=ego_session.scoped_headers(credentials.get("cookies", []), credentials.get("user_agent")))
        segments = parse_vtt(body.decode("utf-8-sig", errors="replace"))
        raw = [{"text": s["text"], "method": "platform_subtitles", "locator": {
            **payload.get("locator", {}), "start": s["start"], "end": s["end"]}} for s in segments
            if content_discovery.valid_text(s["text"]) and 0 <= s["start"] <= s["end"]]
        if not raw:
            raise AppError("字幕未取得有效文字，音轨转写单独处理。", "no_readable_content")
        return raw, ["辅助字幕独立保存，未替代音轨转写。"]
    if part.kind == "remote_audio":
        from wiki_app.integrations.media_download import download_media

        attachment = download_media(payload["url"], record.id, record.version, **credentials)
        # 下载成功立即保存本地定位，即使ASR失败，重试也不必重新下载音轨。
        with db.transaction() as session:
            from wiki_app.modules.capture.processing import checked_record

            checked_record(session, record.id, record.version)
            session.add(attachment)
            stored = session.get(CapturePart, part.id)
            payload = {"storage_key": attachment.storage_key,
                "locator": {**payload.get("locator", {}), "attachment_id": attachment.id, "filename": attachment.filename}}
            stored.kind, stored.payload = "audio", payload
        return read_part("audio", payload)
    if part.kind == "remote_image":
        # 仅接收真正图片，Pillow随后再次验证解码、像素与格式。
        body, _, _ = web.fetch_bytes(payload["url"], max_bytes=min(get_settings().web_max_bytes,
            get_settings().discovery.download_max_bytes), accepted=("image/",),
            headers_for_url=ego_session.scoped_headers(credentials.get("cookies", []), credentials.get("user_agent")))
        key = f"derived/{record.id}/content-images/{hashlib.sha256(body).hexdigest()}.png"
        path = storage_path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        local = {"storage_key": key, "locator": payload.get("locator", {}), "method": "web_ocr"}
        with db.transaction() as session:
            from wiki_app.modules.capture.processing import checked_record

            checked_record(session, record.id, record.version)
            stored = session.get(CapturePart, part.id)
            stored.kind, stored.payload = "image", local
        return read_part("image", local)
    return read_part(part.kind, payload)
