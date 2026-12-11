"""在临时 PostgreSQL 和 Neo4j 容器中验证中文业务检索。"""

import json
import os
import subprocess
import tempfile
from collections import Counter
from contextlib import ExitStack, closing, contextmanager
from hashlib import sha256
from pathlib import Path
from statistics import mean
from time import monotonic, sleep

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
K = 5
VARIANTS = (0, 1, 2)
PG_IMAGE = "pgvector/pgvector:pg16"
NEO4J_IMAGE = "neo4j:5.26-community"


def docker(*args):
    return subprocess.check_output(["docker", *args], encoding="utf-8").strip()


@contextmanager
def container(image, port, *environment):
    options = [arg for value in environment for arg in ("-e", value)]
    identifier = docker("run", "--rm", "-d", "-p", f"127.0.0.1::{port}", *options, image)
    try:
        yield int(docker("port", identifier, str(port)).rsplit(":", 1)[1]), identifier
    finally:
        subprocess.run(["docker", "stop", identifier], check=True, stdout=subprocess.DEVNULL)


def wait_until_ready(*command):
    deadline = monotonic() + 90
    while monotonic() < deadline:
        check = subprocess.run(
            ["docker", "exec", *command], stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=15, check=False,
        )
        if not check.returncode:
            return
        sleep(1)
    raise RuntimeError(f"容器未就绪 {command[0]}")


def configure(path, pg_port, neo4j_port):
    settings = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    settings["database"].update(db_host="127.0.0.1", db_port=pg_port, db_name="wiki_eval", db_user="wiki")
    settings["neo4j"].update(
        enabled=True, host="127.0.0.1", port=neo4j_port, user="neo4j", database="neo4j",
        connect_timeout_seconds=2, projection_mode="active", read_mode="neo4j",
    )
    settings["search"]["search_api_limit"] = K
    settings["services"].update(model_bind_host="127.0.0.1", embedding_port=8103)
    path.write_text(yaml.safe_dump(settings, allow_unicode=True), encoding="utf-8")
    os.environ.update(
        WIKI_CONFIG_FILE=str(path), WIKI_RUNTIME="host",
        POSTGRES_PASSWORD="wikieval", NEO4J_PASSWORD="wikieval",
    )


def seed(corpus):
    from sqlalchemy import select, text
    from wiki_app import db
    from wiki_app.models import Record, Relation, Source
    from wiki_app.modules.model_management import service as model_management
    from wiki_app.modules.search.service import embed, searchable

    # 保留旧版来源和归档记录，以便产品投影实际执行过滤规则。
    with db.engine.begin() as connection:
        connection.execute(text("CREATE EXTENSION vector"))
        db.Base.metadata.create_all(connection)
    sources = {row["id"]: row for row in corpus["sources"]}
    records = {
        row.get("record", row["id"]): row for row in sources.values() if "record" not in row
    }
    with db.transaction() as session:
        model_management.preferences(session)
        for identifier, row in records.items():
            session.add(Record(
                id=identifier, kind="note", title=row["title"], content=row["body"],
                version=row.get("version", 1), archived=row.get("archived", False),
            ))
        session.flush()
        for identifier, row in sources.items():
            session.add(Source(
                id=identifier, record_id=row.get("record", identifier),
                version=row.get("version", 1), origin="content", ordinal=0,
                text=row["body"], method="text", search_text=searchable(row["body"]),
            ))
        session.flush()
        for relation in corpus["relations"]:
            source, target = relation["from"], relation["to"]
            session.add(Relation(
                id=f"{source}-{target}", record_id=source, target_id=target, kind="related",
                explanation="业务手册交接引用", feedback=relation.get("feedback", "suggested"),
                evidence=[
                    {"source_id": identifier, "quote": sources[identifier]["body"]}
                    for identifier in relation.get("evidence", [source, target])
                ],
            ))
    # 使用产品的当前向量空间和入库逻辑，走同一 BGE 服务。
    from wiki_app.models import SourceVector
    from wiki_app.modules.model_management import vectors

    with db.transaction() as session:
        active_space, config = vectors.active_config(session)
        active_sources = list(session.scalars(vectors.eligible().order_by(Source.id)))
    for start in range(0, len(active_sources), 8):
        batch = active_sources[start:start + 8]
        vectors.store(active_space, batch, embed([item.text for item in batch], config))
    with db.transaction() as session:
        indexed = len(list(session.scalars(select(SourceVector.id))))
    assert indexed == len(active_sources), (indexed, len(active_sources))
    return indexed


def request(client, query, max_hops):
    params = {"q": query, "limit": K}
    if max_hops is not None:
        params["graph_max_hops"] = max_hops
    response = client.get("/api/search", params=params)
    response.raise_for_status()
    body = response.json()
    assert "search_graph" in body, "当前 /api/search 尚未提供图谱扩展元数据"
    assert len(body["items"]) <= K
    expected = ["图谱证据暂不可用，已返回原搜索结果。"] if body["search_graph"]["status"] == "fallback" else []
    assert body["warnings"] == expected, body["warnings"]
    return body


def summarize(rows):
    result = {}
    for max_hops in VARIANTS:
        runs = [(row, row["arms"][str(max_hops)]) for row in rows]
        groups = {"all": runs, "positive": [(q, r) for q, r in runs if q["answer_sources"]]}
        for name in sorted({q["group"] for q, _ in runs}):
            groups[name] = [(q, r) for q, r in runs if q["group"] == name]
        groups["negative"] = [(q, r) for q, r in runs if not q["answer_sources"]]

        arm_summary = result[str(max_hops)] = {}
        for name, members in groups.items():
            positives = []
            enriched_negatives = prohibited_returns = unexpected_empty = 0
            metadata = Counter()
            for q, r in members:
                gold = set(q["answer_sources"])
                ranked = [item["id"] for item in r["items"]]
                found = gold.intersection(ranked)
                added = set(ranked) - {item["id"] for item in q["arms"]["0"]["items"]}
                graph = r["search_graph"]
                metadata[f'{graph["status"]}:{graph["hops"]}'] += 1
                prohibited_returns += bool(set(q["prohibited_sources"]).intersection(ranked))
                if gold:
                    rr = next((1 / n for n, source in enumerate(ranked, 1) if source in gold), 0)
                    positives.append((len(found) / len(gold), found == gold, rr))
                    unexpected_empty += not ranked
                else:
                    enriched_negatives += bool(added)
            counts = {
                "queries": len(members), "negative_queries_with_new_sources": enriched_negatives,
                "queries_with_prohibited_sources": prohibited_returns,
                "positive_queries_returning_no_sources": unexpected_empty,
                "search_graph_status_hops": dict(metadata),
            }
            if positives:
                recall, complete, rr = zip(*positives, strict=True)
                counts.update(
                    recall_at_5=mean(recall), complete_queries_at_5=sum(complete),
                    reciprocal_rank_at_5=mean(rr),
                )
            arm_summary[name] = counts
    return result


def run(corpus, questions, neo4j_id):
    from fastapi.testclient import TestClient
    from wiki_app import db
    from wiki_app.integrations.neo4j import close_driver
    from wiki_app.main import app
    from wiki_app.modules.graph.projection import rebuild

    indexed = seed(corpus)
    projected = rebuild()
    assert projected["applied"]
    rows = []
    # 直接进入 HTTP 路由，避免启动后台调度器；请求实际读临时数据库和 BGE。
    with closing(TestClient(app)) as client:
        for question in questions:
            arms = {str(arm): request(client, question["query"], arm) for arm in VARIANTS}
            rows.append({**question, "arms": arms})
        sample = next(
            row for row in rows if row["group"] == "two_hop_required"
            and row["arms"]["2"]["search_graph"]["hops"] == 2
            and any(item.get("graph_hops") == 2 and item["id"] in row["answer_sources"]
                    for item in row["arms"]["2"]["items"])
        )
        default = request(client, sample["query"], None)
        assert default == sample["arms"]["2"], "省略深度参数应使用自适应二跳"

        # 暂停独立图数据库容器，验证真实连接失败后 HTTP 仍返回同一批混合结果。
        close_driver()
        docker("pause", neo4j_id)
        try:
            fallback = request(client, sample["query"], 2)
        finally:
            docker("unpause", neo4j_id)
        assert fallback["items"] == sample["arms"]["0"]["items"]
        assert fallback["search_graph"]["status"] == "fallback"
        assert fallback["search_graph"]["hops"] == 0
    metrics = summarize(rows)
    assert any(
        row["group"] == "sufficient_first_hop"
        and row["arms"]["2"]["search_graph"]["hops"] == 1
        and row["arms"]["2"]["search_graph"].get("promoted", 0) >= 2
        for row in rows
    )
    for arm in VARIANTS:
        assert all(row["arms"][str(arm)]["semantic"] for row in rows if row["id"] != "N05")
        assert not any(item["id"] in {"N02O", "N03B"} for row in rows for item in row["arms"][str(arm)]["items"])
        assert metrics[str(arm)]["negative"]["negative_queries_with_new_sources"] == 0
        assert all(row["arms"][str(arm)]["search_graph"]["status"] != "fallback" for row in rows)
        assert all(
            not item.get("graph_hops") for row in rows if not row["answer_sources"]
            for item in row["arms"][str(arm)]["items"]
        )
    close_driver()
    db.engine.dispose()
    return {
        "indexed_sources": indexed, "projection": projected, "metrics": metrics, "queries": rows,
        "default_control": {"id": sample["id"], "response": default},
        "neo4j_unavailable_control": {"id": sample["id"], "response": fallback},
    }


def main():
    fixtures = {}
    hashes = {}
    for name in ("corpus", "questions"):
        data = (HERE / f"{name}.json").read_bytes()
        fixtures[name] = json.loads(data)
        hashes[name] = sha256(data).hexdigest()
    with ExitStack() as resources:
        pg_port, pg_id = resources.enter_context(container(
            PG_IMAGE, 5432, "POSTGRES_USER=wiki", "POSTGRES_PASSWORD=wikieval", "POSTGRES_DB=wiki_eval",
        ))
        neo4j_port, neo4j_id = resources.enter_context(container(
            NEO4J_IMAGE, 7687, "NEO4J_AUTH=none",
            "NEO4J_server_memory_heap_initial__size=256m", "NEO4J_server_memory_heap_max__size=256m",
        ))
        path = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        configure(path / "config.yaml", pg_port, neo4j_port)
        wait_until_ready(pg_id, "pg_isready", "-h", "127.0.0.1", "-U", "wiki", "-d", "wiki_eval")
        wait_until_ready(neo4j_id, "cypher-shell", "RETURN 1")
        result = run(**fixtures, neo4j_id=neo4j_id)
        result["fixture_sha256"] = hashes
        result["environment"] = {
            "postgres_image": docker("inspect", "--format", "{{.Image}}", pg_id),
            "neo4j_image": docker("inspect", "--format", "{{.Image}}", neo4j_id),
            "embedding": "BAAI/bge-m3", "embedding_dimensions": 1024,
            "result_limit": K, "http_route": "/api/search",
        }
        (HERE / "results.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        print(json.dumps(result["metrics"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
