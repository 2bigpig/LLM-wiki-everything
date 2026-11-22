"""一次性浏览器入口：所有HTTP资源通过固定公网IP传输，stdout只输出JSON。"""

import asyncio
import base64
import json
import re
import sys
import time
from urllib.parse import urlsplit

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations import web
from wiki_app.integrations.browser_network import public_browser_network
from wiki_app.integrations.link_preview import PageMetadata, browser_executable, is_douyin


async def render(url):
    from playwright.async_api import async_playwright

    settings = get_settings()
    deadline = time.monotonic() + settings.preview.browser_timeout_seconds
    network_errors = []
    network_covers = []
    navigation_error = None
    with public_browser_network(deadline) as (egress, connection_errors):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True, executable_path=browser_executable(),
                proxy={"server": egress, "bypass": "<-loopback>"},
                args=["--disable-quic", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
            try:
                context = await browser.new_context(viewport={"width": 1280, "height": 720},
                    service_workers="block", accept_downloads=False)
                page = await context.new_page()
                page.set_default_timeout(1000)

                async def inspect_json(response):
                    """播放器有时在媒体加载后才放置poster；直接读取对应视频ID的公开JSON。"""
                    if response.request.resource_type not in ("xhr", "fetch") or "json" not in response.headers.get("content-type", "").lower():
                        return
                    try:
                        data = await response.body()
                        if len(data) <= settings.web_max_bytes:
                            parsed = PageMetadata("", url)
                            parsed.documents = [json.loads(data)]
                            network_covers.extend(parsed.candidates())
                    except Exception:
                        pass

                page.on("response", inspect_json)

                async def guard(route):
                    request = route.request
                    if urlsplit(request.url).scheme not in ("http", "https") or request.resource_type in ("media", "websocket", "eventsource") or time.monotonic() >= deadline:
                        await route.abort()
                        return
                    try:
                        # 每次跳转/子请求先检查；真正连接还会再次校验并固定IP，阻断DNS重绑定。
                        parts = urlsplit(web.normalize_url(request.url))
                        await asyncio.to_thread(web.public_address, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
                        if request.method not in ("GET", "HEAD", "POST") or len(request.post_data_buffer or b"") > settings.web_max_bytes:
                            raise AppError("网页请求超出允许范围。", "unsupported_request")
                        await route.continue_()
                    except Exception as exc:
                        if isinstance(exc, AppError) and (exc.code in ("fake_ip", "unsafe_url") or request.is_navigation_request()):
                            network_errors.append(exc)
                        try:
                            await route.abort()
                        except Exception:
                            pass

                await context.route("**/*", guard)
                await context.route_web_socket("**/*", lambda connection: connection.close())
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=settings.preview.browser_timeout_seconds * 1000)
                except Exception as exc:
                    match = re.search(r"net::[A-Z_]+", str(exc))
                    navigation_error = match.group(0) if match else type(exc).__name__
                    pass  # 部分慢资源失败后仍核对已取得的真实内容，不能直接保存错误页。
                while time.monotonic() < deadline:
                    if network_covers:
                        return {"html": await page.content(), "url": page.url, "candidates": list(dict.fromkeys(network_covers))[:8]}
                    try:
                        if urlsplit(page.url).scheme not in ("http", "https"):
                            await asyncio.sleep(0.2)
                            continue
                        html = await page.content()
                        visible = (await page.locator("body").inner_text(timeout=500)).strip()
                    except Exception:
                        await asyncio.sleep(0.2)
                        continue  # 安全跳转或页面重载期间暂时没有body，继续等待预算内结果。
                    if len(html.encode()) > settings.web_max_bytes:
                        raise AppError("页面超过预览大小上限。", "too_large")
                    metadata = PageMetadata(html, page.url)
                    if metadata.blocked:
                        raise AppError("页面要求登录或安全验证，未将验证页面用作封面。", "page_blocked")
                    if metadata.candidates():
                        result = {"html": html, "url": page.url}
                        # 正常文章同时保留快照候选，外部图片失效时仍能回退；视频页不能用骨架屏。
                        if not is_douyin(page.url) and len(visible) >= 80:
                            result["screenshot"] = base64.b64encode(await page.screenshot(type="jpeg",
                                quality=settings.preview.jpeg_quality, timeout=max(100, (deadline - time.monotonic()) * 1000))).decode()
                        return result
                    # 站点导航/骨架屏不能冒充视频画面；抖音截图必须确实已有可见视频帧。
                    loading = "视频数据加载中" in visible or is_douyin(page.url) and not await page.evaluate(
                        "Array.from(document.querySelectorAll('video')).some(v => v.readyState >= 2)")
                    if not loading and len(visible) >= 80 and time.monotonic() > deadline - settings.preview.browser_timeout_seconds + 5:
                        status = await page.evaluate("performance.getEntriesByType('navigation')[0]?.responseStatus || 200")
                        if status >= 400:
                            raise AppError("原网页返回错误状态，未生成网页快照。", "page_blocked")
                        screenshot = await page.screenshot(type="jpeg", quality=settings.preview.jpeg_quality, timeout=max(100, (deadline - time.monotonic()) * 1000))
                        return {"html": html, "url": page.url, "screenshot": base64.b64encode(screenshot).decode()}
                    await page.wait_for_timeout(300)
                if network_errors or connection_errors:
                    raise (network_errors or connection_errors)[0]
                if navigation_error:
                    raise AppError(f"浏览器导航未完成（{navigation_error}），请检查网络或稍后重试。", "browser_navigation_failed")
                raise AppError("未取得可确认的内容画面，请补充截图或稍后重试。", "preview_unavailable")
            finally:
                await browser.close()

if __name__ == "__main__":
    try:
        result = asyncio.run(render(json.loads(sys.stdin.read())["url"]))
    except AppError as exc:
        result = {"error": str(exc), "code": exc.code}
    except Exception:
        result = {"error": "预览浏览器不可用，请运行 scripts/setup-local.ps1 检查环境。", "code": "browser_failed"}
    print(json.dumps(result, ensure_ascii=False))
