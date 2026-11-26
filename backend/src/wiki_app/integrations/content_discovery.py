"""不使用LLM的主内容发现：同一页面可同时具有文字、媒体和图文图片。"""

import json
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import trafilatura
from lxml import html as lhtml

from wiki_app.config import get_settings
from wiki_app.integrations.link_preview import PageMetadata, is_douyin
from wiki_app.modules.capture.rules import link_identity, strip_douyin_share

SHARE_TEMPLATE = re.compile(r"(?:打开|复制|长按).{0,24}(?:抖音|小红书|快手|浏览器)|(?:抖音|小红书).{0,16}(?:观看|查看)|https?://", re.I)


def valid_text(text: str, *, title="", template=False) -> bool:
    """短句同样有效；只排除空白、不可读字符、标题复写和明确的分享模板。"""
    text = text.strip()
    if not text or text == title.strip() or template and SHARE_TEMPLATE.search(text):
        return False
    readable = sum(unicodedata.category(c)[0] in ("L", "N") for c in text)
    broken = sum(c == "\ufffd" or unicodedata.category(c) == "Cc" and not c.isspace() for c in text)
    return readable > 0 and broken <= max(1, len(text) // 20)


def user_body(text: str, has_links: bool) -> str:
    """剔除已知整行平台分享包装；原始输入仍由Record完整保存。"""
    if not has_links:
        return text
    text, _ = strip_douyin_share(text)
    return "\n".join(line for line in text.splitlines() if valid_text(line, template=True)
                     and not re.search(r"(?:复制此链接|打开APP|打开看看|分享给你|在抖音记录美好生活)|"
                                       r"^\s*\d{1,2}[.:：]\d{1,2}\s+.*(?:[:：]/|[A-Za-z]/|#)", line, re.I))


def discover_html(content: str, url: str, *, documents=()) -> dict:
    """只发现当前主内容，不递归抓链接，不从任意JSON节点捡推荐视频。"""
    page = PageMetadata(content, url)
    metadata = {"title": page.meta.get("og:title") or "".join(page.title).strip(),
                "author": page.meta.get("author", ""),
                "published_at": page.meta.get("article:published_time", "")}
    result = {"url": url, "metadata": metadata, "text": "", "media": [], "images": [], "subtitles": [], "blocked": page.blocked,
              "media_expected": False}
    if page.blocked:
        return result
    root = lhtml.fromstring(content or "<html></html>")
    for node in root.xpath('//script|//style|//nav|//footer|//aside|//form|//*[@role="navigation"]|'
                           '//*[@id="comments" or @id="recommendations" or @class="comments"]'):
        node.drop_tree()
    scopes = root.xpath('//article|//main|//*[@role="main"]')
    scope = max(scopes, key=lambda n: len(n.text_content())) if scopes else root
    extracted = trafilatura.extract(content, output_format="json", with_metadata=True,
        include_tables=True, include_comments=False, favor_precision=True)
    data = json.loads(extracted) if extracted else {}
    text = data.get("text", "")
    # 没有主内容容器的社媒壳页不能把全站导航当作作者配文。
    if scopes and not text:
        text = scope.text_content().strip()
    if valid_text(text, title=metadata["title"]) and not (is_douyin(url) and not scopes):
        result["text"] = text
    for node in scope.xpath('.//video|.//audio'):
        result["media_expected"] = True
        result["media"].extend([node.get("src")] if node.get("src") else [])
        result["media"].extend(node.xpath('./source/@src'))
        result["subtitles"].extend(node.xpath('./track[@kind="subtitles" or @kind="captions"]/@src'))
    if scopes:
        for node in scope.xpath('.//img[not(ancestor::video)]'):
            image = node.get("data-src") or node.get("src")
            if image and not re.search(r"avatar|logo|icon|emoji", image, re.I):
                result["images"].append(image)
    identity, _ = link_identity(url)
    video_id = identity.removeprefix("douyin:") if identity.startswith("douyin:") else None
    matched_media = []

    def walk(value, depth=0):
        if depth > 30:
            return
        if isinstance(value, dict):
            kind = value.get("@type")
            if kind == "ItemList":
                return  # 推荐列表不是当前内容，不能把其中媒体作为本次收藏的音轨。
            if kind in ("VideoObject", "AudioObject"):
                result["media_expected"] = True
                result["media"].append(value.get("contentUrl"))
            if kind in ("Article", "NewsArticle", "BlogPosting"):
                body = value.get("articleBody", "")
                if isinstance(body, str) and valid_text(body, title=metadata["title"]):
                    result["text"] = body
            if video_id and str(value.get("aweme_id", value.get("awemeId", ""))) == video_id:
                result["media_expected"] = True
                description = value.get("desc") or value.get("description") or ""
                if isinstance(description, str) and valid_text(description):
                    result["text"] = description
                author = value.get("author") or {}
                if isinstance(author, dict) and isinstance(author.get("nickname"), str):
                    metadata["author"] = author["nickname"]
                created = value.get("create_time")
                if isinstance(created, (int, float)) and 0 < created < 32503680000:
                    metadata["published_at"] = datetime.fromtimestamp(created, timezone.utc).isoformat()
                video = value.get("video") or {}
                for name in ("play_addr", "playAddr", "download_addr"):
                    address = video.get(name) or {}
                    if isinstance(address, dict):
                        addresses = address.get("url_list") or address.get("urlList") or []
                        matched_media.extend(addresses[:1])
                        if matched_media:
                            break  # 同一视频多个CDN地址仅作为一份音轨。
                for image in value.get("images") or []:
                    if isinstance(image, dict):
                        addresses = image.get("url_list") or image.get("urlList") or []
                        result["images"].extend(addresses[:1])
            for child in value.values():
                walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                walk(child, depth + 1)

    for document in (*page.documents, *documents):
        walk(document)
    if video_id and matched_media:
        # 主内容响应优先于DOM中可能预加载的相邻视频，不能抓错推荐内容。
        result["media"] = matched_media
    for key, limit in (("media", get_settings().discovery.max_media), ("images", get_settings().discovery.max_images),
                       ("subtitles", get_settings().discovery.max_media)):
        result[key] = list(dict.fromkeys(urljoin(url, v) for v in result[key] if isinstance(v, str)
            and urlsplit(urljoin(url, v)).scheme in ("http", "https")))[:limit]
    return result
