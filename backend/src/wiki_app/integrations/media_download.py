"""受控音频优先下载；登录凭据仅在助手进程内存使用，FFmpeg只处理本地文件。"""

import hashlib
import json
import os
import subprocess
import sys
import time
from http.cookiejar import Cookie, DefaultCookiePolicy
from uuid import uuid4

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations.storage import storage_path
from wiki_app.models import Attachment, new_id


def download_media(url, record_id, version, *, cookies=None, user_agent=None):
    """子进程硬超时不留下带Cookie的中间文件或下载日志。"""
    request = {"url": url, "record_id": record_id, "version": version,
               "cookies": cookies or [], "user_agent": user_agent}
    try:
        response = subprocess.run([sys.executable, "-X", "utf8", "-m", __name__],
            input=json.dumps(request).encode(), capture_output=True,
            timeout=get_settings().media_download_timeout_seconds + 5, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        result = json.loads(response.stdout) if response.returncode == 0 and len(response.stdout) < 100000 else {}
    except subprocess.TimeoutExpired:
        raise AppError("音轨下载超时，请稍后重试或上传本地文件。", "media_timeout") from None
    if not result or result.get("error"):
        raise AppError(result.get("error", "音轨获取失败，请上传本地文件或检查页面访问权限。"), result.get("code", "media_download_failed"))
    return Attachment(id=new_id(), record_id=record_id, derived=True, **result)


def fetch_media(request):
    """所有清单、重定向、CDN及分片都经固定公网IP的临时代理。"""
    import yt_dlp
    from yt_dlp.utils import determine_protocol

    from wiki_app.integrations.browser_network import public_browser_network

    settings = get_settings()
    folder = storage_path(f"derived/audio-{request['record_id']}-v{request['version']}/{uuid4().hex}")
    folder.mkdir(parents=True, exist_ok=True)
    limit = min(settings.discovery.download_max_bytes, settings.max_upload_mb * 1024 * 1024)

    class Quiet:
        def debug(self, *args, **kwargs):
            pass

        info = warning = error = debug

    def formats(context):
        allowed = [f for f in context.get("formats", []) if f.get("acodec") != "none"
                   and determine_protocol(f) in ("http", "https", "m3u8_native", "http_dash_segments")
                   and not f.get("has_drm")]
        if not allowed:
            raise AppError("未找到可安全读取的音轨，可能为受保护或不支持的媒体。", "media_unavailable")
        yield max(allowed, key=lambda f: (f.get("vcodec") == "none", f.get("abr") or f.get("tbr") or 0))

    network_errors = []
    try:
        with public_browser_network(time.monotonic() + settings.media_download_timeout_seconds,
                                    max_transfer_bytes=limit * 2) as (proxy, errors):
            network_errors = errors
            options = {"proxy": proxy, "format": formats, "outtmpl": str(folder / "audio.%(ext)s"),
                "noplaylist": True, "playlistend": 1, "lazy_playlist": True,
                "logger": Quiet(), "quiet": True, "no_warnings": True, "noprogress": True,
                "socket_timeout": settings.downloader_socket_timeout_seconds, "retries": settings.downloader_retries,
                "fragment_retries": settings.downloader_retries, "concurrent_fragment_downloads": 1,
                "max_filesize": limit, "hls_prefer_native": True, "external_downloader": {"m3u8": "native"},
                # 禁止下载器退回不受控的FFmpeg网络请求；选单轨无需合并。
                "ffmpeg_location": str(folder / "disabled-external-tools"),
                "cachedir": False, "writeinfojson": False, "writethumbnail": False,
                "http_headers": {"User-Agent": request.get("user_agent") or "Mozilla/5.0"}}
            with yt_dlp.YoutubeDL(options) as downloader:
                downloader.cookiejar.set_policy(DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain))
                for value in request.get("cookies", []):
                    domain = value["domain"]
                    downloader.cookiejar.set_cookie(Cookie(0, value["name"], value["value"], None, False,
                        domain, domain.startswith("."), domain.startswith("."), value.get("path") or "/", True,
                        value.get("secure", False), int(value["expires"]) if value.get("expires", -1) > 0 else None,
                        False, None, None, {}))
                info = downloader.extract_info(request["url"], download=False)
                if not info or info.get("entries") is not None or info.get("is_live"):
                    raise AppError("请提交单条已发布媒体，暂不采集直播或播放列表。", "unsupported_media")
                if info.get("duration") and info["duration"] > settings.max_media_minutes * 60:
                    raise AppError("媒体超过时长限制，请裁剪后上传。", "media_limit")
                if determine_protocol(info) not in ("http", "https", "m3u8_native", "http_dash_segments"):
                    raise AppError("媒体协议不支持安全下载。", "unsupported_media")
                downloader.process_info(info)
            if errors:
                raise errors[0]
        files = [p for p in folder.iterdir() if p.is_file() and p.suffix not in (".part", ".ytdl")]
        if len(files) != 1 or not files[0].stat().st_size:
            raise AppError("未取得完整媒体文件。", "media_unavailable")
        path = files[0]
        if path.stat().st_size > limit:
            raise AppError("音轨超过大小限制。", "too_large")
        # 后续FFprobe确认真实媒体格式；MIME仅用于本站原件展示。
        from wiki_app.integrations.storage import FILE_TYPES

        sha = hashlib.sha256()
        with path.open("rb") as stream:
            while block := stream.read(1024 * 1024):
                sha.update(block)
        return {"filename": path.name, "storage_key": path.relative_to(settings.data_dir.resolve()).as_posix(),
                "media_type": FILE_TYPES.get(path.suffix, "application/octet-stream"),
                "size": path.stat().st_size, "sha256": sha.hexdigest()}
    except AppError:
        raise
    except Exception:
        if network_errors:
            raise network_errors[0] from None
        raise AppError("音轨获取失败，站点可能要求登录或尚无下载适配，请检查授权或上传本地文件。", "media_download_failed") from None


if __name__ == "__main__":
    try:
        result = fetch_media(json.loads(sys.stdin.buffer.read()))
    except AppError as exc:
        result = {"error": exc.message, "code": exc.code}
    except Exception:
        result = {"error": "媒体下载组件不可用。", "code": "media_download_failed"}
    sys.stdout.write(json.dumps(result))
