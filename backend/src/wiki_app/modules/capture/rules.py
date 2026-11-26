"""确定性识别只解析输入，不联网、不调用模型，也不执行用户文本中的指令。"""

import hashlib
import re
from html import unescape
from urllib.parse import parse_qs, urlsplit

from wiki_app.modules.library.service import normalize_url

URL_PATTERN = re.compile(r"(?:https?://|www\.)[^\s<>\"\u3000]+", re.IGNORECASE)

DOUYIN_FOOTER = re.compile(
    r"复制(?:此|这条|该)?链接[，,、\s]*(?:请)?打开\s*(?:抖音|dou音|douyin)"
    r"(?:\s*app)?(?:\s*搜索)?(?:[，,\s]*(?:直接)?(?:观看|查看|打开))?[。.!！]?\s*$",
    re.I,
)
DOUYIN_PREFIX = re.compile(
    r"^\s*\d{1,2}[.:：]\d{2}\s+(?:[a-z]+:/|:\d{1,2}(?:am|pm)|\d{1,2}/\d{1,2}|[a-z0-9]+@[a-z.]+)"
    r"(?:\s+(?:[a-z]+:/|:\d{1,2}(?:am|pm)|\d{1,2}/\d{1,2}|[a-z0-9]+@[a-z.]+))*\s+",
    re.I,
)


def strip_douyin_share(text: str, has_douyin_link: bool = False) -> tuple[str, str]:
    """仅处理可辨认的分享包装；提取标题作为元数据，保留另写的正文。"""
    body, title = [], ""
    for original in text.splitlines(keepends=True):
        line = unescape(original).strip()
        if not line and original.strip():
            continue  # 分享文本有时带 HTML 编码的空格。
        footer = DOUYIN_FOOTER.search(line)
        prefix = DOUYIN_PREFIX.match(line)
        if not (footer or has_douyin_link and prefix):
            body.append(original)
            continue
        caption = line[prefix.end() if prefix else 0:footer.start() if footer else len(line)]
        caption = re.split(r"\s+#[ \t]*", caption.strip(), maxsplit=1)[0].strip(" \t，,。")
        if not title and re.search(r"\w", caption):
            title = caption
    return "".join(body).strip(), title


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def link_identity(value: str) -> tuple[str, str]:
    """平台内容 ID 不含分享跟踪参数；Bilibili 分集保留，避免错误合并。"""
    url = normalize_url(value)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    query = parse_qs(parts.query)
    segments = parts.path.strip("/").split("/")
    if host in ("douyin.com", "iesdouyin.com"):
        video = query.get("modal_id", [""])[0]
        if len(segments) > 1 and segments[-2] == "video":
            video = segments[-1]
        if video.isdigit():
            return "douyin:" + video, "https://www.douyin.com/video/" + video
    if host == "youtu.be" and segments[0]:
        return "youtube:" + segments[0], url
    if host == "youtube.com":
        video = query.get("v", [""])[0] if parts.path == "/watch" else ""
        if len(segments) > 1 and segments[0] in ("shorts", "embed"):
            video = segments[1]
        if video:
            return "youtube:" + video, url
    if host == "bilibili.com" and len(segments) > 1 and segments[0] == "video":
        return "bilibili:" + segments[1] + ":p=" + query.get("p", ["1"])[0], url
    return "url:" + url, url


def recognize(text: str) -> dict:
    """保留完整原文，由位置剔除链接得到可分析文字；无效链接仅提示、不访问。"""
    from wiki_app.errors import AppError

    links, warnings, seen = [], [], set()
    body = []
    end = 0
    for match in URL_PATTERN.finditer(text):
        body.append(text[end:match.start()])
        end = match.end()
        raw = match.group().rstrip("。，；！？、,;!?'”’】》")
        while raw.endswith(")") and raw.count(")") > raw.count("("):
            raw = raw[:-1]
        raw = raw.rstrip("）")
        value = "https://" + raw if raw.lower().startswith("www.") else raw
        try:
            if len(value) > 4096:
                raise AppError("链接过长。")
            identity, url = link_identity(value)
        except AppError:
            warnings.append("有链接格式无效或含凭证，未安排自动读取；原始输入仍会保留。")
            continue
        if identity in seen:
            continue
        seen.add(identity)
        host = urlsplit(url).hostname or ""
        kind = "video" if identity.startswith(("youtube:", "bilibili:", "douyin:")) or host in (
            "b23.tv", "youtu.be", "v.douyin.com") else "web"
        links.append({"url": url, "kind": kind, "identity": identity})
    body.append(text[end:])
    douyin = any(urlsplit(link["url"]).hostname in ("douyin.com", "www.douyin.com",
        "v.douyin.com", "m.douyin.com", "iesdouyin.com", "www.iesdouyin.com") for link in links)
    readable, share_title = strip_douyin_share("".join(body), douyin)
    if not re.search(r"\w", readable):
        readable = ""
    return {"links": links, "body": readable, "share_title": share_title, "warnings": list(dict.fromkeys(warnings))}
