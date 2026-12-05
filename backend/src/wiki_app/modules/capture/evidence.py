"""证据写入版本用于溯源，当前归属也包含后续处理版本复用的证据。"""

from sqlalchemy import func, or_, select

from wiki_app.models import Record, RecordSourceUse, Source


def source_in_version(version):
    return or_(Source.version == version, select(RecordSourceUse.source_id).where(
        RecordSourceUse.source_id == Source.id, RecordSourceUse.version == version,
    ).correlate_except(RecordSourceUse).exists())


def input_in_version(version):
    reused = select(RecordSourceUse.input_id).where(
        RecordSourceUse.source_id == Source.id, RecordSourceUse.version == version,
    ).correlate_except(RecordSourceUse).scalar_subquery()
    return func.coalesce(reused, Source.input_id)


def active_source_ids(session, identifiers, *, lock=False):
    if not identifiers:
        return set()
    query = select(Source.id).join(Record).where(
        Source.id.in_(identifiers), Record.archived.is_(False), Record.deleted_at.is_(None),
        source_in_version(Record.version),
    )
    if lock:
        query = query.with_for_update(read=True, of=Record)
    return set(session.scalars(query))
