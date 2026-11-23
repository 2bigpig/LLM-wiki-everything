"""读取原件并生成带位置的证据片段；不同部分独立处理和重试。"""

import hashlib
from zipfile import BadZipFile, ZipFile

import pdfplumber
from docx import Document
from PIL import Image

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations.content_discovery import valid_text
from wiki_app.integrations.media import inference, probe
from wiki_app.integrations.storage import storage_path
from wiki_app.models import Attachment, Record


def split_text(text: str, size: int | None = None) -> list[str]:
    """优先按换行切分，超长段落切片；保留原文表达供引用核对。"""
    size = get_settings().chunk_chars if size is None else size
    result, current = [], ""
    for line in text.replace("\r\n", "\n").splitlines(keepends=True):
        for offset in range(0, len(line), size):
            part = line[offset:offset + size]
            if current and len(current) + len(part) > size:
                result.append(current.strip())
                current = ""
            current += part
    if current.strip():
        result.append(current.strip())
    return [part for part in result if part]


def file_parts(attachment: Attachment) -> list[dict]:
    """后缀仅用于初筛，PDF/ZIP/位图/音轨均交给真实解析器校验。"""
    settings, path = get_settings(), storage_path(attachment.storage_key)
    if not path.is_file():
        raise AppError("原始文件已缺失，请重新上传。", "file_missing")
    locator = {"attachment_id": attachment.id, "filename": attachment.filename}
    parts = []

    def add(key, kind, label, **payload):
        parts.append({"key": key, "kind": kind, "label": label,
                      "payload": {"locator": locator, **payload}})

    suffix = path.suffix.lower()
    if suffix in (".txt", ".md"):
        if path.stat().st_size > settings.text_max_bytes:
            raise AppError("文本超过大小上限，请拆分后上传。", "text_limit")
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            text = path.read_text(encoding="gb18030")
        add("text", "text", "文件文字", text=text, method="text")
    elif suffix == ".docx":
        try:
            with ZipFile(path) as archive:
                if len(archive.infolist()) > settings.docx_max_entries or sum(
                    item.file_size for item in archive.infolist()) > settings.docx_max_unpacked_bytes:
                    raise AppError("DOCX 解压后超过安全处理上限。", "document_limit")
                if "word/document.xml" not in archive.namelist():
                    raise AppError("文件不是有效的 DOCX。", "invalid_format")
            document = Document(path)
        except BadZipFile:
            raise AppError("文件不是有效的 DOCX。", "invalid_format") from None
        # 按文档XML顺序记录段落、表格和图片位置，表格内的嵌图同样可发现。
        text, images, position, paragraph, table = [], {}, 0, 0, 0
        for block in document.element.body:
            position += 1
            if block.tag.endswith('}p'):
                paragraph += 1
                location = {"paragraph": paragraph}
            elif block.tag.endswith('}tbl'):
                table += 1
                location = {"table": table}
            else:
                location = {}
            texts = block.xpath('.//w:t/text()')
            if texts:
                text.append({"text": " | ".join(texts), "method": "docx",
                             "locator": {**locator, "block": position, **location}})
            for rid in block.xpath(".//a:blip/@r:embed | .//*[local-name()='imagedata']/@r:id"):
                relation = document.part.rels.get(rid)
                if not relation or relation.is_external:
                    continue
                blob = relation.target_part.blob
                digest = hashlib.sha256(blob).hexdigest()
                if digest in images:
                    images[digest]["payload"]["locator"]["positions"].append(position)
                    continue
                if len(images) >= settings.discovery.max_images:
                    continue
                key = f"derived/{attachment.id}/docx-{digest}.png"
                # 原样保存字节，Pillow在OCR前验证真实图片格式，扩展名不作为可信依据。
                image_path = storage_path(key)
                image_path.parent.mkdir(parents=True, exist_ok=True)
                image_path.write_bytes(blob)
                descriptor = {"key": "image:" + digest[:32], "kind": "image", "label": f"Word 嵌入图片 {len(images) + 1}",
                    "payload": {"storage_key": key, "method": "docx_ocr",
                                "locator": {**locator, "block": position, "positions": [position]}}}
                images[digest] = descriptor
        if text:
            add("text", "text", "Word 段落与表格", pieces=text, method="docx")
        parts.extend(images.values())
    elif suffix == ".pdf":
        with path.open("rb") as stream:
            if not stream.read(1024).lstrip().startswith(b"%PDF-"):
                raise AppError("文件不是有效的 PDF。", "invalid_format")
        with pdfplumber.open(path) as document:
            total_pages = len(document.pages)
            for number, page in enumerate(document.pages[:settings.pdf_max_pages], 1):
                text = page.extract_text() or ""
                if valid_text(text):
                    add(f"page:{number}:text", "text", f"PDF 第 {number} 页文字", text=text, method="pdf_text",
                        locator={**locator, "page": number})
                if len(text.strip()) < settings.pdf_ocr_min_chars:
                    add(f"page:{number}:ocr", "pdf_ocr", f"PDF 第 {number} 页扫描识别", storage_key=attachment.storage_key,
                        page=number, method="pdf_ocr", locator={**locator, "page": number})
        if total_pages > settings.pdf_max_pages:
            add("page-limit", "notice", "PDF 页数限制", message=f"仅处理前 {settings.pdf_max_pages} 页。")
    elif attachment.media_type.startswith("image/"):
        add("image", "image", "图片文字识别", storage_key=attachment.storage_key, method="ocr")
    else:
        info = probe(path)
        if info["audio"]:
            add("audio", "audio", "音轨转写", storage_key=attachment.storage_key, method="asr")
        else:
            add("no-audio", "notice", "未取得音轨", message="文件没有可读取音轨；本轮不理解视频画面。")
    return parts


def read_part(kind: str, payload: dict) -> tuple[list[dict], list[str]]:
    """模型只处理本地文件；ASR用FFmpeg解码，保留原媒体时间，不裁剪后重置。"""
    settings = get_settings()
    locator, pieces = dict(payload.get("locator", {})), []

    def add(text, method, **position):
        if valid_text(text):
            pieces.extend({"text": part, "method": method, "locator": {**locator, **position}}
                          for part in split_text(text))

    if kind == "text":
        if payload.get("pieces"):
            for piece in payload["pieces"]:
                add(piece["text"], piece["method"], **{k: v for k, v in piece["locator"].items() if k not in locator})
        else:
            add(payload.get("text", ""), payload.get("method", "web"))
    elif kind in ("image", "pdf_ocr"):
        key = payload["storage_key"]
        if kind == "pdf_ocr":
            with pdfplumber.open(storage_path(key)) as document:
                image_path = storage_path(f"derived/{locator['attachment_id']}/page-{payload['page']}.png")
                image_path.parent.mkdir(parents=True, exist_ok=True)
                document.pages[payload["page"] - 1].to_image(resolution=settings.pdf_render_dpi).save(image_path)
                key = image_path.relative_to(settings.data_dir.resolve()).as_posix()
        try:
            with Image.open(storage_path(key)) as image:
                if image.width * image.height > settings.image_max_pixels:
                    raise AppError("图片超过像素限制。", "image_limit")
                image.verify()
        except (OSError, Image.DecompressionBombError):
            raise AppError("图片损坏或格式无法识别。", "invalid_format") from None
        for item in inference("ocr", key)["segments"]:
            add(item["text"], payload.get("method", "ocr"), bbox=item.get("bbox"))
    elif kind == "audio":
        info = probe(storage_path(payload["storage_key"]))
        if not info["audio"]:
            raise AppError("媒体中没有音轨，未分析视频画面。", "no_audio")
        for item in inference("asr", payload["storage_key"])["segments"]:
            if 0 <= item["start"] <= item["end"] <= info["duration"] + 1:
                add(item["text"], "asr", start=item["start"], end=item["end"], speaker=item.get("speaker"))
    elif kind == "notice":
        return [], [payload["message"]]
    if not pieces:
        raise AppError("未取得有效文字或可识别语音，原件与预览仍保留。", "no_readable_content")
    return pieces, []


def extract_attachment(attachment: Attachment) -> tuple[list[dict], list[str]]:
    """兼容旧调用；独立部分失败不丢失其他成功结果。"""
    pieces, notices, last_error = [], [], None
    for part in file_parts(attachment):
        try:
            raw, details = read_part(part["kind"], part["payload"])
            pieces.extend(raw)
            notices.extend(details)
        except AppError as exc:
            notices.append(part["label"] + "：" + exc.message)
            last_error = exc
    if not pieces and last_error:
        raise last_error
    return pieces, notices


def extract_record(record: Record, attachments: list[Attachment]) -> tuple[list[dict], dict]:
    from wiki_app.modules.capture.processing import process_inputs

    return process_inputs(record, attachments)
