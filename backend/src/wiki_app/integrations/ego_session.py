"""通过 Ego Lite 读取本次收藏的已登录页面，网络请求走既有公网传输。"""

import base64
import http.client
import json
import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from urllib.parse import urlsplit
from urllib.request import Request
from uuid import uuid4

from wiki_app.config import get_settings
from wiki_app.errors import AppError


def scoped_headers(cookies, user_agent=None):
    """每个重定向目标重新按域/路径/HTTPS/有效期挑选Cookie，禁止直接复用Cookie头。"""
    jar = CookieJar(policy=DefaultCookiePolicy(strict_ns_domain=DefaultCookiePolicy.DomainStrictNonDomain))
    for value in cookies:
        domain = value["domain"]
        jar.set_cookie(Cookie(0, value["name"], value["value"], None, False, domain,
            domain.startswith("."), domain.startswith("."), value.get("path") or "/", True,
            value.get("secure", False), int(value["expires"]) if value.get("expires", -1) > 0 else None,
            False, None, None, {}))

    def headers(url):
        request = Request(url)
        jar.add_cookie_header(request)
        return {**({"User-Agent": user_agent} if user_agent else {}),
                **({"Cookie": request.get_header("Cookie")} if request.has_header("Cookie") else {})}

    return headers


def ego_cli():
    configured = get_settings().discovery.ego_cli
    if configured:
        path = Path(configured).expanduser()
        return str(path) if path.is_absolute() and path.is_file() else None
    if executable := shutil.which("ego-browser"):
        return executable
    # 安装器通过版本目录链接升级，不依赖当前终端刷新 PATH。
    path = Path.home() / ".local/share/ego/active_version_dir/ego-browser.exe"
    return str(path) if os.name == "nt" and path.is_file() else None


def probe_connection():
    """只调用本机浏览器桥接，检查不打开网页、不获取凭据、不占用采集锁。"""
    options = get_settings().discovery
    if not options.ego_enabled:
        raise AppError("已关闭 Ego Lite 登录态读取。", "browser_unavailable")
    cli = ego_cli()
    if not cli:
        raise AppError("未找到 Ego Lite，请打开应用完成首次设置后重试。", "browser_unavailable")
    try:
        completed = run_cli(cli, 'await listTaskSpaces(); console.log("EVERYTHING_EGO connected");',
                            options.ego_check_timeout_seconds)
        output = completed.stdout + b"\n" + completed.stderr
    except (OSError, subprocess.TimeoutExpired):
        raise AppError("Ego Lite 连接检查未完成，请确认应用已打开。", "browser_unavailable") from None
    if completed.returncode or b"EVERYTHING_EGO connected" not in output.splitlines():
        raise AppError("未连接 Ego Lite，请确认应用已打开并完成首次设置。", "browser_unavailable")
    return {"provider": "ego", "status": "connected", "enabled": True}


def run_cli(cli, source, timeout):
    return subprocess.run([cli, "nodejs"], input=source.encode("utf-8"), capture_output=True,
        timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        check=False)


def close_space(cli, marker, name, timeout):
    if not marker.is_file():
        return
    try:
        identity = int(marker.read_text(encoding="utf-8"))
        run_cli(cli, f"""const space = (await listTaskSpaces()).find(s => s.id === {identity} &&
            s.name === {json.dumps(name, ensure_ascii=True)} && s.ownership === "agent");
            if (space) await (await taskSpace(space.id)).finish({{keep: []}});""", timeout)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        pass


def call_ego(url):
    settings = get_settings()
    options = settings.discovery
    if not options.ego_enabled:
        raise AppError("已关闭 Ego Lite 登录态读取。", "browser_unavailable")
    cli = ego_cli()
    if not cli:
        raise AppError("未找到 Ego Lite，请打开应用完成首次设置后重试。", "browser_unavailable")
    from wiki_app.integrations.web import public_address
    from wiki_app.modules.library.service import normalize_url

    url = normalize_url(url)
    target = urlsplit(url)
    public_address(target.hostname, target.port or (443 if target.scheme == "https" else 80))

    from wiki_app.integrations.resources import advisory_slot

    with advisory_slot(406021, wait=False), TemporaryDirectory(prefix="wiki-ego-") as temp:
        marker = Path(temp) / "space"
        name = "everything 读取 " + uuid4().hex[:12]
        entry = Path(__file__).with_name("ego_capture.mjs").absolute().as_uri()
        data = {"url": url, "marker": str(marker), "name": name, "python": sys.executable,
                "modulePath": str(Path(__file__).resolve().parents[2]),
                "configPath": os.environ.get("WIKI_CONFIG_FILE"),
                "timeout": int(options.ego_timeout_seconds * 1000),
                "readyTimeout": int(options.ego_ready_timeout_seconds * 1000),
                "maxBytes": settings.web_max_bytes, "maxMedia": options.max_media,
                "maxRedirects": settings.web_redirect_attempts}
        source = f"const {{ capture }} = await import({json.dumps(entry)}); await capture({json.dumps(data)});"
        try:
            completed = run_cli(cli, source, options.ego_connect_timeout_seconds + options.ego_timeout_seconds + 3)
            if completed.returncode:
                raise AppError("Ego Lite 连接或读取失败，请确认应用已打开并完成首次设置。", "browser_unavailable")
            output = completed.stdout + b'\n' + completed.stderr
            line = next((line for line in reversed(output.splitlines()) if line.startswith(b"EVERYTHING_EGO ")), b"")
            if not line or len(line) > settings.web_max_bytes * 2:
                raise AppError("Ego Lite 未返回有效的读取结果。", "browser_failed")
            result = json.loads(line.removeprefix(b"EVERYTHING_EGO "))
            if result.get("error"):
                raise AppError(result["error"], result["code"])
            return result
        except subprocess.TimeoutExpired:
            close_space(cli, marker, name, options.ego_connect_timeout_seconds)
            raise AppError("Ego Lite 读取超时，请在浏览器检查登录状态后重试。", "browser_timeout") from None
        except (OSError, ValueError):
            raise AppError("无法读取 Ego Lite 的连接结果。", "browser_failed") from None
        finally:
            time.sleep(options.ego_interval_seconds)


def transport():
    """Ego 子进程通过管道调用；每个资源和重定向仍使用 Python 固定公网 IP。"""
    from wiki_app.integrations import web
    from wiki_app.integrations.content_discovery import discover_html
    from wiki_app.modules.library.service import normalize_url

    settings = get_settings()
    transfer_left = settings.preview.browser_max_transfer_bytes
    lock = Lock()

    def fetch(value):
        nonlocal transfer_left
        method = value["method"]
        payload = value.get("body", "").encode("utf-8") or None
        with lock:
            limit = min(transfer_left, settings.web_max_bytes)
        if limit < 1:
            raise AppError("页面超过浏览器传输上限。", "too_large")
        data, _, status, headers, _ = web.fetch_response(value["url"], limit,
            method=method, body=payload, headers=value.get("headers", {}), follow_redirects=False)
        with lock:
            if len(data) > transfer_left:
                raise AppError("页面超过浏览器传输上限。", "too_large")
            transfer_left -= len(data)
        response_headers = []
        for name, entry in headers.items():
            if name.lower() in ("connection", "content-length", "transfer-encoding"):
                continue
            for line in entry.splitlines() if name.lower() == "set-cookie" else (entry,):
                response_headers.append({"name": name, "value": line})
        return {"status": status, "headers": response_headers,
                "body": base64.b64encode(data).decode("ascii")}

    def dispatch(value):
        try:
            if value.get("action") == "parse":
                html = value["html"]
                if len(html.encode("utf-8")) > settings.web_max_bytes:
                    raise AppError("页面超过读取大小上限。", "too_large")
                result = discover_html(html, normalize_url(value["url"]), documents=value["documents"])
            else:
                result = fetch(value)
        except AppError as exc:
            result = {"error": exc.message, "code": exc.code}
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError):
            result = {"error": "网页连接失败。", "code": "fetch_failed"}
        line = json.dumps({"id": value["id"], "value": result}, ensure_ascii=True)
        with lock:
            print(line, flush=True)

    # CDP 可能并行请求脚本和接口；保留有界并发，避免阻塞后续的重定向。
    with ThreadPoolExecutor(max_workers=6) as pool:
        pending = []
        for line in sys.stdin.buffer:
            if len(line) > settings.web_max_bytes * 6:
                break
            try:
                value = json.loads(line)
            except ValueError:
                break
            pending = [job for job in pending if not job.done()]
            if len(pending) >= 12:
                pending.pop(0).result()
            pending.append(pool.submit(dispatch, value))


if __name__ == "__main__":
    transport()
