"""持久化队列负责调度；LangGraph 负责流程恢复，执行记录兼作可靠待办。"""

import asyncio
import logging
import signal
import sys
import time

import procrastinate
from langgraph.checkpoint.postgres import PostgresSaver
from procrastinate.worker import Worker
from sqlalchemy import select, text

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import RetryableModelError
from wiki_app.logging_config import configure_logging
from wiki_app.models import CaptureInsight, EmbeddingSpace, ProcessingRun, Record, RecordPreview
from wiki_app.modules.processing.graph import execute_run
from wiki_app.queue_lifecycle import claim_run, enqueue_once, recover_stalled_job

logger = logging.getLogger("wiki_app.worker")
app = procrastinate.App(
    connector=procrastinate.PsycopgConnector(conninfo=get_settings().postgres_dsn)
)


@app.task(queue="pipeline", retry=procrastinate.RetryStrategy(
    max_attempts=get_settings().worker_max_attempts,
    wait=get_settings().worker_retry_wait_seconds, linear_wait=get_settings().worker_retry_wait_seconds,
    retry_exceptions=(RetryableModelError,),
))
def process_run(run_id: str):
    """相同执行加锁；业务提交后、检查点前退出也不会重复写结果。"""
    with claim_run(run_id), PostgresSaver.from_conn_string(get_settings().postgres_dsn) as saver:
        execute_run(run_id, saver, queue_managed=True)


@app.task(queue="pipeline", retry=procrastinate.RetryStrategy(
    max_attempts=get_settings().worker_max_attempts, wait=get_settings().worker_retry_wait_seconds
))
def process_insight(insight_id: str):
    """与正常整理共用 Worker；独立任务和状态确保解释失败不影响保存。"""
    from wiki_app.modules.review.insights import generate_insight

    generate_insight(insight_id)


@app.task(queue="pipeline")
def rebuild_space(space_id: str):
    """向量重建继续使用现有 Worker；失败状态由空间持久化，用户可恢复。"""
    from wiki_app.modules.model_management.vectors import rebuild

    rebuild(space_id)


@app.task(queue="pipeline")
def prepare_preview(preview_id: str):
    """预览复用现有消费者，不调用模型，也不参与 LLM 时段判断。"""
    from wiki_app.modules.library.previews import generate

    generate(preview_id)


@app.task(queue="pipeline")
def repair_page(page_id: str):
    from wiki_app.modules.library.trash import repair

    repair(page_id)


async def dispatch():
    settings = get_settings()
    last_review_check = float("-inf")
    while True:
        try:
            # 按心跳判断停滞，不能因音视频耗时长而误重试仍在执行的任务。
            stalled = await app.job_manager.get_stalled_jobs(
                queue="pipeline", seconds_since_heartbeat=settings.worker_stalled_seconds
            )
            for job in stalled:
                try:
                    recover_stalled_job(job, settings)
                except Exception:
                    logger.exception("恢复队列任务失败 job_id=%s，继续派发其他任务", job.id)
            await app.job_manager.prune_stalled_workers(
                seconds_since_heartbeat=settings.worker_stalled_seconds)
            from wiki_app.modules.model_management.scheduling import tick

            # 待办只在允许时放回正常队列，等待时不占消费者或消耗重试。
            tick()
            from wiki_app.models import WikiRepair
            from wiki_app.modules.library.trash import pending_repairs, remove_files

            with db.transaction() as session:
                page_ids = pending_repairs(session, settings.dispatch_batch_size)
                remove_files(session, settings.dispatch_batch_size)
            for page_id in page_ids:
                try:
                    enqueue_once(repair_page, f"wiki-repair:{page_id}", model=WikiRepair,
                                 identifier=page_id, status="queued", argument="page_id")
                except procrastinate.exceptions.AlreadyEnqueued:
                    pass
            from wiki_app.modules.library.previews import pending as pending_previews

            for preview_id in pending_previews():
                try:
                    enqueue_once(prepare_preview, f"preview:{preview_id}", model=RecordPreview,
                        identifier=preview_id, status="pending", argument="preview_id")
                except procrastinate.exceptions.AlreadyEnqueued:
                    pass
            with db.SessionLocal() as session:
                pending = list(
                    session.scalars(
                        select(ProcessingRun.id)
                        .where(
                            ProcessingRun.status == "queued",
                            text("""NOT EXISTS (SELECT 1 FROM procrastinate_jobs
                                WHERE queueing_lock = 'run:' || processing_runs.id
                                  AND status IN ('todo', 'doing'))"""),
                        )
                        .order_by(ProcessingRun.created_at)
                        .limit(settings.dispatch_batch_size)
                    )
                )
            for run_id in pending:
                try:
                    enqueue_once(process_run, f"run:{run_id}", model=ProcessingRun,
                        identifier=run_id, status="queued", argument="run_id")
                except procrastinate.exceptions.AlreadyEnqueued:
                    pass
            with db.SessionLocal() as session:
                spaces = list(session.scalars(select(EmbeddingSpace.id).where(
                    EmbeddingSpace.status == "building")))
            for space_id in spaces:
                try:
                    enqueue_once(rebuild_space, f"space:{space_id}", model=EmbeddingSpace,
                        identifier=space_id, status="building", argument="space_id")
                except procrastinate.exceptions.AlreadyEnqueued:
                    pass
            if settings.review_insights_enabled:
                from wiki_app.modules.review.insights import prepare_insight

                with db.SessionLocal() as session:
                    missing = list(session.scalars(select(ProcessingRun.id).join(Record).where(
                        ProcessingRun.status == "completed", ProcessingRun.version == Record.version,
                        Record.archived.is_(False), ~select(CaptureInsight.id).where(
                            CaptureInsight.run_id == ProcessingRun.id).exists()
                    ).limit(settings.dispatch_batch_size)))
                for run_id in missing:
                    prepare_insight(run_id)
                with db.SessionLocal() as session:
                    insights = list(session.scalars(select(CaptureInsight.id).where(
                        CaptureInsight.status == "pending").limit(settings.dispatch_batch_size)))
                for identifier in insights:
                    try:
                        enqueue_once(process_insight, f"insight:{identifier}", model=CaptureInsight,
                            identifier=identifier, status="pending", argument="insight_id")
                    except procrastinate.exceptions.AlreadyEnqueued:
                        pass
            if time.monotonic() - last_review_check >= settings.review_check_interval_seconds:
                from wiki_app.modules.review.service import generate_daily

                generate_daily()
                last_review_check = time.monotonic()
        except Exception:
            logger.exception("队列派发失败，待办仍保存在数据库，将再次尝试")
        await asyncio.sleep(settings.dispatch_interval_seconds)


async def serve():
    settings = get_settings()
    async with app.open_async():
        app.perform_import_paths()
        consumer = Worker(
            app, queues=["pipeline"], concurrency=settings.worker_concurrency,
            install_signal_handlers=False, shutdown_graceful_timeout=settings.worker_shutdown_seconds,
            update_heartbeat_interval=settings.worker_heartbeat_seconds,
            stalled_worker_timeout=settings.worker_stalled_seconds,
        )
        loop = asyncio.get_running_loop()
        # Windows 的事件循环不支持 add_signal_handler；转到事件循环调用公开 stop()，
        # 让消费者先停止领任务，再等待进行中的任务，而非直接取消所有协程。
        handled = (signal.SIGINT, signal.SIGTERM) + ((signal.SIGBREAK,) if sys.platform == "win32" else ())
        previous = {
            sig: signal.signal(sig, lambda *_: loop.call_soon_threadsafe(consumer.stop))
            for sig in handled
        }
        dispatcher = asyncio.create_task(dispatch())
        # 连接与信号处理就绪后才报告启动，避免调用方在连接期间发 Ctrl+C。
        logger.info("Worker 启动 queue=pipeline concurrency=%d data_dir=%s",
                    settings.worker_concurrency, settings.data_dir.resolve())
        try:
            await consumer.run()
        finally:
            dispatcher.cancel()
            await asyncio.gather(dispatcher, return_exceptions=True)
            for sig, handler in previous.items():
                signal.signal(sig, handler)


def main():
    """以可导入模块启动，保持队列中的任务函数名稳定，并初始化本地日志。"""
    configure_logging("worker")
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        asyncio.run(serve())
        logger.info("Worker 已停止，队列连接已关闭")
    except KeyboardInterrupt:
        logger.info("Worker 已收到停止信号")
    except Exception:
        logger.exception("Worker 退出异常，请检查数据库、队列迁移和上述错误")
        raise


if __name__ == "__main__":
    main()
