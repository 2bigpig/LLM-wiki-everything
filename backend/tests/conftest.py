"""提供TEST_DATABASE_URL时回归使用随机PostgreSQL schema，不触碰用户业务表。"""

import os
from uuid import uuid4

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from wiki_app import db, models  # noqa: F401
from wiki_app.config import ROOT, get_settings
from wiki_app.main import app


@pytest.fixture(autouse=True)
def configure(monkeypatch, tmp_path):
    """独立 YAML 隔离用户密钥、数据目录和服务开关。"""
    path = tmp_path / "config.yaml"
    raw = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    raw["paths"].update(data_dir=str(tmp_path), log_dir=str(tmp_path / "logs"))
    raw["models"]["embeddings_enabled"] = False
    raw["llm"]["llm_model"] = ""
    # 只有显式提供独立 Neo4j 的集成用例才会启用图谱投影。
    raw["neo4j"].update(enabled=False, projection_mode="disabled", read_mode="postgres")
    # 普通回归不能弹出用户Edge授权；授权连接在专门用例中显式注入。
    raw.setdefault("discovery", {})["ego_enabled"] = False
    monkeypatch.setenv("WIKI_CONFIG_FILE", str(path))
    monkeypatch.setenv("WIKI_RUNTIME", "host")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("API_TOKEN", "")
    monkeypatch.setenv("MODEL_CREDENTIAL_KEY", "")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test-only")

    def update(**sections):
        for section, values in sections.items():
            raw[section].update(values)
        path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
        get_settings.cache_clear()
        return path

    update()
    yield update
    get_settings.cache_clear()


@pytest.fixture
def environment(monkeypatch, tmp_path, configure):
    target = os.environ.get("TEST_DATABASE_URL")
    admin, schema = None, None
    if target:
        admin = db.build_engine(target)
        schema = "wiki_unit_" + uuid4().hex
        with admin.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        parsed = make_url(target)
        url = parsed.update_query_dict({"options": f"-csearch_path={schema},public"})
        configure(database={"db_host": parsed.host, "db_port": parsed.port or 5432,
            "db_user": parsed.username, "db_name": parsed.database, "db_options": f"-csearch_path={schema},public"})
        monkeypatch.setenv("POSTGRES_PASSWORD", parsed.password or "")
        get_settings.cache_clear()
        engine = db.build_engine(url.render_as_string(hide_password=False))
        with engine.begin() as connection:
            # 显式schema防止create_all把public中同名表误认为隔离表。
            db.Base.metadata.create_all(connection.execution_options(schema_translate_map={None: schema}))
    else:
        engine = db.build_engine("sqlite+pysqlite:///:memory:")
        db.Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(engine, expire_on_commit=False))
    yield tmp_path
    engine.dispose()
    if admin:
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
    get_settings.cache_clear()


@pytest.fixture
def client(environment):
    with TestClient(app) as client:
        yield client
