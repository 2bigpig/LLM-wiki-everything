"""一次预算预留对应一次远程请求；测试、Embedding 和整理共用额度锁。"""

import time

from pydantic import ValidationError
from sqlalchemy import select

from wiki_app import db
from wiki_app.errors import AppError, RetryableModelError
from wiki_app.models import ModelCall, ModelConnection, ProcessingRun, Record

from . import budget, runtime
from .service import decrypt, revision_config


def execute(config, operation, reservation, callback, *, run_id=None, stage="", request_hash="", validate=None):
    with db.transaction() as session:
        budget.lock(session)
        current = budget.now()
        revision_config(session, config["revision_id"])
        if run_id:
            run = session.get(ProcessingRun, run_id)
            record = session.get(Record, run.record_id) if run else None
            if not run or not record or run.status == "cancelled" or record.archived or record.version != run.version:
                raise AppError("记录已修改或任务已停止。", "cancelled", 409)
            cached = session.scalar(select(ModelCall).where(ModelCall.run_id == run_id,
                ModelCall.request_hash == request_hash, ModelCall.status == "succeeded"))
            if cached:
                return cached.response
            if operation == "llm":
                unresolved = session.scalar(select(ModelCall.id).where(ModelCall.run_id == run_id,
                    ModelCall.request_hash == request_hash,
                    ModelCall.status.in_(("reserved", "unknown"))).limit(1))
                if unresolved:
                    raise AppError("上次模型请求结果未确认。核对厂商用量后，可使用重新分析再次发起。",
                        "model_request_uncertain", 409)
                from .scheduling import authorize

                authorize(session, run, stage)
        # 长资料的分组调用不按次数截断，每次远程请求仍需预留当天 Token 额度。
        allowed = budget.admit(session, reservation, current)
        if allowed:
            connection = session.get(ModelConnection, config["connection_id"])
            key = decrypt(connection.key_cipher)
            call = ModelCall(run_id=run_id, connection_id=connection.id, revision_id=config["revision_id"],
                operation=operation, stage=stage or operation, model=config["model"],
                request_hash=request_hash, charged_tokens=reservation, created_at=current)
            session.add(call)
            session.flush()
            call_id = call.id
    if not allowed:
        raise budget.DailyBudgetExceeded(budget.window(current)[2])
    start, result = time.monotonic(), None
    try:
        result = callback(key)
        if result.get("incomplete"):
            raise AppError("模型输出达到长度上限，已保留用量，请调整输出额度后重新分析。", "invalid_output", 502)
        output = validate(result) if validate else result.get("result")
    except Exception as exc:
        error = exc if isinstance(exc, AppError) else runtime.model_error(exc)
        invalid = isinstance(exc, (ValidationError, ValueError)) or error.code == "invalid_output"
        status = "unknown"
        if invalid:
            status = "invalid_output"
        elif isinstance(error, RetryableModelError):
            status = "retryable"
        elif getattr(exc, "status_code", None) in (400, 401, 403, 404, 413, 422):
            status = "rejected"
        finish(call_id, result, time.monotonic() - start, status)
        if isinstance(exc, (ValidationError, ValueError)):
            raise AppError("模型输出格式不符合要求，请检查该模型的 JSON 输出能力。", "model_error", 502) from None
        raise error from None
    finish(call_id, result, time.monotonic() - start, "succeeded", output)
    return output


def finish(identifier, result, elapsed, status, output=None):
    with db.transaction() as session:
        call = session.get(ModelCall, identifier)
        call.status, call.duration_seconds = status, elapsed
        if isinstance(output, dict):
            call.response = output
        usage = result.get("usage") if result else None
        if usage and all(isinstance(usage.get(k), int) and not isinstance(usage.get(k), bool)
                         and usage[k] >= 0 for k in ("input_tokens", "output_tokens")):
            call.input_tokens, call.output_tokens = usage["input_tokens"], usage["output_tokens"]
            call.charged_tokens = call.input_tokens + call.output_tokens
            total = usage.get("total_tokens")
            if isinstance(total, int) and not isinstance(total, bool):
                call.charged_tokens = max(call.charged_tokens, total)


def embed(config, texts):
    reservation = 0 if config["protocol"] == "bge" else sum(len(t.encode()) for t in texts)

    def request(key):
        vectors, usage = runtime.embedding(config, key, texts)
        if config["protocol"] == "bge":
            usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        return {"result": vectors, "usage": usage}

    return execute(config, "embedding", reservation, request)
