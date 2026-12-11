"""逐输入、逐内容部分持久化，成功结果与旧引用在重试时保留。"""

from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select

from wiki_app import db
from wiki_app.errors import AppError, ConfigurationRequired
from wiki_app.models import Attachment, CaptureInput, CapturePart, Record, Source, now
from wiki_app.modules.capture.evidence import source_in_version
from wiki_app.modules.capture.rules import link_identity
from wiki_app.modules.capture.service import current_inputs, ensure_inputs, resource_for
from wiki_app.modules.graph.outbox import request_projection


def checked_record(session, record_id, version):
    record = session.scalar(select(Record).where(Record.id == record_id).with_for_update(key_share=True))
    if not record or record.archived or record.version != version or record.status in ("cancelled", "stopping"):
        raise AppError("记录版本已更新或归档，停止旧来源处理。", "cancelled", 409)
    return record


def process_inputs(record: Record, attachments: list[Attachment]) -> tuple[list[dict], dict]:
    """保持旧extract_record协议，来源清单持久化后逐个消费，等待授权不占消费者。"""
    from wiki_app.modules.capture.parts import (
        WAIT_CODES,
        discover_input,
        read_content_part,
        store_parts,
    )
    from wiki_app.modules.search.service import searchable

    with db.transaction() as session:
        current = checked_record(session, record.id, record.version)
        existing = current_inputs(session, current)
        inputs = ensure_inputs(session, current)
        if len(existing) != len(inputs):
            request_projection(session, "record", record.id, record.version, reason="inputs_materialized")
    for item in inputs:
        if not item.included or item.status in ("succeeded", "failed", "partial", "waiting_browser", "unavailable", "skipped"):
            continue
        credentials = {}
        try:
            with db.SessionLocal() as session:
                parts = list(session.scalars(select(CapturePart).where(CapturePart.input_id == item.id)))
            needs_discovery = not parts or any(p.kind in ("discovery", "notice") and p.status == "queued" for p in parts)
            # 远端音轨重试需重新取得域作用域登录信息；已落本地的ASR/OCR不会再访问 Ego Lite。
            needs_credentials = any(p.kind in ("remote_audio", "remote_image", "remote_subtitle") and p.status == "queued" for p in parts)
            if needs_discovery or needs_credentials:
                descriptors, metadata, credentials = discover_input(record, item)
                with db.transaction() as session:
                    checked_record(session, record.id, record.version)
                    stored = session.get(CaptureInput, item.id)
                    if item.kind == "url" and metadata.get("url"):
                        identity, final_url = link_identity(metadata["url"])
                        resource_id = resource_for(session, "url", identity, final_url, final_url).id
                        if stored.resource_id != resource_id:
                            stored.resource_id = resource_id
                            request_projection(session, "record", record.id, record.version, reason="resource_redirected")
                        stored.url = final_url
                        duplicate = session.scalar(select(CaptureInput.id).where(
                            CaptureInput.record_id == record.id, CaptureInput.version == record.version,
                            CaptureInput.resource_id == stored.resource_id, CaptureInput.status.in_(("succeeded", "partial")),
                            CaptureInput.id != item.id))
                        if duplicate:
                            stored.status, stored.details = "skipped", ["与本次已读取来源相同，未重复读取。"]
                            continue
                    parts = store_parts(session, stored, descriptors, metadata)
                    keys = {d["key"] for d in descriptors}
                    fresh = {d["key"]: d for d in descriptors}
                    for part in parts:
                        if part.kind in ("discovery", "notice") and part.part_key not in keys:
                            part.status, part.error, part.error_code = "skipped", None, None
                        elif part.status == "queued" and part.part_key in fresh:
                            part.payload = fresh[part.part_key]["payload"]
            for part in parts:
                if part.status != "queued":
                    continue
                try:
                    raw, details = read_content_part(record, item, part, credentials)
                    with db.transaction() as session:
                        current_record = checked_record(session, record.id, record.version)
                        stored_part = session.get(CapturePart, part.id)
                        # 来源身份由稳定部分key组成，与下载URL或错误重试次数无关。
                        origin = "part:" + str(uuid5(NAMESPACE_URL, item.origin + ":" + part.part_key))
                        for ordinal, piece in enumerate(raw):
                            sid = str(uuid5(NAMESPACE_URL, f"{record.id}:{record.version}:{origin}:{ordinal}"))
                            if not session.get(Source, sid):
                                session.add(Source(id=sid, record_id=record.id, version=record.version,
                                    input_id=item.id, origin=origin, ordinal=ordinal, text=piece["text"], method=piece["method"],
                                    locator={**piece["locator"], "part_key": part.part_key, "part_id": part.id},
                                    search_text=searchable(current_record.title + " " + piece["text"])))
                        stored_part.status = "succeeded" if raw else "unavailable"
                        stored_part.error, stored_part.error_code = None, None
                        stored_part.details, stored_part.fetched_at = details, now()
                except Exception as exc:
                    if isinstance(exc, AppError) and exc.code == "cancelled":
                        raise
                    with db.transaction() as session:
                        checked_record(session, record.id, record.version)
                        stored_part = session.get(CapturePart, part.id)
                        stored_part.status = "waiting_browser" if isinstance(exc, AppError) and exc.code in WAIT_CODES else "failed"
                        stored_part.error = exc.message if isinstance(exc, AppError) else "此部分读取失败，请检查原始资料后重试。"
                        stored_part.error_code = exc.code if isinstance(exc, AppError) else "read_failed"
                        stored_part.fetched_at = now()
            with db.transaction() as session:
                checked_record(session, record.id, record.version)
                stored = session.get(CaptureInput, item.id)
                parts = list(session.scalars(select(CapturePart).where(CapturePart.input_id == item.id)))
                good = any(p.status == "succeeded" for p in parts)
                failed = [p for p in parts if p.status in ("failed", "waiting_browser")]
                stored.status = "partial" if good and failed else "succeeded" if good else (
                    "waiting_browser" if any(p.status == "waiting_browser" for p in parts) else "failed" if failed else "unavailable")
                stored.error = "；".join(f"{p.label}：{p.error}" for p in failed) or None
                stored.error_code = failed[0].error_code if failed else None
                stored.details = [detail for p in parts for detail in p.details]
                stored.fetched_at = now()
        except Exception as exc:
            if isinstance(exc, AppError) and exc.code == "cancelled":
                raise
            with db.transaction() as session:
                checked_record(session, record.id, record.version)
                stored = session.get(CaptureInput, item.id)
                stored.status = "waiting_browser" if isinstance(exc, AppError) and exc.code in WAIT_CODES else "failed"
                stored.error = exc.message if isinstance(exc, AppError) else "读取失败，请检查链接或文件后重试。"
                stored.error_code = exc.code if isinstance(exc, AppError) else "read_failed"
                stored.fetched_at = now()
    with db.SessionLocal() as session:
        current = session.get(Record, record.id)
        if current.version != record.version or current.archived or current.status in ("cancelled", "stopping"):
            raise AppError("记录已更新或停止处理。", "cancelled", 409)
        inputs = current_inputs(session, current)
        sources = list(session.scalars(select(Source).where(Source.record_id == record.id, source_in_version(record.version))))
    failures = [f"{item.label}：{item.error}" for item in inputs if item.error]
    details = [detail for item in inputs for detail in item.details] + failures
    if not sources and any(item.error_code == "configuration_required" for item in inputs):
        raise ConfigurationRequired("；".join(failures))
    if not sources and any(item.status == "failed" and item.error_code not in (
            "no_readable_content", "no_audio") for item in inputs):
        raise AppError("；".join(failures), "read_failed")
    pieces = [{key: getattr(source, key) for key in ("input_id", "text", "method", "locator", "origin", "ordinal")}
              for source in sources if source.version == record.version]
    return pieces, {"status": "saved_only" if not sources else "partial" if failures else "complete",
        "details": list(dict.fromkeys(details)), "source_count": len(sources),
        "wiki_note": "尚未取得可分析文字；原始内容、元数据与预览已保留。" if not sources else "",
        "reading_version": record.version}
