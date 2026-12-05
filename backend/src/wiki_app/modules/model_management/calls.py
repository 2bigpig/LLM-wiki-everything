"""一次预算预留对应一次远程请求；测试、Embedding 和整理共用额度锁。"""

import logging
import re
import time

from openai import LengthFinishReasonError
from pydantic import ValidationError
from sqlalchemy import select

from wiki_app import db
from wiki_app.errors import (
    AppError,
    ModelInvalidOutput,
    ModelOutputTruncated,
    ModelRequestUncertain,
    RetryableModelError,
)
from wiki_app.models import ModelCall, ModelConnection, ProcessingRun, Record

from . import budget, runtime
from .service import decrypt, revision_config

logger = logging.getLogger(__name__)


def execute(config, operation, reservation, callback, *, run_id=None, stage="", request_hash="", validate=None, repair=None):
    with db.transaction() as session:
        budget.lock(session)
        current = budget.now()
        revision_config(session, config["revision_id"])
        if repair:
            from wiki_app.modules.library.trash import authorize_repair

            authorize_repair(session, repair, current)
            prior = session.scalar(select(ModelCall).where(
                ModelCall.request_hash == request_hash, ModelCall.status.in_(("succeeded", "reserved", "unknown")),
            ).order_by(ModelCall.created_at.desc()).limit(1))
            if prior:
                if prior.status == "succeeded":
                    return prior.response
                raise ModelRequestUncertain()
            # 回收站复核没有 run_id。按同一复核代号保护未知回执。
            unresolved = session.scalar(select(ModelCall.id).where(
                ModelCall.stage == stage,
                ModelCall.status.in_(("reserved", "unknown"))).limit(1))
            if unresolved:
                raise ModelRequestUncertain()
        if run_id:
            run = session.get(ProcessingRun, run_id)
            if run is None:
                raise AppError("任务不存在。", "cancelled", 409)
            # 领取调用与停止/归档共享记录锁。已经预留的调用仍可完成并记账。
            record = session.scalar(select(Record).where(Record.id == run.record_id).with_for_update(key_share=True))
            session.refresh(run)
            if not run or not record or run.status in ("cancelled", "stopping") or record.archived or record.version != run.version:
                raise AppError("记录已修改或任务已停止。", "cancelled", 409)
            cached = session.scalar(select(ModelCall).where(ModelCall.run_id == run_id,
                ModelCall.request_hash == request_hash, ModelCall.status == "succeeded"))
            if cached:
                return cached.response
            if operation == "llm":
                # 程序升级可能改变提示词哈希。同一阶段仍不能悄悄重发未知请求。
                unresolved = session.scalar(select(ModelCall.id).where(ModelCall.run_id == run_id,
                    ModelCall.stage == stage,
                    ModelCall.status.in_(("reserved", "unknown"))).limit(1))
                if unresolved:
                    raise ModelRequestUncertain()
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
            raise ModelOutputTruncated()
        output = validate(result) if validate else result.get("result")
    except Exception as exc:
        if isinstance(exc, LengthFinishReasonError):
            result = runtime.truncated_completion(exc.completion)
            error = ModelOutputTruncated()
        else:
            error = exc if isinstance(exc, AppError) else runtime.model_error(exc)
        if result is not None and isinstance(exc, (ValidationError, ValueError)):
            error = ModelInvalidOutput("返回值不满足测试格式")
        invalid = error.code == "invalid_output"
        status = "unknown"
        if isinstance(error, ModelOutputTruncated):
            status = "truncated"
        elif invalid:
            status = "invalid_output"
        elif error.code == "model_refused":
            status = "refused"
        elif isinstance(error, RetryableModelError):
            status = "retryable"
        elif getattr(exc, "status_code", None) in (400, 401, 403, 404, 413, 422):
            status = "rejected"
        finish(call_id, result, time.monotonic() - start, status, reason=error.message)
        if status == "unknown" and run_id and operation == "llm":
            logger.warning("模型请求结果未确认 run_id=%s stage=%s error_type=%s",
                           run_id, stage, type(exc).__name__)
            raise ModelRequestUncertain() from None
        raise error from None
    finish(call_id, result, time.monotonic() - start, "succeeded", output)
    return output


def finish(identifier, result, elapsed, status, output=None, *, reason=None):
    """同一内部调用 ID 只结算一次；迟到的真实用量可补齐未知账目。"""
    usage = result.get("usage") if result else None
    known = bool(usage and all(isinstance(usage.get(k), int) and not isinstance(usage.get(k), bool)
                              and usage[k] >= 0 for k in ("input_tokens", "output_tokens")))
    provider_id = result.get("provider_id") if result else None
    with db.transaction() as session:
        budget.lock(session)
        call = session.get(ModelCall, identifier, with_for_update=True)
        settled = call.input_tokens is not None and call.output_tokens is not None
        confirmed = call.status == "unknown" and result is not None and status in ("succeeded", "truncated")
        if call.status != "reserved" and not confirmed and (settled or not known):
            return
        pending = call.status in ("reserved", "unknown")
        if not pending:
            status, elapsed = call.status, call.duration_seconds
        call.status, call.duration_seconds = status, elapsed
        receipt = dict(call.receipt or {})
        if isinstance(provider_id, str) and re.fullmatch(r"[\w.:-]{1,200}", provider_id):
            receipt["provider_id"] = provider_id
        if reason:
            receipt["reason"] = reason
        call.receipt = receipt or None
        if pending and isinstance(output, dict):
            call.response = output
        if known and not settled:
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
