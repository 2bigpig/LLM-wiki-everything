"""统一连接和事务边界；SQLite 仅用于无需外部服务的业务测试。"""

from collections.abc import Generator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from wiki_app.config import get_settings


class Base(DeclarativeBase):
    pass


def build_engine(url: str):
    # 保留 SQL 结构用于排错，但避免异常堆栈把资料正文等绑定参数写入日志。
    kwargs = {"pool_pre_ping": True, "hide_parameters": True}
    if url.startswith("sqlite"):
        kwargs.update(connect_args={"check_same_thread": False})
        if ":memory:" in url:
            kwargs["poolclass"] = StaticPool
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

    return engine


engine = build_engine(get_settings().database_url)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


@contextmanager
def transaction() -> Generator[Session, None, None]:
    """成功提交，失败整体回滚，业务函数不得吞掉事务错误。"""
    with SessionLocal.begin() as session:
        yield session


@contextmanager
def read_snapshot() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        if session.get_bind().dialect.name == "postgresql":
            session.connection(execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True})
        else:
            session.connection().exec_driver_sql("BEGIN")
        yield session


def get_session() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session


def prepare_runtime_schema(engine):
    """开发期幂等补齐当前字段，保留全部数据，不新增版本迁移或迁移记录。"""
    from sqlalchemy import inspect, text
    from sqlalchemy.schema import CreateColumn

    from wiki_app.models import (
        CaptureInsight,
        CapturePart,
        FileRemoval,
        GraphProjectionEvent,
        ModelCall,
        ModelPreferences,
        ProcessingRun,
        Record,
        RecordPreview,
        RecordSourceUse,
        RecordTopic,
        TokenBudgetAlert,
        TokenBudgetApproval,
        WikiPage,
        WikiPageIndex,
        WikiParagraphDependency,
        WikiParagraphIndex,
        WikiParagraphLink,
        WikiRepair,
        WikiRevision,
    )
    from wiki_app.modules.knowledge.topics import WIKI_TOPIC_TABLES

    targets = {ModelPreferences: ("llm_schedule",), ProcessingRun: ("llm_admitted_at", "scheduled_for", "original_version"),
               CaptureInsight: ("llm_admitted_at", "scheduled_for"), RecordPreview: ("generation_revision",),
               ModelCall: ("receipt",), RecordTopic: ("active",), WikiPage: ("sections",), WikiRevision: ("sections",),
               GraphProjectionEvent: ("status", "claim_token", "scheduled_for"),
               Record: ("edit_version", "private_notes", "knowledge_changes", "source_edit", "deleted_at", "previously_archived")}
    with engine.begin() as connection:
        # 多个准备入口同时启动时序列化 DDL；SQLite 只用于隔离业务测试。
        if connection.dialect.name == "postgresql":
            connection.exec_driver_sql("SELECT pg_advisory_xact_lock(81020261121)")
        namespace = connection.scalar(text("SELECT current_schema()")) if connection.dialect.name == "postgresql" else None
        # PostgreSQL search_path 会回退 public；必须在当前schema显式检查/建表，避免测试或租户串库。
        for model in (RecordPreview, TokenBudgetApproval, TokenBudgetAlert, CapturePart, RecordSourceUse, WikiRepair,
                      FileRemoval, GraphProjectionEvent, WikiPageIndex, WikiParagraphIndex, WikiParagraphDependency,
                      WikiParagraphLink, *WIKI_TOPIC_TABLES):
            if not inspect(connection).has_table(model.__tablename__, schema=namespace):
                if namespace:
                    connection = connection.execution_options(schema_translate_map={None: namespace})
                model.__table__.create(connection, checkfirst=False)
                if namespace:
                    connection = connection.execution_options(schema_translate_map=None)
        for model, names in targets.items():
            table = model.__table__
            columns = {c["name"] for c in inspect(connection).get_columns(table.name, schema=namespace)}
            for name in names:
                if name not in columns:
                    column = str(CreateColumn(table.c[name]).compile(dialect=connection.dialect))
                    connection.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN {column}')
                    if model is GraphProjectionEvent and name == "status":
                        connection.exec_driver_sql("UPDATE graph_projection_events SET status = 'pending' WHERE status IS NULL")
                    if model is Record and name == "edit_version":
                        # 已有客户端持有旧读取版本，首次安装以同一数字初始化并发版本。
                        connection.exec_driver_sql("UPDATE records SET edit_version = version")
