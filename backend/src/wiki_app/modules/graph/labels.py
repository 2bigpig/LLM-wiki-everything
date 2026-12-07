"""图谱显示名称只取当前分析、来源标题或原文首句，节点身份由主键决定。"""

import re
import unicodedata
from html import unescape
from urllib.parse import urlsplit

from wiki_app.modules.capture.rules import URL_PATTERN, strip_douyin_share

GRAPH_LABEL_LENGTH = 36
SHARE_SUFFIX = re.compile(r"(?:复制.{0,4}链接|打开抖音|长按复制|点击链接|打开.*?App).*$", re.IGNORECASE)
PARTS = re.compile(r"^\s*(?:[▶►【\[(（#*\s]|[①②③④⑤])+")
GENERIC = {"视频", "抖音", "文章", "图文", "图片", "截图", "收藏", "记录", "内容", "未命名", "学习", "知识", "网页", "链接", "原始输入"}


def clean_label(raw, *, shorten=True, first_sentence=True):
    if not isinstance(raw, str):
        return ""
    text = unicodedata.normalize("NFKC", unescape(raw))
    text = "".join(char for char in text if unicodedata.category(char) != "Cf")
    body, shared = strip_douyin_share(text, has_douyin_link=True)
    text = URL_PATTERN.sub(" ", shared or body)
    text = SHARE_SUFFIX.sub("", text)
    text = re.split(r"\s+(?:#[^\s#]+|@\S+|[-|｜]\s+(?:抖音|哔哩哔哩|B站|小红书)\b)", text, maxsplit=1)[0]
    if first_sentence:
        text = re.split(r"[\r\n。！？!?；;]", text.strip(), maxsplit=1)[0]
    text = PARTS.sub("", text).strip(" \t，,。!！:：|｜-—")
    # 去除分享文案的外框，保留名称内部成对的领域限定，例如 Java(语言)。
    for opening, closing in (("【", "】"), ("[", "]"), ("(", ")")):
        while text.endswith(closing) and text.count(closing) > text.count(opening):
            text = text[:-1].rstrip()
    text = " ".join(text.split())
    if not re.search(r"[^\W_]", text) or text in GENERIC:
        return ""
    return short_label(text) if shorten else text


def short_label(text: str) -> str:
    if len(text) > GRAPH_LABEL_LENGTH:
        return text[:GRAPH_LABEL_LENGTH - 1].rstrip() + "…"
    return text


def resource_fallback(url, kind, identifier):
    host = (urlsplit(url).hostname or "").removeprefix("www.") if url else ""
    platforms = {"douyin.com": "抖音", "v.douyin.com": "抖音", "bilibili.com": "哔哩哔哩",
                 "b23.tv": "哔哩哔哩", "youtube.com": "YouTube", "youtu.be": "YouTube", "xiaohongshu.com": "小红书"}
    name = f"{platforms[host]}内容" if host in platforms else host or {
        "file": "附件", "text": "原文片段",
    }.get(kind, "内容资源")
    # 同站的裸链接也能区分，短号来自资源 ID，避免显示链接路径或查询参数。
    return f"{name} · {identifier[:6]}"
