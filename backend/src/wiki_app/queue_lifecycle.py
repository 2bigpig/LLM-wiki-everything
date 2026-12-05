"""协调业务待办、PostgreSQL 队列和心跳恢复。"""

from contextlib import contextmanager

from sqlalchemy import select, text

from wiki_app import db
from wiki_app.errors import ModelRequestUncertain
from wiki_app.models import ModelCall, ProcessingRun, Record, now

# 事务级派发锁和会话级执行锁使用同一个稳定键，避免检查与入队分离。
_LOCK = "hashtextextended(:key, 406023)"


@contextmanager
def claim_run(run_id):
    if db.engine.dialect.name != "postgresql":
        yield
        return
    params = {"key": f"run:{run_id}"}
    with db.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.execute(text(f"SELECT pg_advisory_lock({_LOCK})"), params)
        try:
            yield
        finally:
            connection.execute(text(f"SELECT pg_advisory_unlock({_LOCK})"), params)


def _try_lock(session, key):
    return session.scalar(text(f"SELECT pg_try_advisory_xact_lock({_LOCK})"), {"key": key})


def enqueue_once(task, key, *, model, identifier, status, argument):
    """锁、业务状态检查和 Procrastinate 入队共享同一个 PostgreSQL 事务。"""
    with db.transaction() as session:
        if not _try_lock(session, key):
            return None
        target = session.get(model, identifier, with_for_update=True)
        if target is None or target.status != status:
            return None
        active = session.scalar(text("""
            SELECT EXISTS (
                SELECT 1 FROM procrastinate_jobs
                WHERE queueing_lock = :key AND status IN ('todo', 'doing')
            )
        """), {"key": key})
        if active:
            return None
        connection = session.connection().connection.driver_connection
        return task.configure(lock=key, queueing_lock=key, connection=connection).defer(**{argument: identifier})


def recover_stalled_job(job, settings):
    """复核停滞状态，未确认的付费请求留给用户处理，其余任务复用原队列项。"""
    key = job.queueing_lock or job.lock or f"queue-job:{job.id}"
    with db.transaction() as session:
        if not _try_lock(session, key):
            return
        stalled = session.execute(text("""
            SELECT j.abort_requested, j.attempts
            FROM procrastinate_jobs j LEFT JOIN procrastinate_workers w ON w.id = j.worker_id
            WHERE j.id = :id AND j.status = 'doing'
              AND (w.last_heartbeat IS NULL OR
                   w.last_heartbeat < now() - make_interval(secs => :heartbeat))
            FOR UPDATE OF j
        """), {"id": job.id, "heartbeat": settings.worker_stalled_seconds}).mappings().one_or_none()
        if stalled is None:
            return
        stop = stalled["abort_requested"] or stalled["attempts"] + 1 >= settings.worker_max_attempts
        if key.startswith("run:"):
            run_id = key.removeprefix("run:")
            run = session.get(ProcessingRun, run_id)
            record = session.get(Record, run.record_id, with_for_update=True) if run else None
            if run is not None:
                session.refresh(run, with_for_update=True)
                # 心跳过期且执行锁已释放，发送过的请求只标记待核对，保留额度与调用 ID。
                unresolved = list(session.scalars(select(ModelCall).where(ModelCall.run_id == run.id,
                    ModelCall.operation == "llm", ModelCall.status.in_(("reserved", "unknown"))).with_for_update()))
                for call in unresolved:
                    if call.status == "reserved":
                        call.status = "unknown"
                        call.receipt = {"reason": "工作者失联，未收到厂商回执。"}
            if run and run.status == "stopping":
                run.status, run.finished_at = "cancelled", now()
                if record and not record.archived and run.version == record.version:
                    record.status = "cancelled"
            active = bool(run and record and not record.archived and run.version == record.version
                          and run.status in ("queued", "running"))
            if active:
                stop = stop or bool(unresolved) or run.attempts >= settings.worker_max_attempts
                if stop:
                    run.status = record.status = "failed"
                    run.finished_at, run.scheduled_for = now(), None
                    run.error = (
                        ModelRequestUncertain.message if unresolved
                        else "后台任务中断或自动恢复次数已达上限，请手动继续处理。"
                    )
                else:
                    # 仍然使用同一 run_id 和检查点号，恢复也服从正常时段与预算门禁。
                    run.status = record.status = "queued"
            stop = stop or not active
        if stop:
            # 显式使用当前 schema 的队列状态类型，避免隔离队列与 public 的重载歧义。
            session.execute(text("SELECT procrastinate_finish_job_v1("
                                 "CAST(:id AS bigint), CAST('failed' AS procrastinate_job_status), false)"),
                            {"id": job.id})
            if job.queueing_lock:
                session.execute(text("""
                    SELECT procrastinate_cancel_job_v1(id, false, false)
                    FROM procrastinate_jobs WHERE queueing_lock = :key AND status = 'todo'
                """), {"key": job.queueing_lock})
            return
        session.execute(text("SELECT procrastinate_retry_job_v2(:id, :at, NULL, NULL, NULL)"),
            {"id": job.id, "at": now()})
