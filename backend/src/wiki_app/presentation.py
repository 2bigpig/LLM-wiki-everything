"""序列化只暴露产品数据，不返回向量、文件真实路径或服务端密钥。"""

from sqlalchemy import func, select, tuple_

from wiki_app.errors import ModelOutputTruncated, ModelRequestUncertain
from wiki_app.models import Attachment, ModelCall, ProcessingRun, Record, Source
from wiki_app.modules.capture.evidence import active_source_ids


def columns(instance, names: str) -> dict:
    return {name: getattr(instance, name) for name in names.split()}


def record_out(record: Record, analysis=None) -> dict:
    if analysis and analysis.version != record.version:
        analysis = None
    return {
        **columns(
            record,
            "id kind title content url notes private_notes purpose status coverage archived created_at updated_at",
        ),
        "version": record.edit_version,
        "content_version": record.version,
        "original_version": (record.source_edit or {}).get("version", record.version),
        "knowledge_original_version": (record.source_edit or {}).get(
            "frozen_version", (record.source_edit or {}).get("version", record.version)
        ),
        "knowledge_reuse": "frozen_content" in (record.source_edit or {}),
        "knowledge_update_required": record.status == "pending_update",
        "knowledge_changes": record.knowledge_changes,
        "summary": analysis.summary if analysis else "",
        "topics": analysis.topics if analysis else [],
    }


def unresolved_run():
    return select(ModelCall.id).where(ModelCall.run_id == ProcessingRun.id, ModelCall.operation == "llm",
        ModelCall.status.in_(("reserved", "unknown"))).correlate(ProcessingRun).exists()


def run_out(run, unresolved=False) -> dict:
    result = columns(
        run, "id record_id version status stage attempts error created_at updated_at finished_at scheduled_for"
    )
    result["original_version"] = run.original_version or run.version
    if run.error == ModelRequestUncertain.message or unresolved and run.status in ("failed", "cancelled"):
        result["error_code"] = ModelRequestUncertain.code
    elif run.error and (run.error == ModelOutputTruncated.message or "LengthFinishReasonError" in run.error):
        result["error_code"] = ModelOutputTruncated.code
    else:
        result["error_code"] = None
    return result


def analysis_out(analysis, original_version=None) -> dict:
    return {**columns(
        analysis,
        "id run_id record_id version kind summary topics points observations model created_at",
    ), "original_version": original_version or analysis.version}


def source_out(session, sources: list[Source], *, active=None, include_text=True) -> list[dict]:
    if not sources:
        return []
    ids = {s.record_id for s in sources}
    records = {r.id: r for r in session.scalars(select(Record).where(Record.id.in_(ids)))}
    if active is None:
        active = active_source_ids(session, [source.id for source in sources])
    readings = {(record_id, version): raw_version for record_id, version, raw_version in session.execute(
        select(ProcessingRun.record_id, ProcessingRun.version, func.max(ProcessingRun.original_version)).where(
            tuple_(ProcessingRun.record_id, ProcessingRun.version).in_({(s.record_id, s.version) for s in sources})
        ).group_by(ProcessingRun.record_id, ProcessingRun.version)
    )}
    return [
        {
            **columns(s, "id record_id version locator method"),
            **({"text": s.text} if include_text else {}),
            "processing_version": records[s.record_id].version if s.id in active else s.version,
            "original_version": readings.get((s.record_id, s.version)) or s.version,
            "record_title": records[s.record_id].title,
            "stale": s.id not in active,
            "archived": records[s.record_id].archived,
        }
        for s in sources
    ]


def attachments_out(session, record_id: str) -> list[dict]:
    return [
        columns(a, "id record_id filename media_type size sha256")
        for a in session.scalars(select(Attachment).where(Attachment.record_id == record_id))
    ]
