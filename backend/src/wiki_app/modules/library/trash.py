"""删除的是一次收藏。共享资源和其他收藏的证据不能沿着资源 ID 一起清除。"""

from pathlib import Path

from sqlalchemy import delete, func, inspect, or_, select, text, update

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations import llm
from wiki_app.integrations.resources import WIKI_LOCK, advisory_slot
from wiki_app.integrations.storage import storage_path
from wiki_app.models import (
    Analysis,
    Attachment,
    CaptureInput,
    CaptureInsight,
    CapturePart,
    FileRemoval,
    ManagedModel,
    ModelCall,
    ProcessingRun,
    Record,
    RecordPreview,
    RecordSourceUse,
    RecordTopic,
    Relation,
    Resource,
    ResourceReviewState,
    ReviewCard,
    Source,
    SourceVector,
    WikiPage,
    WikiRepair,
    WikiRevision,
    new_id,
    now,
)
from wiki_app.modules.capture.evidence import active_source_ids
from wiki_app.modules.graph.outbox import request_projection
from wiki_app.modules.knowledge.service import (
    apply_wiki,
    restore_withdrawn_pages,
    retire_wiki,
    wiki_citations,
)
from wiki_app.modules.library.service import cancel_runs, get_record
from wiki_app.modules.model_management import budget, scheduling
from wiki_app.modules.model_management.service import preferences, revision_config
from wiki_app.schemas import WikiDrafts


def cited_pages(session, record_id):
    return list(session.scalars(wiki_citations(session).with_only_columns(WikiPage.id)
                                .where(Source.record_id == record_id).distinct().order_by(WikiPage.id)))


def impact(session, record):
    resources = select(CaptureInput.resource_id).where(
        CaptureInput.record_id == record.id, CaptureInput.version == record.version,
        CaptureInput.included.is_(True), CaptureInput.kind.in_(("url", "file")))
    duplicates = session.execute(select(Record.id, Record.title).join(CaptureInput).where(
        Record.id != record.id, Record.deleted_at.is_(None), CaptureInput.version == Record.version,
        CaptureInput.included.is_(True), CaptureInput.resource_id.in_(resources)).group_by(Record.id, Record.title))
    relations = session.scalar(select(func.count()).select_from(Relation).where(
        or_(Relation.record_id == record.id, Relation.target_id == record.id), Relation.feedback != "ignored"))
    return {"pages": len(cited_pages(session, record.id)), "relations": relations,
            "other_captures": [{"id": rid, "title": title} for rid, title in duplicates], "version": record.edit_version}


def queue_repair(session, page, automatic):
    job = session.get(WikiRepair, page.id, with_for_update=True)
    if job is None:
        job = WikiRepair(id=page.id, status="manual")
        session.add(job)
    if automatic or job.status in ("queued", "waiting_schedule", "budget_exceeded"):
        job.status = "queued"
        model_id = preferences(session).bindings.get("default")
        model = session.get(ManagedModel, model_id) if model_id else None
        job.revision_id = model.revision_id if model and model.enabled else None
    else:
        job.status = "manual"
    job.generation, job.error, job.scheduled_for = new_id(), None, None
    return job


def move(session, record_id, version, incorrect):
    record = get_record(session, record_id, lock=True, include_trash=True)
    if record.deleted_at:
        return
    if record.edit_version != version:
        raise AppError("收藏已修改，请重新确认删除范围。", "version_conflict", 409)
    page_ids = cited_pages(session, record.id)
    record.previously_archived, record.archived, record.deleted_at = record.archived, True, now()
    record.edit_version += 1
    cancel_runs(session, record)
    if record.status in ("queued", "running", "waiting_schedule", "waiting_configuration", "budget_exceeded", "stopping"):
        record.status = "cancelled"
    session.flush()
    for page_id in page_ids:
        page = session.get(WikiPage, page_id, with_for_update=True, populate_existing=True)
        if not page or not session.scalar(select(Source.id).where(
            Source.record_id == record.id, Source.id.in_(page.source_ids)).limit(1)):
            continue
        if active_source_ids(session, page.source_ids):
            queue_repair(session, page, incorrect)
        else:
            retire_wiki(session, page.id, page.version, None)
            job = session.get(WikiRepair, page.id)
            if job:
                session.delete(job)
    request_projection(session, "record", record.id, record.edit_version, reason="archived")


def restore(session, record_id):
    record = get_record(session, record_id, lock=True, include_trash=True)
    if record.deleted_at:
        record.deleted_at, record.archived = None, record.previously_archived
        record.edit_version += 1
        # 有新版的页面不回滚。只恢复仍保持撤下状态且证据完整的正文。
        if not record.archived:
            restore_withdrawn_pages(session, record.id)
        for page_id in cited_pages(session, record.id):
            page = session.get(WikiPage, page_id, with_for_update=True)
            job = session.get(WikiRepair, page_id, with_for_update=True)
            if job and active_source_ids(session, page.source_ids) == set(page.source_ids):
                session.delete(job)
        request_projection(session, "record", record.id, record.edit_version, reason="restored")
    return record


def authorize_repair(session, key, current):
    page_id, generation = key
    job = session.get(WikiRepair, page_id, with_for_update=True)
    if job is None or job.generation != generation or job.status != "queued":
        raise AppError("页面复核已被更新。", "cancelled", 409)
    policy = scheduling.read_policy(session)
    if not scheduling.is_open(policy, current):
        raise scheduling.ScheduleDeferred(scheduling.next_open(policy, current), policy)


def repair(page_id):
    from wiki_app.modules.processing.graph import source_payload

    with advisory_slot(WIKI_LOCK):
        with db.transaction() as session:
            # 与删除、恢复、手动复核保持相同的锁顺序，避免清掉刚更新的待办。
            page = session.get(WikiPage, page_id, with_for_update=True)
            job = session.get(WikiRepair, page_id, with_for_update=True)
            if not page or not job or job.status != "queued":
                return
            key = (page_id, job.generation)
            version, citations = page.version, set(page.source_ids)
            valid = active_source_ids(session, citations)
            if citations == valid:
                session.delete(job)
                return
            sources = {s.id: s for s in session.scalars(select(Source).where(Source.id.in_(valid)))}
        try:
            draft = None
            if sources:
                with db.transaction() as session:
                    authorize_repair(session, key, now())
                    config = revision_config(session, job.revision_id)
                result = llm.request(config, None, "wiki", "只用剩余有效证据重写指定页面。每节必须引用输入片段。"
                                     "若均不支持该主题，返回空 pages。不要推断原来源的说法为假。",
                                     {"page_id": page.id, "title": page.title, "sources": source_payload(list(sources.values()))},
                                     WikiDrafts, repair=key)
                if result.pages:
                    draft = result.pages[0]
                    if len(result.pages) != 1 or draft.page_id != page_id:
                        raise AppError("复核返回了其他页面，请重试。", "invalid_output", 502)
            with db.transaction() as session:
                # 被撤下的来源也要锁定；否则恢复收藏可能恰好发生在引用校验与提交之间。
                list(session.scalars(select(Record.id).join(Source).where(Source.id.in_(citations))
                                     .order_by(Record.id).with_for_update(read=True, of=Record)))
                live = active_source_ids(session, citations)
                current = session.get(WikiPage, page_id, with_for_update=True)
                current_job = session.get(WikiRepair, page_id, with_for_update=True)
                if not current_job or current_job.generation != key[1]:
                    return
                if live != valid or current.version != version:
                    raise AppError("来源或页面已变更，请重新确认复核。", "version_conflict", 409)
                if draft:
                    apply_wiki(session, draft, None, sources, {page_id: version})
                elif sources:
                    raise AppError("仍有有效来源，模型没有返回可核对的页面。原有有效章节和历史已保留。", "invalid_output", 502)
                else:
                    retire_wiki(session, page_id, version, None)
                session.delete(current_job)
        except Exception as exc:
            with db.transaction() as session:
                row = session.get(WikiRepair, page_id, with_for_update=True)
                if row and row.generation == key[1]:
                    if isinstance(exc, scheduling.ScheduleDeferred):
                        row.status = "waiting_schedule"
                    elif isinstance(exc, budget.DailyBudgetExceeded):
                        row.status = "budget_exceeded"
                    else:
                        row.status = "failed"
                    row.error = exc.message if isinstance(exc, AppError) else "复核失败，请查看 Worker 日志。"
                    row.scheduled_for = getattr(exc, "scheduled_for", None)
            if not isinstance(exc, AppError):
                raise


def pending_repairs(session, limit):
    for job in session.scalars(select(WikiRepair).where(
        WikiRepair.status.in_(("waiting_schedule", "budget_exceeded"))).with_for_update(skip_locked=True)):
        if job.status == "waiting_schedule" and not scheduling.is_open(scheduling.read_policy(session), now()):
            continue
        if job.status == "budget_exceeded" and budget.status(session)["blocked"]:
            continue
        job.status, job.error, job.scheduled_for = "queued", None, None
    return list(session.scalars(select(WikiRepair.id).where(WikiRepair.status == "queued").limit(limit)))


def purge(session, record_id, version):
    record = get_record(session, record_id, lock=True, include_trash=True)
    if not record.deleted_at or record.edit_version != version:
        raise AppError("请在回收站重新确认永久删除。", "version_conflict", 409)
    runs = select(ProcessingRun.id).where(ProcessingRun.record_id == record_id)
    if session.scalar(select(ModelCall.id).where(ModelCall.run_id.in_(runs),
                                                ModelCall.status == "reserved").limit(1)):
        raise AppError("仍有模型调用正在结算，请稍后重试。", "busy", 409)
    # 后台消费者可能仍持有文件；队列完成退出后才能永久清除。
    if session.get_bind().dialect.name == "postgresql":
        if session.scalar(text("SELECT to_regclass('procrastinate_jobs')")) and session.scalar(text("""SELECT EXISTS (SELECT 1 FROM procrastinate_jobs j WHERE j.status = 'doing'
            AND (j.args->>'run_id' IN (SELECT id FROM processing_runs WHERE record_id=:rid)
             OR j.args->>'preview_id' IN (SELECT id FROM record_previews WHERE record_id=:rid)
             OR j.args->>'insight_id' IN (SELECT id FROM capture_insights WHERE record_id=:rid)))"""), {"rid": record.id}):
            raise AppError("后台任务正在退出，请稍后重试。", "busy", 409)
    resource_ids = list(session.scalars(select(CaptureInput.resource_id).where(
        CaptureInput.record_id == record_id).distinct()))
    inputs = select(CaptureInput.id).where(CaptureInput.record_id == record_id)
    sources = select(Source.id).where(Source.record_id == record_id)
    keys = set(session.scalars(select(Attachment.storage_key).where(Attachment.record_id == record_id)))
    for preview in session.scalars(select(RecordPreview).where(RecordPreview.record_id == record_id)):
        keys.update(item["thumbnail_key"] for item in preview.items if item.get("thumbnail_key"))
    # 衍生音轨、采样帧和文档图片各有自己的命名规则，只登记该收藏独占的目录。
    root = get_settings().data_dir.resolve()
    derived = root / "derived"
    folders = [derived / record_id, derived / "previews" / record_id]
    for ident, storage_key in session.execute(select(Attachment.id, Attachment.storage_key).where(
        Attachment.record_id == record_id)):
        folders.append(derived / ident)
        if storage_key.startswith("uploads/"):
            folders.append(derived / Path(storage_key).stem)
    for prefix in ("platform", "audio"):
        folders.extend(derived.glob(f"{prefix}-{record_id}-v[0-9]*"))
    for folder in folders:
        if folder.is_dir() and not folder.is_symlink() and folder.resolve().is_relative_to(derived):
            keys.update(path.relative_to(root).as_posix() for path in folder.rglob("*")
                        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(folder))
    if session.get_bind().dialect.name == "postgresql":
        schema = session.scalar(text("SELECT current_schema()"))
        inspector = inspect(session.connection())
        for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            if inspector.has_table(table, schema=schema):
                session.execute(text(f"DELETE FROM {table} WHERE thread_id IN "
                                     "(SELECT id FROM processing_runs WHERE record_id=:rid)"), {"rid": record.id})
    for key in keys:
        session.merge(FileRemoval(storage_key=key))
    session.execute(update(WikiRevision).where(WikiRevision.run_id.in_(runs)).values(run_id=None))
    session.execute(update(ModelCall).where(ModelCall.run_id.in_(runs)).values(run_id=None, response=None))
    request_projection(session, "record", record.id, record.edit_version, reason="purged")
    for model, criterion in (
        (SourceVector, SourceVector.source_id.in_(sources)), (RecordSourceUse, RecordSourceUse.source_id.in_(sources)),
        (CapturePart, CapturePart.input_id.in_(inputs)), (Source, Source.record_id == record_id),
        (Relation, or_(Relation.record_id == record_id, Relation.target_id == record_id)),
    ):
        session.execute(delete(model).where(criterion))
    for model in (CaptureInsight, Analysis, RecordTopic, ReviewCard, RecordPreview, CaptureInput, Attachment, ProcessingRun):
        session.execute(delete(model).where(model.record_id == record_id))
    # 同一资源的其他收藏、已记录的回顾偏好均有独立生命周期。
    session.execute(delete(Resource).where(
        Resource.id.in_(resource_ids),
        ~select(CaptureInput.id).where(CaptureInput.resource_id == Resource.id).exists(),
        ~select(ResourceReviewState.resource_id).where(ResourceReviewState.resource_id == Resource.id).exists(),
        ~select(ReviewCard.id).where(ReviewCard.resource_id == Resource.id).exists(),
    ))
    session.delete(record)


def remove_files(session, limit):
    for row in session.scalars(select(FileRemoval).order_by(FileRemoval.storage_key)
                               .limit(limit).with_for_update(skip_locked=True)):
        try:
            storage_path(row.storage_key).unlink(missing_ok=True)
        except OSError:
            continue
        session.delete(row)
