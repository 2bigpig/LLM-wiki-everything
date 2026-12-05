"""使用隔离 PostgreSQL 验证重复派发、停滞恢复和付费调用保护。"""

import asyncio
import sys

import httpx
import procrastinate
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from openai import LengthFinishReasonError
from openai.types.chat import ChatCompletion
from sqlalchemy import select, text
from test_model_management import add_model
from test_model_management import management as management

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import (
    AppError,
    ModelOutputTruncated,
    ModelRequestUncertain,
    RetryableModelError,
)
from wiki_app.models import ModelCall, ProcessingRun, Record
from wiki_app.modules.model_management import calls, service
from wiki_app.modules.processing import graph
from wiki_app.queue_lifecycle import claim_run, enqueue_once, recover_stalled_job
from wiki_app.queue_schema import upgrade_queue


def capture(client):
    record = client.post("/api/records", json={"content": "可复现的队列测试文章。"}).json()
    return client.get("/api/records/" + record["id"]).json()["runs"][0]["id"]


def test_orphan_recovery_and_inflight_deduplication(client):
    if db.engine.dialect.name != "postgresql":
        pytest.skip("需要隔离 PostgreSQL 队列")
    settings = get_settings()
    queue = procrastinate.App(connector=procrastinate.PsycopgConnector(conninfo=settings.postgres_dsn))

    @queue.task(queue="pipeline")
    def process(run_id):
        pass

    def enqueue(run_id):
        return enqueue_once(process, f"run:{run_id}", model=ProcessingRun,
            identifier=run_id, status="queued", argument="run_id")

    async def verify():
        async with queue.open_async():
            await queue.schema_manager.apply_schema_async()
            upgrade_queue(settings.postgres_dsn)
            run_id = capture(client)
            job_id = enqueue(run_id)
            assert job_id and enqueue(run_id) is None

            job = await queue.job_manager.fetch_job(["pipeline"], worker_id=None)
            assert job.id == job_id
            # Worker 已领取，但业务状态尚未改成 running，这个窗口也不能重复派发。
            assert enqueue(run_id) is None
            key = f"run:{run_id}"
            duplicate = await process.configure(lock=key, queueing_lock=key).defer_async(run_id=run_id)
            with db.transaction() as session:
                session.get(ProcessingRun, run_id).status = "running"
                session.add(ModelCall(run_id=run_id, stage="analyze:0", request_hash="a" * 64,
                    model="test-model", status="reserved", charged_tokens=91))

            with claim_run(run_id):
                recover_stalled_job(job, settings)
                with db.SessionLocal() as session:
                    assert session.get(ProcessingRun, run_id).status == "running"
            recover_stalled_job(job, settings)
            recover_stalled_job(job, settings)
            with db.SessionLocal() as session:
                assert session.get(ProcessingRun, run_id).status == "failed"
                jobs = dict(session.execute(text("""
                    SELECT id, status FROM procrastinate_jobs WHERE queueing_lock=:key
                """), {"key": key}).all())
                assert jobs == {job_id: "failed", duplicate: "cancelled"}
                assert session.scalar(select(ModelCall.charged_tokens)) == 91
                assert session.scalar(select(ModelCall.status)) == "unknown"

            other = capture(client)
            other_job = enqueue(other)
            picked = await queue.job_manager.fetch_job(["pipeline"], worker_id=None)
            assert picked.id == other_job
            recover_stalled_job(picked, settings)
            # 安全可恢复的停滞任务沿用已有队列 ID，而非新建队列项。
            assert (await queue.job_manager.fetch_job(["pipeline"], worker_id=None)).id == other_job

    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None) as runner:
        runner.run(verify())


def test_retry_limit_survives_repeated_execution_and_permanent_error_stops(client, monkeypatch):
    run_id = capture(client)
    limit = get_settings().worker_max_attempts
    requests = []

    def fail(*args, **kwargs):
        requests.append(1)
        raise RetryableModelError("模型限流。")

    monkeypatch.setattr(graph.llm, "complete", fail)
    saver = InMemorySaver()
    for index in range(limit):
        error = RetryableModelError if index < limit - 1 else AppError
        with pytest.raises(error) as failure:
            graph.execute_run(run_id, saver, queue_managed=True)
        assert isinstance(failure.value, RetryableModelError) == (index < limit - 1)
    graph.execute_run(run_id, saver, queue_managed=True)
    assert len(requests) == limit
    with db.SessionLocal() as session:
        run = session.get(ProcessingRun, run_id)
        assert run.status == "failed" and run.attempts == limit

    permanent = capture(client)
    monkeypatch.setattr(graph.llm, "complete", lambda *a, **k: (_ for _ in ()).throw(
        AppError("引用无效。", "invalid_evidence", 409)))
    with pytest.raises(AppError, match="引用无效"):
        graph.execute_run(permanent, saver, queue_managed=True)
    graph.execute_run(permanent, saver, queue_managed=True)
    with db.SessionLocal() as session:
        assert session.get(ProcessingRun, permanent).attempts == 1


def test_ambiguous_model_request_is_not_replayed(management):
    _, model, _ = add_model(management)
    management.put("/api/model-settings/bindings", json={"bindings": {"default": model["id"]}})
    run_id = capture(management)
    with db.transaction() as session:
        config = service.resolve_run(session, run_id, "analyze")

    def request(_):
        raise httpx.ReadTimeout("厂商请求结果未确认")

    options = {"run_id": run_id, "stage": "analyze:0", "request_hash": "f" * 64}
    with pytest.raises(ModelRequestUncertain):
        calls.execute(config, "llm", 40, request, **options)
    with pytest.raises(ModelRequestUncertain):
        calls.execute(config, "llm", 40, lambda _: pytest.fail("不应再次调用模型"), **options)

    with db.transaction() as session:
        run = session.get(ProcessingRun, run_id)
        record_id = run.record_id
        session.get(Record, record_id).status = "failed"
        run.status = "failed"
        run.error = ModelRequestUncertain.message

    path = f"/api/records/{record_id}"
    detail = management.get(path).json()
    assert detail["runs"][0]["error_code"] == ModelRequestUncertain.code
    assert management.post(path + "/retry").status_code == 409
    fresh = management.post(path + "/reanalyze")
    assert fresh.is_success
    assert fresh.json()["id"] != run_id
    with db.SessionLocal() as session:
        assert session.get(ProcessingRun, run_id).status == "failed"
        assert session.scalars(select(ModelCall.status)).all() == ["unknown"]


def test_truncated_provider_receipt_charges_actual_usage_once(management):
    _, model, _ = add_model(management)
    management.put("/api/model-settings/bindings", json={"bindings": {"default": model["id"]}})
    run_id = capture(management)
    with db.transaction() as session:
        config = service.resolve_run(session, run_id, "analyze")

    def request(_):
        raise LengthFinishReasonError(completion=ChatCompletion(
            id="chatcmpl-local-fixture", choices=[], created=0, model="local",
            object="chat.completion", usage={"prompt_tokens": 13, "completion_tokens": 7, "total_tokens": 20},
        ))

    with pytest.raises(ModelOutputTruncated):
        calls.execute(config, "llm", 91, request, run_id=run_id,
                      stage="analyze:0", request_hash="ab" * 32)
    with db.SessionLocal() as session:
        call = session.scalar(select(ModelCall))
        assert call.status == "truncated" and call.charged_tokens == 20
        assert call.receipt["provider_id"] == "chatcmpl-local-fixture"
        identifier = call.id
    calls.finish(identifier, {"usage": {"input_tokens": 95, "output_tokens": 0}}, 5, "succeeded")
    with db.SessionLocal() as session:
        call = session.get(ModelCall, identifier)
        assert call.status == "truncated" and call.charged_tokens == 20
