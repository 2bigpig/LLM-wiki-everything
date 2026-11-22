"""网页展示元数据独立于正文和模型；不把头像、登录页或验证码当作视频画面。"""

import base64
import json
import os
import re
import signal
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations import web
from wiki_app.modules.capture.rules import link_identity


def is_douyin(url):
    host = (urlsplit(url).hostname or "").lower()
    return any(host == domain or host.endswith("." + domain) for domain in ("douyin.com", "iesdouyin.com"))


class PageMetadata(HTMLParser):
    """仅解析标准元数据和可解码JSON，绝不在后端执行网页内的JavaScript。"""

    def __init__(self, html, url):
        super().__init__(convert_charrefs=True)
        self.url, self.images, self.posters, self.documents = url, [], [], []
        self.title, self.text, self.tag, self.script = [], [], "", []
        self.meta = {}
        self.elements = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        self.tag = tag
        scoped = bool(self.elements and self.elements[-1][1]) or "xg-video-container" in values.get("class", "").split() or tag in ("xg-poster", "video-poster")
        if scoped:
            if tag == "img" and values.get("src"):
                self.posters.append(values["src"])
            self.posters.extend(re.findall(r"background-image\s*:\s*url\(['\"]?([^)'\"]+)", values.get("style", "")))
        if tag not in ("meta", "img", "input", "link", "br", "hr", "source", "wbr", "area", "base", "embed", "param", "track"):
            self.elements.append((tag, scoped))
        if tag == "meta":
            self.meta[(values.get("property") or values.get("name") or "").lower()] = values.get("content", "")
        elif tag == "video" and values.get("poster"):
            self.posters.append(values["poster"])
        elif tag == "script":
            self.script = []

    def handle_endtag(self, tag):
        if tag == "script":
            value = unquote("".join(self.script)).strip()
            for prefix in ("window._ROUTER_DATA =", "window._ROUTER_DATA=", "window.__INITIAL_STATE__ ="):
                if value.startswith(prefix):
                    value = value[len(prefix):].strip()
            try:
                self.documents.append(json.JSONDecoder().raw_decode(value)[0])
            except (ValueError, RecursionError):
                pass
        for index in range(len(self.elements) - 1, -1, -1):
            if self.elements[index][0] == tag:
                del self.elements[index:]
                break
        self.tag = self.elements[-1][0] if self.elements else ""

    def handle_data(self, data):
        if self.tag == "script":
            self.script.append(data)
        elif self.tag == "title":
            self.title.append(data)
        elif self.tag != "style":
            self.text.append(data)

    @property
    def blocked(self):
        title = "".join(self.title).strip().lower()
        text = " ".join(self.text).strip().lower()
        patterns = r"验证码|安全验证|访问异常|访问受限|页面不存在|视频已删除|作品已删除|视频不存在|access denied|verify you are human|just a moment|robot check|captcha|请完成验证|^404\b|^500\b|^(?:用户)?登录\s*(?:$|[|—·-])|^(?:sign in|log in|login)\s*(?:$|[|—·-])"
        return bool(re.search(patterns, title) or len(text) < 300 and re.search(patterns, text)
                    or len(text) < 150 and re.search(r"登录后.{0,8}(查看|观看)|sign in to continue", text))

    def candidates(self):
        """抖音结构化数据必须匹配本视频ID，不能递归捡取任意url_list。"""
        result = []
        identity, _ = link_identity(self.url)
        video_id = identity.removeprefix("douyin:") if identity.startswith("douyin:") else None

        def walk(value, depth=0):
            if depth > 30:
                return
            if isinstance(value, dict):
                if video_id and str(value.get("aweme_id", value.get("awemeId", ""))) == video_id:
                    video = value.get("video") or {}
                    # 平台展示cover可能是作者选定封面；origin_cover常是黑色首帧，应后选。
                    for key in ("cover", "origin_cover", "originCover", "dynamic_cover"):
                        cover = video.get(key) or {}
                        if isinstance(cover, dict):
                            result.extend(cover.get("url_list") or cover.get("urlList") or [])
                if value.get("@type") in ("VideoObject", "Article", "NewsArticle", "WebPage"):
                    image = value.get("thumbnailUrl") or value.get("image")
                    if isinstance(image, dict):
                        image = image.get("url")
                    result.extend(image if isinstance(image, list) else [image] if isinstance(image, str) else [])
                for child in value.values():
                    walk(child, depth + 1)
            elif isinstance(value, list):
                for child in value:
                    walk(child, depth + 1)

        for document in self.documents:
            walk(document)
        for key in ("og:image:secure_url", "og:image:url", "og:image", "twitter:image:src", "twitter:image"):
            if self.meta.get(key):
                result.append(self.meta[key])
        result.extend(self.posters)
        return list(dict.fromkeys(urljoin(self.url, item) for item in result
            if isinstance(item, str) and item.strip() and urlsplit(urljoin(self.url, item)).scheme in ("http", "https")))[:8]


def browser_executable():
    """显式路径优先，然后复用本机Chrome/Edge；最后使用Playwright自带Chromium。"""
    explicit = get_settings().preview.browser_executable_path
    if explicit:
        path = Path(explicit)
        if not path.is_absolute():
            path = get_settings().config_file.parent / path
        if not path.is_file():
            raise AppError("配置的预览浏览器不存在，请检查 browser_executable_path。", "browser_unavailable")
        return str(path)
    if os.name == "nt":
        for base in (os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", ""), os.environ.get("LOCALAPPDATA", "")):
            for relative in ("Google/Chrome/Application/chrome.exe", "Microsoft/Edge/Application/msedge.exe"):
                path = Path(base) / relative
                if base and path.is_file():
                    return str(path)
    return None


def render_page(url):
    """浏览器进程树有硬超时；复用Windows Job，独立调试退出也不残留Chrome。"""
    import importlib.util

    if not importlib.util.find_spec("playwright"):
        raise AppError("缺少预览浏览器依赖，请重新运行 scripts/setup-local.ps1。", "browser_unavailable")
    job = None
    options = {"start_new_session": True} if os.name != "nt" else {"creationflags": 0x4 | subprocess.CREATE_NO_WINDOW}
    if os.name == "nt":
        from wiki_app.windows_job import WindowsJob

        job = WindowsJob()
    process = None
    try:
        process = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "wiki_app.integrations.preview_browser"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options)
        if job:
            try:
                job.attach_and_resume(process)
            except Exception:
                process.kill()
                raise AppError("无法建立预览浏览器进程隔离，请检查本机运行环境。", "browser_failed") from None
        output, _ = process.communicate(json.dumps({"url": url}).encode(), timeout=get_settings().preview.browser_timeout_seconds + 5)
        if process.returncode or len(output) > get_settings().web_max_bytes * 3:
            raise AppError("动态预览未能完成，请检查浏览器环境或稍后重试。", "browser_failed")
        result = json.loads(output)
        if result.get("error"):
            raise AppError(result["error"], result["code"])
        if result.get("screenshot"):
            result["screenshot"] = base64.b64decode(result["screenshot"], validate=True)
        return result
    except subprocess.TimeoutExpired:
        raise AppError("动态预览超时，可稍后重试或补充截图。", "preview_timeout") from None
    finally:
        if job:
            job.close()
        elif process:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if process:
            process.communicate()


def static_page(url):
    """正文不足不阻止封面提取；元数据请求自身不创建知识证据。"""
    html, final_url = web.fetch_html(url)
    page = PageMetadata(html, final_url)
    # 移动分享页有时提供桌面页缺失的视频JSON；仅读取页面，绝不下载完整视频。
    identity, _ = link_identity(final_url)
    if identity.startswith("douyin:") and not page.candidates():
        data, mobile_url, status, _, encoding = web.fetch_response(
            "https://www.iesdouyin.com/share/video/" + identity.removeprefix("douyin:") + "/",
            headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1"})
        if status == 200:
            mobile = PageMetadata(data.decode(encoding, errors="replace"), mobile_url)
            if mobile.candidates() and not mobile.blocked:
                return mobile, mobile_url
    if page.blocked:
        raise AppError("页面要求登录或安全验证，未将验证页面用作封面。", "page_blocked")
    return page, final_url
