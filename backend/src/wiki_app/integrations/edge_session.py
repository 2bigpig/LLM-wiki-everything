"""授权连接现有Edge；子进程仅断开CDP，不关闭用户浏览器。"""

import json
import os
import subprocess
import sys
import time
from http.cookiejar import Cookie, CookieJar, DefaultCookiePolicy
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request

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


def connection_state():
    """被动状态检查不唤醒浏览器、不触发授权对话框。"""
    enabled = get_settings().discovery.edge_enabled
    available = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/User Data/DevToolsActivePort"
    return {"status": "awaiting_authorization" if enabled and available.is_file() else "disconnected",
            "enabled": enabled, "message": "在现有 Edge 打开 edge://inspect/#remote-debugging，允许此浏览器实例的远程调试，然后点击检查连接。"}


def call_edge(url=None):
    """硬超时只终止本次连接助手，不能把日常Edge加入任务进程树。"""
    if not get_settings().discovery.edge_enabled:
        raise AppError("已关闭登录态读取，请在公共配置启用 Edge 连接。", "browser_unavailable")
    if os.name == "nt" and connection_state()["status"] == "disconnected":
        raise AppError("Edge 尚未开启本机连接，请按设置页说明手动允许远程调试。", "browser_authorization_required")
    from wiki_app.integrations.resources import advisory_slot

    with advisory_slot(406021, wait=False):
        try:
            completed = subprocess.run([sys.executable, "-X", "utf8", "-m", __name__],
                input=json.dumps({"url": url}).encode(), capture_output=True,
                timeout=get_settings().discovery.edge_timeout_seconds + get_settings().discovery.edge_connect_timeout_seconds + 3,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0, check=False)
            if completed.returncode or len(completed.stdout) > get_settings().web_max_bytes * 2:
                raise AppError("Edge 读取未完成，请检查授权后重试。", "browser_failed")
            result = json.loads(completed.stdout.splitlines()[-1])
            if result.get("error"):
                raise AppError(result["error"], result["code"])
            return result
        except subprocess.TimeoutExpired as exc:
            # 助手被硬超时终止时，只关闭它预先报告的标签ID，绝不关闭整个浏览器。
            try:
                first = json.loads((exc.stdout or b"").splitlines()[0])
                target = first.get("owned_target")
                if target:
                    subprocess.run([sys.executable, "-X", "utf8", "-m", __name__],
                        input=json.dumps({"close_target": target}).encode(), capture_output=True,
                        timeout=get_settings().discovery.edge_connect_timeout_seconds + 2, check=False,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            except (ValueError, IndexError, subprocess.TimeoutExpired):
                pass
            raise AppError("Edge 连接或读取超时，请确认浏览器授权后重试。", "browser_timeout") from None
        finally:
            if url:
                time.sleep(get_settings().discovery.edge_interval_seconds)


def inspect_page(url, *, report_target=False, close_target=None):
    """仅创建并关闭任务自己的标签；凭据仅通过内存传给当前下载任务。"""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    from wiki_app.integrations.content_discovery import discover_html
    from wiki_app.integrations.web import public_address
    from wiki_app.modules.capture.rules import link_identity
    from wiki_app.modules.library.service import normalize_url

    settings = get_settings()
    page = None
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.connect_over_cdp("msedge",
                timeout=settings.discovery.edge_connect_timeout_seconds * 1000)
        except Exception:
            raise AppError("尚未获得 Edge 本机连接授权，请在设置页检查连接并确认浏览器提示。", "browser_authorization_required") from None
        if close_target:
            session = browser.new_browser_cdp_session()
            session.send("Target.closeTarget", {"targetId": close_target})
            return {"status": "disconnected"}
        if not url:
            return {"status": "connected", "enabled": True, "message": "已连接现有 Edge，复用当前登录状态。"}
        try:
            url = normalize_url(url)
            parts = urlsplit(url)
            public_address(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
            context = browser.contexts[0]
            page = context.new_page()
            deadline = time.monotonic() + settings.discovery.edge_timeout_seconds
            # 仅限制本任务的标签，不让平台自动播放或触发文件下载。
            page.add_init_script("HTMLMediaElement.prototype.play = function() { this.muted = true; return Promise.resolve(); };")
            page.on("download", lambda download: download.cancel())
            if report_target:
                target_session = context.new_cdp_session(page)
                target = target_session.send("Target.getTargetInfo")["targetInfo"]["targetId"]
                target_session.detach()
                print(json.dumps({"owned_target": target}), flush=True)
            page.set_default_timeout(settings.discovery.edge_timeout_seconds * 1000)

            checked_hosts, blocked_requests, documents = {}, [], []
            identity, _ = link_identity(url)
            video_id = identity.removeprefix("douyin:") if identity.startswith("douyin:") else None

            def capture_response(response):
                """只读当前视频的详情响应，不收集评论、账号信息或其他标签请求。"""
                nonlocal video_id

                target = urlsplit(response.url)
                if target.path != "/aweme/v1/web/aweme/detail/" or response.status != 200:
                    return
                if target.hostname not in ("www.douyin.com", "www.iesdouyin.com"):
                    return
                if not video_id:
                    try:
                        resolved, _ = link_identity(page.url)
                    except AppError:
                        return  # 短链接尚未提交导航，不凭响应中的ID猜测当前视频。
                    if resolved.startswith("douyin:"):
                        video_id = resolved.removeprefix("douyin:")
                if not video_id:
                    return
                if parse_qs(target.query).get("aweme_id", [None])[0] != video_id:
                    return
                try:
                    body = response.body()
                    if len(body) > settings.web_max_bytes:
                        return
                    data = json.loads(body)
                    detail = data.get("aweme_detail") if isinstance(data, dict) else None
                    if isinstance(detail, dict) and str(detail.get("aweme_id")) == video_id:
                        # 仅保留主内容与公开元数据，不把整个接口响应带出浏览器助手。
                        documents[:] = [{k: detail[k] for k in ("aweme_id", "desc", "video", "images", "create_time") if k in detail}
                            | {"author": {"nickname": (detail.get("author") or {}).get("nickname", "")}}]
                except (ValueError, PlaywrightError):
                    pass

            def guard(route):
                # 只约束本任务标签，不改用户全局代理、路由或其他标签。
                try:
                    target = urlsplit(normalize_url(route.request.url))
                    key = target.hostname, target.port or (443 if target.scheme == "https" else 80)
                    # 页面可请求同域数百个资源，任务内复用DNS判断；后台下载仍逐连接校验并固定IP。
                    if key not in checked_hosts:
                        try:
                            public_address(*key)
                            checked_hosts[key] = None
                        except AppError as exc:
                            checked_hosts[key] = exc
                    if checked_hosts[key]:
                        raise checked_hosts[key]
                    if route.request.method not in ("GET", "HEAD", "POST"):
                        route.abort()
                    else:
                        route.continue_()
                except AppError as exc:
                    blocked_requests.append(exc)
                    route.abort()

            page.route("**/*", guard)
            page.on("response", capture_response)
            page.route_web_socket("**/*", lambda socket: socket.close())
            page.goto(url, wait_until="domcontentloaded")
            resolved, _ = link_identity(page.url)
            if resolved.startswith("douyin:"):
                video_id = resolved.removeprefix("douyin:")
            # 抖音的主内容来自异步响应，不能只等待1.5秒就误报没有音轨。
            if video_id:
                try:
                    page.wait_for_function("""() => [...document.querySelectorAll('video')].some(
                        e => (e.currentSrc || e.src || [...e.querySelectorAll('source')].map(s => s.src).join('')).startsWith('http'))""",
                        timeout=max(1, min(settings.discovery.edge_ready_timeout_seconds, deadline - time.monotonic()) * 1000))
                except PlaywrightTimeout:
                    pass
            else:
                page.wait_for_timeout(max(0, min(1.5, deadline - time.monotonic()) * 1000))
            content = page.content()
            if len(content.encode()) > settings.web_max_bytes:
                raise AppError("页面超过读取大小上限。", "too_large")
            discovered = discover_html(content, normalize_url(page.url), documents=documents)
            if discovered["blocked"]:
                raise AppError("页面需要登录、验证码或账号确认，请在 Edge 手动处理后重试。", "browser_action_required")
            if not discovered["media"] and not discovered["text"] and blocked_requests:
                raise blocked_requests[0]
            if not discovered["media"]:
                media = page.locator("main video, article video, main audio, article audio, video").evaluate_all(
                    "elements => elements.slice(0, 10).map(e => e.currentSrc || e.src).filter(Boolean)")
                discovered["media"] = [v for v in media if urlsplit(v).scheme in ("http", "https")][:settings.discovery.max_media]
            # 按目标URL作用域读取，不调用无参数cookies()或导出整个浏览器资料。
            targets = [discovered["url"], *discovered["media"], *discovered["images"]]
            discovered["_cookies"] = context.cookies(targets)
            discovered["_user_agent"] = page.evaluate("navigator.userAgent")
            return discovered
        except AppError:
            raise
        except Exception:
            raise AppError("已登录页面读取失败，请在 Edge 查看页面状态后重试。", "browser_failed") from None
        finally:
            if page:
                page.close()
            # 不调用browser.close/context.close；退出Playwright仅断开连接。


if __name__ == "__main__":
    try:
        request = json.loads(sys.stdin.buffer.read())
        response = inspect_page(request.get("url"), report_target=bool(request.get("url")), close_target=request.get("close_target"))
    except AppError as exc:
        response = {"error": exc.message, "code": exc.code}
    except Exception:
        response = {"error": "Edge 读取组件不可用，请运行本地准备脚本。", "code": "browser_unavailable"}
    sys.stdout.write(json.dumps(response, ensure_ascii=True))
