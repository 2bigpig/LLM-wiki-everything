"""平台元数据与旧读取入口；正文统一优先获取音轨并交给本地SenseVoice。"""

import hashlib
import html
import json
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations.storage import storage_path
from wiki_app.integrations.web import public_address
from wiki_app.models import Attachment


def is_platform_video(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host in ("youtu.be", "b23.tv"):
        return True
    if host == "youtube.com" or host.endswith(".youtube.com"):
        return parts.path == "/watch" or parts.path.startswith("/shorts/")
    return (host == "bilibili.com" or host.endswith(".bilibili.com")) and parts.path.startswith(
        "/video/"
    )


def seconds(value: str) -> float:
    result = 0.0
    for part in value.replace(",", ".").split(":"):
        result = result * 60 + float(part)
    return result


def parse_vtt(content: str) -> list[dict]:
    """保留字幕原始时间，移除显示标签与完全重复的连续字幕。"""
    segments = []
    for block in re.split(r"\n\s*\n", content.replace("\r\n", "\n")):
        lines = block.splitlines()
        for index, line in enumerate(lines):
            match = re.match(r"([\d:.,]+)\s+-->\s+([\d:.,]+)", line)
            if match:
                value = html.unescape(re.sub(r"<[^>]+>", "", "\n".join(lines[index + 1 :]))).strip()
                if value and (not segments or segments[-1]["text"] != value):
                    segments.append(
                        {"text": value, "start": seconds(match[1]), "end": seconds(match[2])}
                    )
                break
    return segments


def run_downloader(args: list[str], timeout: int):
    from wiki_app.integrations.browser_network import public_browser_network

    try:
        with public_browser_network(time.monotonic() + timeout) as (proxy, errors):
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "yt_dlp",
                    "--ignore-config",
                    "--proxy", proxy,
                    "--no-playlist",
                    "--no-progress",
                    "--socket-timeout",
                    str(get_settings().downloader_socket_timeout_seconds),
                    "--retries",
                    str(get_settings().downloader_retries),
                    *args,
                ],
                capture_output=True,
                timeout=timeout,
                check=False,
            )
            if errors:
                raise errors[0]
            return result
    except subprocess.TimeoutExpired as exc:
        raise AppError("平台素材获取超时，请补充字幕或上传本地文件。", "platform_failed") from exc


def platform_folder(url: str, record_id: str, version: int):
    """混合收藏里的不同视频不能共用字幕、元数据或下载文件。"""
    identity = hashlib.sha256(url.encode()).hexdigest()[:20]
    return storage_path(f"derived/platform-{record_id}-v{version}/{identity}")


def platform_metadata(url: str, record_id: str, version: int):
    """优先复用读取阶段信息；旧资料只读取元数据，不下载完整视频。"""
    if not is_platform_video(url):
        raise AppError("不支持此视频平台。")
    parts = urlsplit(url)
    public_address(parts.hostname, parts.port or 443)
    folder = platform_folder(url, record_id, version)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "source.info.json"
    if not path.is_file():
        run_downloader(["--paths", str(folder), "-o", "source.%(ext)s", "--skip-download",
            "--write-info-json", "--", url], get_settings().web_timeout_seconds)
    if not path.is_file() or path.stat().st_size > get_settings().web_max_bytes:
        raise AppError("暂未取得视频封面信息。", "preview_unavailable")
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"thumbnail": data.get("thumbnail"), "duration": data.get("duration")}


def read_platform_video(url: str, record_id: str, version: int) -> tuple[list[dict], Attachment | None]:
    """兼容旧调用签名，字幕不再替代实际音轨转写。"""
    from wiki_app.integrations.media_download import download_media

    return [], download_media(url, record_id, version)
