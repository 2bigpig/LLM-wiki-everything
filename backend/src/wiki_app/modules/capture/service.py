"""每次主动收藏独立保存；资源身份只用于关联，不覆盖历史原件。"""

from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.models import (
    Attachment,
    CaptureInput,
    CapturePart,
    Record,
    RecordSourceUse,
    Resource,
    Source,
    new_id,
    now,
)
from wiki_app.modules.capture.evidence import input_in_version, source_in_version
from wiki_app.modules.capture.rules import digest, link_identity, recognize
from wiki_app.modules.graph.outbox import request_projection


def insert_once(session, model, values: dict, keys: list[str]):
    """数据库唯一约束处理并发，不能先查再插导致两个收藏互相回滚。"""
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    return session.execute(insert(model).values(**values).on_conflict_do_nothing(index_elements=keys)).rowcount


def resource_for(session, kind: str, identity: str, label: str, url: str | None = None) -> Resource:
    key = digest(kind + ":" + identity)
    identifier = str(uuid5(NAMESPACE_URL, "wiki-resource:" + key))
    insert_once(session, Resource, {"id": identifier, "identity": key, "kind": kind,
                                  "label": label[:500], "url": url, "created_at": now()}, ["identity"])
    return session.scalar(select(Resource).where(Resource.identity == key))


def current_inputs(session, record: Record) -> list[CaptureInput]:
    return list(session.scalars(select(CaptureInput).where(
        CaptureInput.record_id == record.id, CaptureInput.version == record.version
    ).order_by(CaptureInput.position, CaptureInput.id)))


def normalized_text(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def input_specs(session, record: Record, *, legacy=False, latest=False):
    """同一份纯规则清单用于比较和落库，跟抓取后更新的资源身份解耦。"""
    # 旧初始化脚本会在运行期字段补齐前调用这里，使用当时表上的原文。
    content = record.content if legacy or latest else (record.source_edit or {}).get("frozen_content", record.content)
    parsed = {"body": content, "links": []} if legacy else recognize(content)
    links = parsed["links"]
    if record.url:
        identity, url = link_identity(record.url)
        if all(item["identity"] != identity for item in links):
            links.insert(0, {"identity": identity, "url": url})
    body, notes = normalized_text(parsed["body"]), normalized_text(record.notes)
    specs = []
    if body:
        specs.append(dict(kind="text", origin="body", label="原始输入", identity=body, text=body))
    if notes:
        specs.append(dict(kind="text", origin="notes", label="收藏原因", identity=notes, text=notes))
    for index, link in enumerate(links):
        specs.append(dict(kind="url", origin=f"link:{index}", label=link["url"],
                          identity=link["identity"], url=link["url"]))
    seen = set()
    for attachment in session.scalars(select(Attachment).where(
        Attachment.record_id == record.id, Attachment.derived.is_(False)
    )):
        if attachment.sha256 in seen:
            continue
        seen.add(attachment.sha256)
        specs.append(dict(kind="file", origin=attachment.id, label=attachment.filename,
                          identity=attachment.sha256, attachment_id=attachment.id))
    return specs


def spec_key(spec):
    return spec["kind"], spec["origin"] if spec["kind"] == "text" else "", spec["identity"]


def ensure_inputs(session, record: Record, excluded: list[str] | None = None, *, legacy=False,
                  specs=None, excluded_keys=None) -> list[CaptureInput]:
    """创建当前版本来源；已有版本不重建，以保留逐来源状态和重试幂等。"""
    existing = current_inputs(session, record)
    if existing:
        return existing
    specs = input_specs(session, record, legacy=legacy) if specs is None else specs
    excluded = set(excluded or [])
    excluded_keys = set(excluded_keys or ())
    enabled = {spec_key(spec) for spec in specs
               if spec_key(spec) not in excluded_keys and spec.get("url") not in excluded}
    maximum = get_settings().capture_max_links
    if sum(key[0] == "url" for key in enabled) > maximum:
        raise AppError(f"一次最多自动读取 {maximum} 个链接。", "capture_limit")
    result = []
    for position, spec in enumerate(specs):
        fields = dict(spec)
        identity = fields.pop("identity")
        label = record.title if spec["origin"] == "body" else spec["label"]
        resource = resource_for(session, spec["kind"], identity, label, spec.get("url"))
        included = spec_key(spec) in enabled
        item = CaptureInput(id=new_id(), record_id=record.id, version=record.version,
                            resource_id=resource.id, position=position, included=included,
                            status="queued" if included else "skipped", **fields)
        session.add(item)
        result.append(item)
    session.flush()
    return result


def create_capture(session, *, text="", url=None, title="", notes="", purpose="auto",
                   files=None, excluded=None, client_key=None) -> Record:
    """所有新旧提交入口共用保存逻辑，只有请求幂等键相同才复用收藏事件。"""
    from wiki_app.modules.library.service import normalize_url, queue_run

    if client_key:
        existing = session.scalar(select(Record).where(Record.client_key == client_key))
        if existing:
            if existing.deleted_at:
                raise AppError("该次收藏已移入回收站。", "deleted", 410)
            return existing
    files = files or []
    if not text.strip() and not url and not files:
        raise AppError("请输入内容、链接或添加附件。")
    if len(files) > get_settings().capture_max_attachments:
        raise AppError(f"一次最多上传 {get_settings().capture_max_attachments} 个文件。", "capture_limit")
    parsed = recognize(text)
    primary = normalize_url(url) if url else (parsed["links"][0]["url"] if parsed["links"] else None)
    record = Record(id=new_id(), client_key=client_key, kind="text", title=title.strip() or (
        parsed["body"].splitlines()[0][:100] if parsed["body"] else parsed["share_title"] or (
            files[0].filename if files else primary or "原始输入"
        )
    )[:300], content=text, url=primary, url_key=digest(primary) if primary else None,
        notes=notes, purpose=purpose, version=1)
    session.add(record)
    session.flush()
    for attachment in files:
        attachment.record_id = record.id
        session.add(attachment)
    session.flush()
    inputs = ensure_inputs(session, record, excluded)
    parts = [item for item in inputs if item.origin != "notes"]
    record.kind = "mixed" if len(parts) > 1 else (
        "link" if primary else "file" if files else "text")
    record.coverage = {"details": parsed["warnings"]}
    queue_run(session, record)
    request_projection(session, "record", record.id, record.version, reason="capture")
    return record


def input_out(item: CaptureInput, session=None) -> dict:
    """公开读取状态和定位，绝不返回下载地址、存储路径或临时鉴权信息。"""
    result = {key: getattr(item, key) for key in (
        "id", "resource_id", "version", "kind", "origin", "label", "url", "attachment_id", "position",
        "included", "status", "error", "error_code", "details", "fetched_at")}
    result["parts"] = []
    if session is not None:
        for part in session.scalars(select(CapturePart).where(CapturePart.input_id == item.id).order_by(CapturePart.part_key)):
            result["parts"].append({key: getattr(part, key) for key in (
                "id", "part_key", "kind", "label", "status", "error", "error_code", "details", "fetched_at")}
                | {"metadata": {k: str(v)[:500] for k, v in part.metadata_json.items()
                                if k in ("title", "author", "published_at")}})
    return result


def history_matches(session, record: Record) -> list[dict]:
    """按资源查历史；当前一次收藏即使重读多次也只计一次。"""
    ids = {item.resource_id for item in current_inputs(session, record) if item.included and item.origin != "notes"}
    if not ids:
        return []
    rows = session.execute(select(CaptureInput.resource_id, Record).join(
        Record, Record.id == CaptureInput.record_id
    ).where(CaptureInput.resource_id.in_(ids), CaptureInput.origin != "notes", Record.id != record.id,
            Record.created_at <= record.created_at, Record.deleted_at.is_(None),
            CaptureInput.version == Record.version).order_by(Record.created_at.desc(), Record.id)
            .limit(get_settings().graph_max_nodes))
    matches, seen = [], set()
    for resource_id, previous in rows:
        if (resource_id, previous.id) in seen:
            continue
        seen.add((resource_id, previous.id))
        matches.append({"resource_id": resource_id, "record_id": previous.id,
                        "title": previous.title, "created_at": previous.created_at,
                        "archived": previous.archived})
    return matches


def reuse_inputs(session, record, old_version, pairs, *, retry_input=None, retry_part=None):
    """沿输入归属复制读取状态，对未失效的片段复用证据 ID 和向量。"""
    parts_by_input = {}
    for part in session.scalars(select(CapturePart).where(CapturePart.input_id.in_(pairs))):
        parts_by_input.setdefault(part.input_id, []).append(part)
    retry_keys = {}
    for old_id, (old, replacement) in pairs.items():
        retry_keys[old_id] = set()
        retrying = old_id == retry_input
        replacement.resource_id, replacement.url = old.resource_id, old.url
        replacement.status = "queued" if retrying else old.status
        replacement.details = [] if retrying else list(old.details)
        replacement.error = None if retrying else old.error
        replacement.error_code = None if retrying else old.error_code
        replacement.fetched_at = None if retrying else old.fetched_at
        for part in parts_by_input.get(old_id, []):
            reset = retrying and (not retry_part or part.id == retry_part) and part.status in (
                "failed", "waiting_browser", "unavailable",
            )
            if reset:
                retry_keys[old_id].add(part.part_key)
            session.add(CapturePart(id=new_id(), input_id=replacement.id, part_key=part.part_key,
                kind=part.kind, label=part.label, status="queued" if reset else part.status,
                payload=dict(part.payload), metadata_json=dict(part.metadata_json),
                details=[] if reset else list(part.details), error=None if reset else part.error,
                error_code=None if reset else part.error_code, fetched_at=None if reset else part.fetched_at))
    owner = input_in_version(old_version)
    sources = session.execute(select(Source, owner).where(
        Source.record_id == record.id, source_in_version(old_version),
    ))
    for source, old_id in sources:
        if old_id is None:
            # 少量旧数据只有来源片段，按明确的正文或备注来源匹配。
            legacy_origin = {"user_text": "body", "user_note": "notes"}.get(source.method, source.origin)
            old_id = next((key for key, (old, _) in pairs.items() if old.origin == legacy_origin), None)
        if old_id not in pairs or source.locator.get("part_key") in retry_keys[old_id]:
            continue
        if old_id == retry_input and not parts_by_input.get(old_id):
            continue
        session.add(RecordSourceUse(source_id=source.id, version=record.version, input_id=pairs[old_id][1].id))


def clone_inputs(session, record: Record, old_version: int, failed_only=False, retry_input=None, retry_part=None):
    """重读建立新输入版本，单部分重试复用其余成功证据。"""
    old = list(session.scalars(select(CaptureInput).where(
        CaptureInput.record_id == record.id, CaptureInput.version == old_version)))
    if not old:
        result = ensure_inputs(session, record)
        request_projection(session, "record", record.id, record.version, reason="inputs")
        return result
    pairs = {}
    for item in old:
        values = {key: getattr(item, key) for key in ("resource_id", "origin", "kind", "label",
                  "url", "text", "attachment_id", "position", "included")}
        replacement = CaptureInput(id=new_id(), record_id=record.id, version=record.version,
            status="queued" if item.included else "skipped", **values)
        session.add(replacement)
        pairs[item.id] = item, replacement
    session.flush()
    if failed_only:
        reuse_inputs(session, record, old_version, pairs, retry_input=retry_input, retry_part=retry_part)
        from wiki_app.modules.library.previews import reuse_previews

        reuse_previews(session, record, old_version, pairs)
    request_projection(session, "record", record.id, record.version, reason="inputs")


def retry_failed(session, record_id: str, input_id: str, part_id=None):
    """重试只增加读取版本，不增加收藏事件；可只重试一个失败分支。"""
    from wiki_app.modules.library.service import (
        ACTIVE,
        cancel_runs,
        get_record,
        next_read_version,
        queue_run,
    )

    record = get_record(session, record_id, lock=True)
    item = session.get(CaptureInput, input_id)
    if not item or item.record_id != record.id or item.version != record.version:
        raise AppError("来源版本已更新，请刷新后重试。", "version_conflict", 409)
    if record.archived or record.status in (*ACTIVE, "pending_update"):
        raise AppError("请等待处理结束或恢复归档后再重试。", "already_running", 409)
    if item.status not in ("failed", "partial", "waiting_browser", "unavailable"):
        raise AppError("只能重试尚未读取成功的来源。")
    if part_id:
        part = session.get(CapturePart, part_id)
        if not part or part.input_id != item.id or part.status not in ("failed", "waiting_browser", "unavailable"):
            raise AppError("内容部分不存在、已更新或已读取成功。", "version_conflict", 409)
    cancel_runs(session, record)
    old_version = record.version
    next_read_version(record)
    record.coverage = {}
    clone_inputs(session, record, old_version, failed_only=True, retry_input=input_id, retry_part=part_id)
    return queue_run(session, record)
