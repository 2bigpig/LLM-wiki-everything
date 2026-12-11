"""记录修改使用版本检查；历史读取片段始终保留给旧引用使用。"""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from wiki_app.errors import AppError, ModelOutputTruncated, ModelRequestUncertain
from wiki_app.models import ModelCall, ProcessingRun, Record, Source, now
from wiki_app.modules.graph.outbox import request_projection
from wiki_app.schemas import RecordCreate, RecordEdit

ACTIVE = ("queued", "running", "waiting_schedule", "stopping")
PENDING_UPDATE = "pending_update"
RETRYABLE = ("failed", "waiting_configuration", "budget_exceeded", "cancelled")


def original_version(record: Record) -> int:
    return (record.source_edit or {}).get("version", record.version)


def next_read_version(record: Record):
    """重读或重试输入增加处理编号，原文修订号仍指向同一份文本。"""
    record.source_edit = {**record.source_edit, "version": original_version(record)}
    record.version += 1


def edit_span(before: str, after: str) -> tuple[int, str, str]:
    """给长原文定位改动区间，不把无关前后文重复保存到数据库。"""
    left, right = 0, 0
    while left < min(len(before), len(after)) and before[left] == after[left]:
        left += 1
    while right < min(len(before), len(after)) - left and before[-1 - right] == after[-1 - right]:
        right += 1
    return left, before[left:len(before) - right], after[left:len(after) - right]


def light_body_edit(before: str, after: str) -> bool:
    """只自动复用明确的空白修订、纯中文散文内部的单个全角逗号修订。"""
    if before == after:
        return False
    if before.replace("\r\n", "\n").strip("\n") == after.replace("\r\n", "\n").strip("\n"):
        return True
    start, old, new = edit_span(before, after)
    if (old, new) not in (("", "，"), ("，", "")):
        return False
    if "```" in before or "~~~" in before:
        return False
    text = before if not old else after
    line = text[text.rfind("\n", 0, start) + 1:].split("\n", 1)[0]
    return bool(re.fullmatch(r"[\u3400-\u9fff，。！？、；：\u3000 ]+", line)
                and start > 0 and re.fullmatch(r"[\u3400-\u9fff]{2}", text[start - 1:start + 1]))


def edit_preview(before: str, after: str) -> dict:
    start, _, _ = edit_span(before, after)
    begin = max(0, start - 35)
    return {"before": before[begin:start + 160], "after": after[begin:start + 160]}


def normalize_url(value: str) -> str:
    """清理跟踪参数并拒绝含凭证或非网页协议的输入。"""
    try:
        parts = urlsplit(value.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError
        if parts.username or parts.password or parts.port not in (None, 80, 443):
            raise ValueError
        host = parts.hostname.encode("idna").decode().lower()
        if ":" in host:
            host = f"[{host}]"
        port = (
            f":{parts.port}"
            if parts.port and parts.port != (443 if parts.scheme == "https" else 80)
            else ""
        )
        query = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not k.lower().startswith("utm_") and k.lower() not in ("spm", "fbclid")
        ]
        return urlunsplit((parts.scheme, host + port, parts.path or "/", urlencode(query), ""))
    except (ValueError, UnicodeError) as exc:
        raise AppError("请输入有效的 http/https 链接，不支持地址中的密码或自定义端口。") from exc


def queue_run(session: Session, record: Record) -> ProcessingRun:
    """执行记录兼作事务内的待办；队列派发失败不会丢失已提交内容。"""
    run = ProcessingRun(record_id=record.id, version=record.version,
                        original_version=(record.source_edit or {}).get("frozen_version", original_version(record)))
    record.status = "queued"
    session.add(run)
    session.flush()
    from wiki_app.modules.model_management.service import snapshot

    snapshot(session, run)
    from wiki_app.modules.library.previews import request_preview

    request_preview(session, record.id, record.version)
    return run


def create_record(session: Session, data: RecordCreate, client_key: str | None = None) -> Record:
    # 延迟导入防止 URL 规范化规则与统一录入服务形成循环导入。
    from wiki_app.modules.capture.service import create_capture

    return create_capture(session, text=data.content, url=data.url, title=data.title,
                          notes=data.notes, purpose=data.purpose, client_key=client_key)


def get_record(session: Session, record_id: str, lock: bool = False, *, include_trash=False) -> Record:
    query = select(Record).where(Record.id == record_id)
    # 主键不会修改，NO KEY UPDATE 允许其他记录校验关系外键，避免交叉等待。
    record = session.scalar(query.with_for_update(key_share=True) if lock else query)
    if not record or (record.deleted_at and not include_trash):
        raise AppError("记录不存在。", "not_found", 404)
    return record


def stage_knowledge_edit(session: Session, record: Record, old_specs, new_specs, changed, *, reuse_existing=True):
    """创建待确认的处理版本，沿用身份未变的输入和证据。"""
    from wiki_app.modules.capture.service import (
        current_inputs,
        ensure_inputs,
        reuse_inputs,
        spec_key,
    )
    from wiki_app.modules.library.previews import reuse_previews

    inputs = {item.origin: item for item in current_inputs(session, record)}
    excluded = {spec_key(spec) for spec in old_specs
                if (item := inputs.get(spec["origin"])) is not None and not item.included}
    old_version = record.version
    cancel_runs(session, record)
    record.version += 1
    record.status = PENDING_UPDATE
    record.knowledge_changes = sorted(set(record.knowledge_changes) | changed)
    record.coverage = {}
    record.source_edit = {key: value for key, value in record.source_edit.items()
                          if key not in ("frozen_content", "frozen_version")}
    replacements = ensure_inputs(session, record, specs=new_specs, excluded_keys=excluded)
    if reuse_existing:
        unchanged = {spec_key(spec): inputs[spec["origin"]] for spec in old_specs if spec["origin"] in inputs}
        pairs = {}
        for spec, replacement in zip(new_specs, replacements, strict=True):
            prior = unchanged.get(spec_key(spec))
            if prior is not None:
                pairs[prior.id] = prior, replacement
        reuse_inputs(session, record, old_version, pairs)
        reuse_previews(session, record, old_version, pairs)
    pieces = [item for item in replacements if item.origin != "notes"]
    record.kind = "mixed" if len(pieces) > 1 else (
        "link" if record.url else "file" if any(item.kind == "file" for item in pieces) else "text"
    )
    request_projection(session, "record", record.id, record.version, reason="knowledge_edited")


def edit_record(session: Session, record_id: str, data: RecordEdit) -> Record:
    from wiki_app.modules.capture.evidence import source_in_version
    from wiki_app.modules.capture.rules import digest, link_identity, recognize
    from wiki_app.modules.capture.service import current_inputs, input_specs, spec_key
    from wiki_app.modules.search.service import searchable

    record = get_record(session, record_id, lock=True)
    if record.edit_version != data.version:
        raise AppError("记录已在其他页面更新，请比较后保存。", "version_conflict", 409)
    if record.archived:
        raise AppError("请先恢复归档记录，再修改内容。", "archived", 409)
    private_notes = record.private_notes if data.private_notes is None else data.private_notes
    old_fields = (record.title, record.content, record.notes, record.purpose, record.private_notes)
    new_fields = (data.title, data.content, data.notes, data.purpose, private_notes)
    graph_changed = old_fields[:4] != new_fields[:4]
    record.title, record.private_notes = data.title, private_notes
    if old_fields[1:4] != new_fields[1:4]:
        old_specs = input_specs(session, record)
        inputs = {item.origin: item for item in current_inputs(session, record)}
        raw_links = {link["identity"] for link in recognize(record.content)["links"]}
        # 旧接口还允许在正文以外单独传 URL，只有正文内的链接随正文一起删除。
        legacy_url = record.url if record.url and link_identity(record.url)[0] not in raw_links else None
        parsed = recognize(data.content)
        record.url = legacy_url or (parsed["links"][0]["url"] if parsed["links"] else None)
        record.url_key = digest(record.url) if record.url else None
        record.content, record.notes, record.purpose = data.content, data.notes, data.purpose
        new_specs = input_specs(session, record, latest=True)
        if not record.content.strip() and not any(spec["origin"] != "notes" for spec in new_specs):
            raise AppError("请输入内容、链接或添加附件。")

        excluded = {spec_key(spec) for spec in old_specs
                    if (item := inputs.get(spec["origin"])) is not None and not item.included}
        before = {spec_key(spec) for spec in old_specs} - excluded
        after = {spec_key(spec) for spec in new_specs} - excluded
        categories = {"body": "body", "notes": "notes", "url": "links", "file": "attachments"}
        changed = {categories[role or kind] for kind, role, _ in before ^ after}
        if old_fields[3] != data.purpose:
            changed.add("purpose")
        prior_edit = record.source_edit or {}
        previous_version = original_version(record)
        frozen = prior_edit.get("frozen_content", old_fields[1])
        lite = record.status != PENDING_UPDATE and (
            not changed or old_fields[2:4] == new_fields[2:4] and changed == {"body"}
            and light_body_edit(old_fields[1], data.content)
        )
        previews = {key: edit_preview(old, new) for key, old, new in zip(
            ("body", "notes", "purpose"), old_fields[1:4], new_fields[1:4], strict=True,
        ) if old != new}
        record.source_edit = {
            "version": previous_version + 1,
            "changes": {**(prior_edit.get("changes", {}) if record.status == PENDING_UPDATE else {}), **previews},
        }
        if lite:
            record.source_edit = {**record.source_edit, "frozen_content": frozen,
                                  "frozen_version": prior_edit.get("frozen_version", previous_version)}
        elif changed:
            stage_knowledge_edit(session, record, old_specs, new_specs, changed)

    if old_fields != new_fields:
        record.edit_version += 1
        record.updated_at = now()
    if record.title != old_fields[0]:
        # 标题只更新关键词投影，证据正文和语义向量仍是原件的投影。
        for source in session.scalars(select(Source).where(
            Source.record_id == record.id, source_in_version(record.version),
        )):
            source.search_text = searchable(record.title + " " + source.text)
    if data.update_knowledge and (record.status == PENDING_UPDATE or "frozen_content" in record.source_edit):
        update_knowledge(session, record_id, record.version)
    if graph_changed:
        request_projection(session, "record", record.id, record.version, reason="record_edited")
    return record


def update_knowledge(session: Session, record_id: str, content_version: int, raw_version=None) -> ProcessingRun:
    record = get_record(session, record_id, lock=True)
    if (record.version != content_version or record.archived
            or raw_version is not None and original_version(record) != raw_version):
        # 轻微修订从旧整理版本推进后，使用同一原文版本重复确认仍返回原任务。
        if (not record.archived and raw_version == original_version(record)
                and record.source_edit.get("confirmation") == [content_version, record.version]
                and (existing := latest_run(session, record)) is not None):
            return existing
        raise AppError("收藏已更新或归档，请刷新后再确认。", "version_conflict", 409)
    if "frozen_content" in record.source_edit:
        from wiki_app.modules.capture.service import input_specs

        stage_knowledge_edit(session, record, input_specs(session, record),
                             input_specs(session, record, latest=True), {"body"})
        record.source_edit = {**record.source_edit, "confirmation": [content_version, record.version]}
    if record.status == PENDING_UPDATE:
        return queue_run(session, record)
    run = session.scalar(select(ProcessingRun).where(
        ProcessingRun.record_id == record.id, ProcessingRun.version == content_version,
    ).order_by(ProcessingRun.created_at, ProcessingRun.id).limit(1))
    if run is None:
        raise AppError("这条收藏没有待确认的知识更新。", "nothing_to_update", 409)
    return run


def cancel_runs(session: Session, record: Record):
    for run in session.scalars(
        select(ProcessingRun).where(
            ProcessingRun.record_id == record.id,
            ProcessingRun.status.in_(
                (*ACTIVE, "waiting_configuration", "budget_exceeded")
            ),
        )
    ):
        stop_run(run, in_place=False)


def stop_run(run: ProcessingRun, *, in_place=True):
    draining = in_place and run.status == "running"
    run.status = "stopping" if draining else "cancelled"
    run.updated_at = now()
    run.finished_at, run.scheduled_for, run.error = (None if draining else run.updated_at), None, None


def latest_run(session: Session, record: Record):
    return session.scalar(select(ProcessingRun).where(
        ProcessingRun.record_id == record.id, ProcessingRun.version == record.version,
    ).order_by(ProcessingRun.created_at.desc(), ProcessingRun.id.desc()).limit(1))


def retry_record(session: Session, record_id: str, fresh: bool = False, *,
                 run_id=None, expected_update=None) -> ProcessingRun:
    record = get_record(session, record_id, lock=True)
    if record.archived:
        raise AppError("归档记录不会自动处理，请先恢复。", "archived", 409)
    if record.status == PENDING_UPDATE:
        raise AppError("请先确认更新知识。", "update_required", 409)
    last = latest_run(session, record)
    if run_id is not None and (last is None or last.id != run_id):
        raise AppError("此任务已成为历史版本，请在收藏详情处理当前版本。", "superseded", 409)
    # 列表上同一次提交即使丢失响应，也不会重新打开已经结束的下一轮。
    if run_id is not None and (last.status in ("queued", "running", "waiting_schedule", "completed")
                               or expected_update and expected_update != last.updated_at.isoformat()):
        return last
    if last and last.status in ACTIVE:
        raise AppError("这条记录正在排队或处理中。", "already_running", 409)
    if run_id is not None and last.status not in RETRYABLE:
        raise AppError("此任务已经结束。", "not_retryable", 409)
    if last and not fresh and last.error and (last.error == ModelOutputTruncated.message
                                            or "LengthFinishReasonError" in last.error):
        raise ModelOutputTruncated()
    if last and not fresh and (last.error == ModelRequestUncertain.message or session.scalar(
        select(ModelCall.id).where(ModelCall.run_id == last.id, ModelCall.operation == "llm",
            ModelCall.status.in_(("reserved", "unknown"))).limit(1)
    )):
        raise ModelRequestUncertain()
    if last and not fresh and last.status != "completed":
        from wiki_app.models import CaptureInput, CapturePart

        for item in session.scalars(select(CaptureInput).where(
            CaptureInput.record_id == record.id, CaptureInput.version == record.version,
            CaptureInput.status == "failed", CaptureInput.included.is_(True)
        )):
            for part in session.scalars(select(CapturePart).where(CapturePart.input_id == item.id,
                    CapturePart.status.in_(("failed", "waiting_browser", "unavailable")))):
                part.status, part.error, part.error_code = "queued", None, None
            item.status, item.error, item.error_code = "queued", None, None
        # 用户主动继续开启新的自动尝试周期；调用账本和检查点继续保留。
        last.status, last.error, last.finished_at, last.attempts = "queued", None, None, 0
        last.scheduled_for = None
        last.updated_at = now()
        record.status = "queued"
        return last
    return queue_run(session, record)
