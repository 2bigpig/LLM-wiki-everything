"""P0 Wiki API probe. Point PYTHONPATH at the backend/src of either revision.

Run with the backend's Python environment and TEST_DATABASE_URL set to a
PostgreSQL database with pgvector installed and permission to create schemas.
Use the same checkout-independent script, flags, database and machine for both
revisions. The probe uses in-process FastAPI HTTP requests without compression.
"""

import argparse
import json
import logging
import os
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from importlib import import_module
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import UUID, uuid4

import yaml
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.orm import sessionmaker

TIERS = (100, 1_000, 10_000)
LIMIT = 24
PAGE_CASES = tuple(range(8))
READER_CASES = tuple(range(6))
WARM_CYCLES = 2
STAMP = datetime(2026, 1, 1, tzinfo=timezone.utc)


def fixture_id(kind, number):
    return str(UUID(int=(kind << 64) + number))


def title(number):
    # 单词标题在旧子串查询和新全文查询中都只命中同一页。
    suffix = "".join(chr(ord("a") + number // place % 26) for place in (26**2, 26, 1))
    return f"WikiEntry{suffix}"


def passages(number):
    return tuple(f"BenchPassage{number:05d}Part{part}" for part in range(2))


def inactive_sources(number):
    # 0: 全有效，1: 归档，2: 旧版本，3: 归档加删除。
    return ((), (1,), (1,), (0, 1))[(number // 2) % 4]


def seed(engine, size, models, sync_page_index, *, topics=False, reader=False):
    with sessionmaker(engine).begin() as session:
        if topics:
            session.execute(insert(models.Topic), [{"id": fixture_id(4, 0), "name": "RAG", "name_key": "rag"}])
        for start in range(0, size, 200):
            records, sources, pages = [], [], []
            resources, inputs, memberships = [], [], []
            for number in range(start, min(start + 200, size)):
                stamp = STAMP + timedelta(seconds=number)
                inactive = inactive_sources(number)
                mode = (number // 2) % 4
                sections, source_ids = [], []
                for part, marker in enumerate(passages(number)):
                    record_id = fixture_id(2, 2 * number + part)
                    source_id = fixture_id(3, 2 * number + part)
                    records.append(dict(id=record_id, kind="text", title=f"Evidence {number}/{part}",
                                        archived=part in inactive and mode in (1, 3),
                                        deleted_at=stamp if mode == 3 and part == 1 else None,
                                        version=2 if mode == 2 and part == 1 else 1,
                                        created_at=stamp, updated_at=stamp))
                    input_id = None
                    if topics and part == 0:
                        resource_id = fixture_id(5, number)
                        input_id = fixture_id(6, number)
                        resources.append(dict(id=resource_id, identity=resource_id, kind="text", label="Evidence"))
                        inputs.append(dict(id=input_id, record_id=record_id, resource_id=resource_id,
                                           version=1, origin="text", kind="text", label="Evidence"))
                        memberships.append(dict(record_id=record_id, version=1, topic_id=fixture_id(4, 0)))
                    sources.append(dict(id=source_id, record_id=record_id, input_id=input_id, version=1, origin="text",
                                        ordinal=0, text="Original evidence. " * 64, method="text"))
                    source_ids.append(source_id)
                    content = marker + "." + " Benchmark paragraph text." * (160 if number % 2 else 4)
                    if reader and number in READER_CASES and part == 0:
                        content += f"\n\n[Related entry](/wiki/{fixture_id(1, number ^ 1)})"
                    sections.append(dict(heading=f"Section {part + 1}", source_ids=[source_id], content=content))
                pages.append(dict(id=fixture_id(1, number), title=title(number), title_key=title(number).casefold(),
                                  sections=sections, source_ids=source_ids, updated_at=stamp,
                                  version=2 if reader and number in READER_CASES else 1,
                                  generated="\n\n".join(section["content"] for section in sections),
                                  personal="Benchmark note."))
            session.execute(insert(models.Record), records)
            if topics:
                session.execute(insert(models.Resource), resources)
                session.execute(insert(models.CaptureInput), inputs)
                session.execute(insert(models.RecordTopic), memberships)
            session.execute(insert(models.Source), sources)
            if sync_page_index:
                for values in pages:
                    page = models.WikiPage(**values)
                    session.add(page)
                    sync_page_index(session, page)
            else:
                session.execute(insert(models.WikiPage), pages)
            if reader and start == 0:
                revisions = []
                for number in READER_CASES:
                    page = pages[number]
                    historical = f"Historical passage.\n\n[Related entry](/wiki/{fixture_id(1, number ^ 1)})"
                    revisions.append(dict(page_id=page["id"], version=1, actor="system", change_note="Reader fixture",
                                          personal="Historical note.", generated=historical,
                                          source_ids=page["source_ids"][:1],
                                          sections=[{**page["sections"][0], "content": historical}]))
                    revisions.append(dict(page_id=page["id"], actor="system", change_note="Reader fixture",
                                          **{key: page[key] for key in ("version", "personal", "generated",
                                                                       "source_ids", "sections")}))
                session.execute(insert(models.WikiRevision), revisions)


def scoped_url(target, search_path):
    return target.update_query_dict({"options": f"-csearch_path={search_path}", "connect_timeout": "5"})


@contextmanager
def isolated_engine(target, schema, metadata):
    # 搜索路径不向业务 schema 回退。仅建表时临时加入 vector 类型所在的 schema。
    if any(table.schema is not None for table in metadata.tables.values()):
        raise RuntimeError("The probe requires models without explicitly named schemas.")
    admin = create_engine(scoped_url(target, "pg_catalog,pg_temp"), hide_parameters=True)
    engine = create_engine(scoped_url(target, f"{schema},pg_temp"), hide_parameters=True, pool_pre_ping=True)
    created = False
    try:
        with admin.begin() as connection:
            vector_schema = connection.scalar(text(
                "SELECT n.nspname FROM pg_catalog.pg_extension e "
                "JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'vector'"
            ))
            if not vector_schema:
                raise RuntimeError("The test database must already have pgvector installed.")
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        created = True
        with engine.begin() as connection:
            if connection.scalar(text("SELECT current_schema()")) != schema:
                raise RuntimeError("Could not establish the isolated SQL search path.")
            quote = engine.dialect.identifier_preparer.quote_identifier
            connection.execute(text("SELECT pg_catalog.set_config('search_path', :path, true)"),
                               {"path": f"{quote(schema)},{quote(vector_schema)},pg_temp"})
            metadata.create_all(connection.execution_options(schema_translate_map={None: schema}), checkfirst=False)
        yield engine
    finally:
        engine.dispose()
        try:
            if created:
                with admin.begin() as connection:
                    connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        finally:
            admin.dispose()


def configure_app(target, schema, temp_dir):
    from wiki_app.config import ROOT, SECRET_KEYS, read_public

    # 只读所选版本的公共配置。临时目录没有应用的 .env。
    raw = read_public(ROOT / "config.yaml").model_dump(mode="json")
    raw["database"].update(db_host=target.host, db_port=target.port or 5432,
                           db_user=target.username, db_name=target.database,
                           db_options=f"-csearch_path={schema},pg_temp")
    raw["paths"].update(data_dir=str(temp_dir), log_dir=str(temp_dir / "logs"))
    raw["models"]["embeddings_enabled"] = False
    raw["llm"]["llm_model"] = ""
    raw["discovery"]["ego_enabled"] = False
    raw["logging"]["log_level"] = "WARNING"
    raw["search"]["wiki_list_limit"] = LIMIT
    config_file = temp_dir / "config.yaml"
    config_file.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    os.environ.update({key: "" for key in SECRET_KEYS})
    os.environ.update(WIKI_CONFIG_FILE=str(config_file), WIKI_RUNTIME="host")


def index_hook(mode):
    if mode == "off":
        return None
    name = "wiki_app.modules.knowledge.discovery"
    try:
        hook = getattr(import_module(name), "sync_page_index", None)
    except ModuleNotFoundError as exc:
        if exc.name != name:
            raise
        hook = None
    if mode == "on" and hook is None:
        raise RuntimeError("This checkout does not provide discovery.sync_page_index.")
    return hook


def measure(client, engine, size, samples, *, extended=False):
    recent_ids = [fixture_id(1, n) for n in range(size - 1, size - LIMIT - 1, -1)]
    readable_count = sum(len(inactive_sources(n)) < 2 for n in range(size))
    names = ("list", "title_search", "detail", "export")
    if extended:
        names += ("body_search", "topic_home", "citation_api")
    results = {name: [] for name in names}
    statements = 0

    def count_sql(*_):
        nonlocal statements
        statements += 1

    event.listen(engine, "before_cursor_execute", count_sql)
    try:
        for i in range(WARM_CYCLES * len(PAGE_CASES) + samples):
            number = PAGE_CASES[i % len(PAGE_CASES)]
            page_id = fixture_id(1, number)
            path = f"/api/wiki/{page_id}"
            operations = (
                ("list", "/api/wiki", {"limit": LIMIT}),
                ("title_search", "/api/wiki", {"q": title(number), "limit": LIMIT}),
                ("detail", path, {}),
                ("export", f"{path}/export", {}),
            )
            if extended:
                citation_page = number % 6
                citation = fixture_id(3, 2 * citation_page)
                operations += (
                    ("body_search", "/api/wiki", {"q": passages(number)[0], "limit": LIMIT}),
                    ("topic_home", "/api/wiki/topics", {}),
                    ("citation_api", f"/api/wiki/{fixture_id(1, citation_page)}/citations/{citation}", {}),
                )
            for operation, url, params in operations:
                statements = 0
                started = perf_counter()
                response = client.get(url, params=params, headers={"Accept-Encoding": "identity"})
                payload = response.content
                elapsed_ms = (perf_counter() - started) * 1_000
                sql = statements
                if response.status_code != 200:
                    raise RuntimeError(f"{operation} returned HTTP {response.status_code}.")
                if operation in ("list", "title_search", "body_search"):
                    expected = recent_ids if operation == "list" else [page_id]
                    if operation == "body_search" and 0 in inactive_sources(number):
                        expected = []
                    items = response.json()["items"]
                    if [item["id"] for item in items] != expected:
                        raise RuntimeError(f"{operation} returned a different result window "
                                           f"for {title(number)} ({len(items)} rows, expected {len(expected)}).")
                    if operation == "body_search" and items and not items[0]["match"]["section_id"]:
                        raise RuntimeError("Body search did not return a section link.")
                elif operation == "topic_home":
                    groups = response.json()
                    if (groups["readable_page_count"] != readable_count or len(groups["items"]) != 1
                        or groups["items"][0]["page_count"] != readable_count
                        or groups["unclassified"]["page_count"]):
                        raise RuntimeError("Topic home returned incorrect membership counts.")
                elif operation == "citation_api":
                    if response.json()["text"] != "Original evidence. " * 64:
                        raise RuntimeError("Citation returned the wrong original evidence.")
                else:
                    if operation == "detail" and response.json()["id"] != page_id:
                        raise RuntimeError("Detail returned the wrong page.")
                    if operation == "export" and not (
                        response.headers.get("content-type", "").startswith("text/markdown")
                        and payload.startswith(f"# {title(number)}\n".encode())
                    ):
                        raise RuntimeError("Export returned the wrong page or media type.")
                    for part, marker in enumerate(passages(number)):
                        if (marker.encode() in payload) != (part not in inactive_sources(number)):
                            raise RuntimeError(f"{operation} returned the wrong body for {title(number)}.")
                if i >= WARM_CYCLES * len(PAGE_CASES):
                    results[operation].append((elapsed_ms, sql, len(payload)))
    finally:
        event.remove(engine, "before_cursor_execute", count_sql)
    return results


def measure_reader(client, engine, samples):
    results = {operation: [] for operation in ("history_list", "history", "save_note",
                                              "restore_preview", "restore_apply", "related")}
    versions = [2] * len(READER_CASES)
    targets = [1] * len(READER_CASES)
    statements = 0
    warmups = WARM_CYCLES * len(versions)

    def count_sql(*_):
        nonlocal statements
        statements += 1

    def request(operation, method, path, **kwargs):
        nonlocal statements
        statements = 0
        started = perf_counter()
        response = client.request(method, path, headers={"Accept-Encoding": "identity"}, **kwargs)
        payload = response.content
        elapsed_ms = (perf_counter() - started) * 1_000
        if response.status_code != 200:
            raise RuntimeError(f"{operation} returned HTTP {response.status_code}.")
        if i >= warmups:
            results[operation].append((elapsed_ms, statements, len(payload)))
        return response.json()

    event.listen(engine, "before_cursor_execute", count_sql)
    try:
        for i in range(warmups + samples):
            number = READER_CASES[i % len(versions)]
            page_id = fixture_id(1, number)
            path = f"/api/wiki/{page_id}"
            target = targets[number]
            summaries = request("history_list", "GET", f"{path}/revisions")["items"]
            if not summaries or summaries[0]["version"] != versions[number]:
                raise RuntimeError("History list omitted the latest revision.")
            history = request("history", "GET", f"{path}/revisions/{target}")
            if history["version"] != target or not history["generated"]:
                raise RuntimeError("History returned the wrong revision.")
            personal = f"Benchmark note {i}."
            saved = request("save_note", "PUT", path, json={"version": versions[number], "personal": personal})
            if saved["version"] != versions[number] + 1 or saved["personal"] != personal:
                raise RuntimeError("Note save returned the wrong revision or note.")
            restore = {"version": saved["version"], "revision": target, "scope": "body"}
            preview = request("restore_preview", "POST", f"{path}/restore/preview", json=restore)
            if not preview["can_apply"] or preview["body"] == preview["current_body"]:
                raise RuntimeError("Restore preview must describe a real body change.")
            applied = request("restore_apply", "POST", f"{path}/restore", json={**restore, "token": preview["token"]})
            if applied["version"] != saved["version"] + 1 or applied["personal"] != personal:
                raise RuntimeError("Restore returned the wrong revision or overwrote the note.")
            versions[number] = applied["version"]
            targets[number] = 3 - target
            related = request("related", "GET", f"{path}/related")["items"]
            if len({item["id"] for item in related if item["id"] != page_id and item["reasons"]}) != 8:
                raise RuntimeError("Related Wiki returned missing, duplicate, or unexplained results.")
            if (related[0]["id"] != fixture_id(1, number ^ 1)
                or [reason["kind"] for reason in related[0]["reasons"][:2]] != ["outgoing", "incoming"]):
                raise RuntimeError("Related Wiki did not prioritize the linked entry or explain both link directions.")
    finally:
        event.remove(engine, "before_cursor_execute", count_sql)
    return results


def summarize(values):
    ordered = sorted(values)
    return {"min": round(ordered[0], 3), "p50": round(ordered[ceil(len(ordered) * .5) - 1], 3),
            "p95": round(ordered[ceil(len(ordered) * .95) - 1], 3), "max": round(ordered[-1], 3)}


def run(args, target):
    # PYTHONPATH 可指向独立 worktree。禁止在对照版本写入 __pycache__。
    sys.dont_write_bytecode = True
    for size in args.sizes:
        schema = f"wiki_bench_{uuid4().hex}"
        with TemporaryDirectory(prefix="wiki-bench-") as directory:
            configure_app(target, schema, Path(directory))
            from wiki_app.config import get_settings

            get_settings.cache_clear()
            from wiki_app import db, models
            from wiki_app.main import app

            db.engine.dispose()
            sync = index_hook(args.index)
            if args.extended and sync is None:
                raise RuntimeError("Extended measurements require the Wiki discovery index.")
            rebuild_ms = None
            with isolated_engine(target, schema, db.Base.metadata) as engine:
                db.engine = engine
                db.SessionLocal = sessionmaker(engine, expire_on_commit=False)
                seed(engine, size, models, None if args.extended else sync, topics=args.extended, reader=args.reader)
                if args.extended:
                    from wiki_app.modules.knowledge.discovery import backfill_wiki_index

                    started = perf_counter()
                    rebuilt = backfill_wiki_index(engine)
                    rebuild_ms = 1000 * (perf_counter() - started)
                    if rebuilt != size or backfill_wiki_index(engine):
                        raise RuntimeError("Index backfill did not cover the fixture exactly once.")
                with engine.begin() as connection:
                    postgres_version = connection.scalar(text("SHOW server_version"))
                    count = connection.scalar(select(func.count()).select_from(models.WikiPage))
                    if count != size:
                        raise RuntimeError(f"Expected {size} fixture pages, found {count}.")
                    quote = engine.dialect.identifier_preparer.quote_identifier
                    tables = connection.scalars(text(
                        "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname = :schema ORDER BY tablename"
                    ), {"schema": schema}).all()
                    for table in tables:
                        connection.exec_driver_sql(f"ANALYZE {quote(schema)}.{quote(table)}")
                try:
                    with TestClient(app) as client:
                        measurements = (measure_reader(client, engine, args.samples) if args.reader else
                                        measure(client, engine, size, args.samples, extended=args.extended))
                finally:
                    # Windows 需要先关闭 API 日志才能删除临时目录。
                    logging.shutdown()
        report = {
            "pages": size,
            "postgres_version": postgres_version,
            "python_version": sys.version.split()[0],
            "samples_per_operation": args.samples,
            "warmup_per_operation": len(READER_CASES if args.reader else PAGE_CASES) * WARM_CYCLES,
            "list_limit": LIMIT,
            "index_synced": sync is not None,
            "operations": {},
        }
        if rebuild_ms is not None:
            report["index_rebuild_ms"] = round(rebuild_ms, 3)
        for name, rows in measurements.items():
            latency, sql, size_bytes = zip(*rows)
            report["operations"][name] = {"ms": summarize(latency), "sql": summarize(sql),
                                          "bytes": summarize(size_bytes)}
        print(json.dumps(report), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sizes", nargs="+", type=int, choices=TIERS, default=TIERS)
    parser.add_argument("--samples", type=int, default=104, help="timed requests per operation (at least 100)")
    parser.add_argument("--index", choices=("auto", "on", "off"), default="auto",
                        help="sync the discovery index when available, require it, or skip it")
    parser.add_argument("--extended", action="store_true",
                        help="measure index backfill, body search, topic home and the citation API")
    parser.add_argument("--reader", action="store_true",
                        help="measure history, note save, body restore and related Wiki instead of read APIs")
    args = parser.parse_args()
    if args.reader:
        args.extended = True
    if args.samples < 100:
        parser.error("--samples must be at least 100")
    try:
        target = make_url(os.environ.get("TEST_DATABASE_URL", ""))
    except ArgumentError:
        parser.error("Set TEST_DATABASE_URL to a PostgreSQL URL.")
    if target.get_backend_name() != "postgresql" or not all((target.host, target.username, target.database)):
        parser.error("TEST_DATABASE_URL must specify a PostgreSQL host, user and database.")
    if target.drivername == "postgresql":
        target = target.set(drivername="postgresql+psycopg")
    try:
        run(args, target)
    except SQLAlchemyError as exc:
        parser.exit(1, f"Database error ({type(exc).__name__}). Check the test connection and schema permissions.\n")
    except RuntimeError as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
