"""固定 32 道公开题，共用段落库，实测项目混合检索接 Neo4j 扩展后的证据召回。"""

import argparse
import hashlib
import json
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pyarrow.parquet as pq
from public.evaluate import SHA256, title_mention_graph
from sqlalchemy.orm import Session, sessionmaker
from wiki_app import db
from wiki_app.config import get_settings
from wiki_app.integrations.neo4j import get_driver
from wiki_app.models import Record, Source, SourceVector
from wiki_app.modules.search import service


def main(dataset):
    if hashlib.sha256(dataset.read_bytes()).hexdigest() != SHA256:
        raise ValueError("数据版本与公开评测不一致")
    rows = sorted(
        pq.read_table(dataset).to_pylist(),
        key=lambda row: hashlib.sha256(row["id"].encode()).digest(),
    )[:32]
    docs = sorted(
        {
            (title, " ".join(sentences))
            for row in rows
            for title, sentences in zip(
                row["context"]["title"], row["context"]["sentences"], strict=True
            )
        }
    )
    titles, bodies = zip(*docs, strict=True)
    texts = [f"{title}\n{body}" for title, body in docs]
    neighbors = title_mention_graph(titles, bodies)
    run = str(uuid4())
    refs = {doc: str(i) for i, doc in enumerate(docs)}
    results = []
    with (
        db.engine.connect() as conn,
        conn.begin() as outer,
        get_driver().session(database=get_settings().neo4j.database) as graph,
        graph.begin_transaction() as tx,
    ):
        # 本连接以同名临时表承载题库，正常查询路径可见，业务表没有写入。
        for name in (
            "records",
            "sources",
            "source_vectors",
            "capture_inputs",
            "record_source_uses",
        ):
            conn.exec_driver_sql(
                f"CREATE TEMP TABLE {name} (LIKE public.{name} INCLUDING DEFAULTS) ON COMMIT DROP"
            )
        with Session(conn, join_transaction_mode="create_savepoint") as session:
            for offset in range(0, len(docs), 8):
                batch = texts[offset : offset + 8]
                embeddings = service.embed(batch)
                for i, vector in enumerate(embeddings, offset):
                    ref = str(i)
                    session.add(Record(id=ref, kind="text", title=titles[i]))
                    session.add(
                        Source(
                            id=ref,
                            record_id=ref,
                            version=1,
                            origin="text",
                            ordinal=0,
                            text=texts[i],
                            search_text=service.searchable(texts[i]),
                            method="text",
                        )
                    )
                    session.add(
                        SourceVector(
                            id=ref, source_id=ref, embedding=vector, space_id="fixture"
                        )
                    )
            session.commit()
        tx.run(
            "UNWIND $ids AS id CREATE (:HybridFixture {run:$run, id:id})",
            ids=list(refs.values()),
            run=run,
        ).consume()
        tx.run(
            """
            UNWIND $edges AS e MATCH (a:HybridFixture {run:$run,id:e[0]}), (b:HybridFixture {run:$run,id:e[1]})
            CREATE (a)-[:FIXTURE_MENTION]->(b)
        """,
            run=run,
            edges=[
                [str(i), str(j)] for i, js in enumerate(neighbors) for j in js if i < j
            ],
        ).consume()
        # 仅替换向量空间配置及其记账，关键词查询、pgvector、向量阈值与融合排序均走项目代码。
        embed = service.embed
        maker = sessionmaker(
            conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
        )
        with (
            patch.object(db, "SessionLocal", maker),
            patch.object(
                service.vectors, "active_config", return_value=("fixture", True)
            ),
            patch.object(
                service, "embed", side_effect=lambda text, config: embed(text)
            ),
        ):
            for row in rows:
                warnings = []
                hits = service.retrieve(row["question"], limit=40, warnings=warnings)
                if warnings:
                    raise ValueError(warnings)
                base = [hit["id"] for hit in hits]
                gold_titles = set(row["supporting_facts"]["title"])
                gold = {
                    refs[t, " ".join(ss)]
                    for t, ss in zip(
                        row["context"]["title"],
                        row["context"]["sentences"],
                        strict=True,
                    )
                    if t in gold_titles
                }
                distances = {}
                if base:
                    paths = tx.run(
                        """
                        MATCH p=(s:HybridFixture {run:$run,id:$seed})-[:FIXTURE_MENTION*1..3]-(b)
                        WHERE b<>s RETURN b.id AS id,min(length(p)) AS hops
                    """,
                        run=run,
                        seed=base[0],
                    )
                    distances = {r["id"]: r["hops"] for r in paths}
                    distances[base[0]] = 0
                predictions = []
                for depth in range(4):
                    # 初始排序决定同跳优先级，新找到的段落按固定编号打破平局。
                    expanded = sorted(
                        (
                            x
                            for x, d in distances.items()
                            if d <= depth and x not in base
                        ),
                        key=int,
                    )
                    ranking = sorted(
                        base + expanded,
                        key=lambda x: min(depth + 1, distances.get(x, depth + 1)),
                    )
                    predictions.append(ranking[:5])
                results.append(
                    {
                        "id": row["id"],
                        "gold": sorted(gold),
                        "predictions": predictions,
                        "hits": [len(set(p) & gold) for p in predictions],
                    }
                )
        tx.rollback()
        outer.rollback()
    totals = [sum(r["hits"][d] == len(r["gold"]) for r in results) for d in range(4)]
    output = {
        "selection": "lowest sha256(id), 32 questions",
        "documents": len(docs),
        "complete_at_5": totals,
        "edges": sum(map(len, neighbors)) // 2,
        "titles": list(titles),
        "results": results,
    }
    Path(__file__).with_name("hybrid_results.json").write_text(
        json.dumps(output, indent=2), encoding="utf-8"
    )
    print(len(docs), totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    main(parser.parse_args().dataset)
