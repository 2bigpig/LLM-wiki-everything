"""公网网页读取：每次重定向校验地址，并固定连接到已校验的 IP，防止 DNS 重绑定。"""

import http.client
import ipaddress
import json
import socket
import ssl
from urllib.parse import quote, urljoin, urlsplit

import trafilatura

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.modules.library.service import normalize_url


def public_address(host: str, port: int) -> str:
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(item[4][0] for item in addresses))
        if any(ipaddress.ip_address(ip) in ipaddress.ip_network("198.18.0.0/15")
               for ip in ips if ":" not in ip):
            raise AppError(f"域名 {host} 被解析为代理 Fake-IP，请在本机 DNS／代理规则中排除此域名后重试。", "fake_ip")
        if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
            raise AppError("出于本地数据保护，网页读取仅支持公网地址。", "unsafe_url")
        return ips[0]
    except socket.gaierror as exc:
        raise AppError("无法解析网页地址，请检查链接或稍后重试。", "fetch_failed") from exc


def fetch_response(url, max_bytes=None, *, method="GET", headers=None, body=None, follow_redirects=True, timeout=None, headers_for_url=None):
    """普通抓取与分享页共享固定公网IP传输，不隐式使用系统代理。"""
    current = normalize_url(url)
    settings = get_settings()
    max_bytes = settings.web_max_bytes if max_bytes is None else max_bytes
    timeout = settings.web_timeout_seconds if timeout is None else min(timeout, settings.web_timeout_seconds)
    if method not in ("GET", "HEAD", "POST") or body and len(body) > max_bytes:
        raise AppError("网页请求超出允许范围。", "unsupported_request")
    initial_host = urlsplit(current).netloc
    for _ in range(settings.web_redirect_attempts):
        parts = urlsplit(current)
        port = parts.port or (443 if parts.scheme == "https" else 80)
        ip = public_address(parts.hostname, port)
        sock = socket.create_connection((ip, port), timeout=timeout)
        connection = http.client.HTTPConnection(parts.hostname, port, timeout=timeout)
        try:
            if parts.scheme == "https":
                sock = ssl.create_default_context().wrap_socket(
                    sock, server_hostname=parts.hostname
                )
            connection.sock = sock
            path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            connection.request(
                method,
                path + ("?" + parts.query if parts.query else ""),
                body=body,
                headers={**{k: v for k, v in (headers or {}).items()
                            if k.lower() not in ("host", "connection", "content-length", "accept-encoding")
                            and (parts.netloc == initial_host or k.lower() not in ("authorization", "cookie"))},
                         **(headers_for_url(current) if headers_for_url else {}),
                         "Accept-Encoding": "identity"},
            )
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                target = normalize_url(urljoin(current, response.getheader("Location", "")))
                target_parts = urlsplit(target)
                public_address(target_parts.hostname, target_parts.port or (443 if target_parts.scheme == "https" else 80))
                if follow_redirects:
                    current = target
                    if response.status == 303 or response.status in (301, 302) and method == "POST":
                        method, body = "GET", None
                    continue
            data = response.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise AppError("网页超过读取大小上限，请补充需要整理的正文。", "too_large")
            returned_headers = dict(response.headers.items())
            cookies = response.headers.get_all("Set-Cookie", [])
            if cookies:
                returned_headers["Set-Cookie"] = "\n".join(cookies)
            return data, current, response.status, returned_headers, response.headers.get_content_charset() or "utf-8"
        finally:
            connection.close()
            sock.close()
    raise AppError("网页重定向次数过多，请直接提交最终链接。", "fetch_failed")


def fetch_bytes(url: str, max_bytes: int | None = None, accepted=("text/html", "application/xhtml+xml"), *, headers_for_url=None):
    """保持原网页和封面调用签名，类型检查与字节上限均在服务端执行。"""
    data, final_url, status, headers, encoding = fetch_response(url, max_bytes, headers={
        "User-Agent": "Mozilla/5.0 (compatible; EverythingPreview/1.0)", "Accept": ",".join(accepted)},
        headers_for_url=headers_for_url)
    if status != 200:
        raise AppError(f"网页返回 HTTP {status}，可补充原文或上传文件。", "fetch_failed")
    content_type = next((v for k, v in headers.items() if k.lower() == "content-type"), "").split(";", 1)[0].strip().lower()
    if not any(content_type.startswith(t) if t.endswith("/") else content_type == t for t in accepted):
        raise AppError("此链接未返回支持的内容类型，请上传支持的原始文件。", "unsupported_content")
    return data, final_url, encoding


def fetch_html(url: str, max_bytes: int | None = None) -> tuple[str, str]:
    body, final_url, encoding = fetch_bytes(url, max_bytes)
    try:
        return body.decode(encoding, errors="replace"), final_url
    except LookupError:
        return body.decode("utf-8", errors="replace"), final_url


def read_webpage(url: str) -> dict:
    try:
        html, final_url = fetch_html(url)
        extracted = trafilatura.extract(
            html,
            output_format="json",
            with_metadata=True,
            include_tables=True,
            include_comments=False,
            favor_precision=True,
        )
        data = json.loads(extracted) if extracted else {}
        if len(data.get("text", "").strip()) < get_settings().web_min_text_chars and get_settings().browser_enabled:
            html = browser_html(final_url)
            extracted = trafilatura.extract(
                html,
                output_format="json",
                with_metadata=True,
                include_tables=True,
                include_comments=False,
                favor_precision=True,
            )
            data = json.loads(extracted) if extracted else {}
        if len(data.get("text", "").strip()) < get_settings().web_min_text_chars:
            raise AppError(
                "网页未取得足够正文，可能需要登录或动态渲染；请补充正文或本地素材。", "partial_read"
            )
        return {
            "text": data["text"],
            "title": data.get("title") or "",
            "url": final_url,
            "coverage": "已提取可读正文；未读取评论、外链、内嵌音视频或图像含义。",
        }
    except AppError:
        raise
    except (OSError, http.client.HTTPException) as exc:
        raise AppError("网页读取失败，请检查网络、重试或补充原文。", "fetch_failed") from exc


def browser_html(url: str) -> str:
    """浏览器回退只允许访问固定公网 IP 的原始站点，阻止跨站和内网子请求。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        from wiki_app.errors import ConfigurationRequired

        raise ConfigurationRequired(
            "动态网页读取未安装 Playwright，请在本地安装 backend[browser] 扩展和 Chromium。"
        ) from exc
    parts = urlsplit(url)
    address = public_address(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    target = f"[{address}]" if ":" in address else address
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True,
                args=[
                    f"--host-resolver-rules=MAP {parts.hostname} {target}, MAP * ~NOTFOUND",
                    "--disable-quic",
                ],
            )
            try:
                context = browser.new_context(service_workers="block", accept_downloads=False)

                def guard(route):
                    parsed = urlsplit(route.request.url)
                    if (
                        parsed.scheme in ("http", "https")
                        and parsed.hostname == parts.hostname
                        and parsed.port in (None, 80, 443)
                    ):
                        route.continue_()
                    else:
                        route.abort()

                context.route("**/*", guard)
                context.route_web_socket("**/*", lambda websocket: websocket.close())
                page = context.new_page()
                page.goto(url, wait_until="networkidle", timeout=get_settings().browser_timeout_seconds * 1000)
                content = page.content()
                if len(content.encode()) > get_settings().web_max_bytes:
                    raise AppError("渲染后的页面超过大小上限，请补充正文。", "too_large")
                return content
            finally:
                browser.close()
    except AppError:
        raise
    except Exception as exc:
        raise AppError(
            "动态页面读取失败或跨站资源被限制，请补充正文或本地素材。", "partial_read"
        ) from exc
