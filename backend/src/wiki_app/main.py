"""HTTP 入口只负责交互和装配；长任务由独立 Worker 执行。"""

import logging
import time
from contextlib import asynccontextmanager
from hashlib import sha256
from uuid import uuid4

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.errors import AppError
from wiki_app.integrations.ego_monitor import EgoConnectionMonitor
from wiki_app.integrations.neo4j import close_driver
from wiki_app.logging_config import configure_logging
from wiki_app.models import ProcessingRun, Record, Relation, WikiPage
from wiki_app.modules.capture.router import router as capture_router
from wiki_app.modules.graph.router import router as graph_router
from wiki_app.modules.knowledge.router import router as wiki_router
from wiki_app.modules.library.router import router as library_router
from wiki_app.modules.library.service import get_record, latest_run, retry_record, stop_run
from wiki_app.modules.library.trash_router import router as trash_router
from wiki_app.modules.model_management import budget
from wiki_app.modules.model_management.router import router as models_router
from wiki_app.modules.model_management.schemas import BudgetApprovalInput
from wiki_app.modules.review.router import router as review_router
from wiki_app.modules.search.expansion import expand_search
from wiki_app.modules.search.service import identifier_query, retrieve
from wiki_app.presentation import run_out, unresolved_run
from wiki_app.schemas import RunRetry

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging("api")
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    logger.info("API 启动 data_dir=%s embeddings_enabled=%s",
                settings.data_dir.resolve(), settings.embeddings_enabled)
    discovery = settings.discovery
    monitor = EgoConnectionMonitor(discovery.ego_enabled, discovery.ego_check_interval_seconds)
    app.state.ego_connection = monitor
    monitor.start()
    try:
        yield
    finally:
        await monitor.close()
        close_driver()
        db.engine.dispose()


app = FastAPI(title="everything · 个人知识库", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def request_log(request: Request, call_next):
    """浏览器响应携带请求 ID，便于按 ID 查日志；不记录查询参数、正文或鉴权头。"""
    request_id, started = uuid4().hex, time.monotonic()
    request.state.request_id = request_id
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("HTTP 未处理异常 request_id=%s method=%s path=%s",
                         request_id, request.method, request.url.path)
        raise
    response.headers["X-Request-ID"] = request_id
    logger.info("HTTP request_id=%s method=%s path=%s status=%d elapsed=%.3fs",
                request_id, request.method, request.url.path, response.status_code,
                time.monotonic() - started)
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in get_settings().cors_origins.split(",")],
    allow_methods=["GET", "POST", "PUT", "PATCH"],
    allow_headers=["Content-Type", "Idempotency-Key"],
    expose_headers=["X-Request-ID"],
)


@app.exception_handler(AppError)
async def app_error(_request: Request, exc: AppError):
    return JSONResponse({"detail": exc.message, "code": exc.code}, status_code=exc.status)


@app.exception_handler(RequestValidationError)
async def validation_error(_request: Request, exc: RequestValidationError):
    """FastAPI 默认错误含原始 input，管理表单可能携带密钥，统一只回字段路径。"""
    fields = [".".join(map(str, e["loc"])) for e in exc.errors()]
    return JSONResponse({"detail": "参数校验失败：" + "、".join(fields), "code": "validation_error"}, status_code=422)


@app.exception_handler(SQLAlchemyError)
async def database_error(request: Request, exc: SQLAlchemyError):
    # SQLAlchemy 异常文本可能带 SQL 参数，仅记录类型和请求 ID，避免正文/凭据落盘。
    logger.error("数据库请求失败 request_id=%s error=%s",
                 getattr(request.state, "request_id", ""), type(exc).__name__)
    return JSONResponse(
        {"detail": "数据库暂不可用，请检查数据库服务与迁移状态。", "code": "database_error"},
        status_code=503,
    )


# 开发阶段直接访问；用户登录与 RBAC 后续统一接入，不再维护临时共享口令。
api = APIRouter(prefix="/api")
api.include_router(models_router)
api.include_router(trash_router)
api.include_router(library_router)
api.include_router(wiki_router)


@app.get("/healthz")
def health():
    with db.engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return {"status": "ok"}


@api.get("/overview")
def overview():
    with db.SessionLocal() as session:
        stats = {
            "records": session.scalar(
                select(func.count()).select_from(Record).where(Record.archived.is_(False))
            ),
            "pages": session.scalar(select(func.count()).select_from(WikiPage)),
            "relations": session.scalar(
                select(func.count()).select_from(Relation).where(Relation.feedback != "ignored",
                    Relation.record_id.in_(select(Record.id).where(Record.deleted_at.is_(None))),
                    Relation.target_id.in_(select(Record.id).where(Record.deleted_at.is_(None))))
            ),
            "pending": session.scalar(
                select(func.count())
                .select_from(ProcessingRun)
                .where(ProcessingRun.status.in_(("queued", "running", "waiting_schedule")))
            ),
        }
        # 复用侧栏已有状态检查；只有资料修订变化才通知图谱读取增量数据。
        def revisions(model):
            # 汇总全部修订时间，避免只取MAX漏掉并发事务中较早开始、较晚提交的更新。
            stamp = (func.extract("epoch", model.updated_at) if session.get_bind().dialect.name == "postgresql"
                     else func.julianday(model.updated_at))
            return tuple(session.execute(select(func.count(model.id), func.sum(stamp))).one())

        revision = (stats["records"], stats["pages"], stats["relations"], revisions(Record), revisions(WikiPage))
        return {**stats, "graph_revision": sha256(repr(revision).encode()).hexdigest()}


@api.get("/capabilities")
def capabilities():
    settings = get_settings()
    from wiki_app.modules.model_management.service import public_status

    with db.transaction() as session:
        status = public_status(session)
    return {
        "llm": status["llm"],
        "llm_model": status["llm_model"],
        "ocr": bool(settings.ocr_url),
        "asr": bool(settings.asr_url),
        "embeddings": status["embeddings"],
        "embedding_model": status["embedding_model"],
        "browser": settings.browser_enabled,
        "access_token_required": False,  # 兼容旧客户端字段；开发阶段没有临时口令。
        "max_upload_mb": settings.max_upload_mb,
        "max_media_minutes": settings.max_media_minutes,
        "daily_token_limit": settings.daily_token_limit,
        "platforms": ["普通网页正文", "直接输入", "本地文件"],
        "support_note": "平台链接需样本验证；图像默认仅 OCR，视频默认音轨转写与采样帧 OCR。",
    }


@api.get("/usage")
def usage():
    with db.SessionLocal() as session:
        return budget.view(session)


@api.get("/usage/status")
def budget_status():
    with db.SessionLocal() as session:
        return budget.status(session)


@api.get("/usage/activity")
def token_activity():
    with db.SessionLocal() as session:
        return budget.activity(session)


@api.post("/usage/approvals")
def approve_budget(data: BudgetApprovalInput):
    with db.transaction() as session:
        budget.approve(session, data)
    return usage()


@api.get("/runs")
def runs(limit: int = Query(default=100, ge=1, le=200)):
    with db.SessionLocal() as session:
        other = aliased(ProcessingRun)
        current = select(other.id).where(other.record_id == Record.id, other.version == Record.version
            ).order_by(other.created_at.desc(), other.id.desc()).limit(1).correlate(Record).scalar_subquery()
        rows = session.execute(
            select(ProcessingRun, Record, current.label("current_id"), unresolved_run())
            .join(Record).where(Record.deleted_at.is_(None))
            .order_by(ProcessingRun.created_at.desc())
            .limit(limit)
        )
        return {"items": [{**run_out(run, unresolved), "record_title": record.title, "archived": record.archived,
            "current_version": record.version, "superseded": run.id != current_id}
            for run, record, current_id, unresolved in rows]}


@api.post("/runs/{run_id}/retry")
def retry_run(run_id: str, data: RunRetry | None = None):
    with db.transaction() as session:
        run = session.get(ProcessingRun, run_id)
        if not run:
            raise AppError("任务不存在。", "not_found", 404)
        return run_out(retry_record(session, run.record_id, run_id=run_id,
                                    expected_update=data.updated_at if data else None))


@api.post("/runs/{run_id}/cancel")
def cancel_run(run_id: str):
    with db.transaction() as session:
        run = session.get(ProcessingRun, run_id)
        if not run:
            raise AppError("任务不存在。", "not_found", 404)
        record = get_record(session, run.record_id, lock=True)
        session.refresh(run)
        if (not record.archived and run.status in ("queued", "running", "waiting_schedule",
                "waiting_configuration", "budget_exceeded") and run == latest_run(session, record)):
            stop_run(run)
            record.status = run.status
        return run_out(run)


@api.get("/search")
def search(q: str = Query(min_length=1, max_length=300),
           graph_max_hops: int = Query(default=2, ge=0, le=2),
           limit: int | None = Query(default=None, ge=1)):
    warnings = []
    maximum = get_settings().search_api_limit
    limit = min(limit, maximum) if limit is not None else maximum
    items = retrieve(q, limit=limit, warnings=warnings)
    from wiki_app.modules.model_management.service import public_status

    with db.transaction() as session:
        enabled = public_status(session)["embeddings"]
    semantic = enabled and not warnings and not identifier_query(q)
    items, graph = expand_search(q, items, limit, graph_max_hops)
    if graph["status"] == "fallback":
        warnings.append("图谱证据暂不可用，已返回原搜索结果。")
    return {"items": items, "semantic": semantic, "warnings": warnings, "search_graph": graph}


api.include_router(capture_router)
api.include_router(graph_router)
api.include_router(review_router)
app.include_router(api)
