"""在 Docker Neo4j 的回滚事务内，检查按来源版本和关系筛选的证据集合。"""

import json
from pathlib import Path
from uuid import uuid4

from wiki_app.config import get_settings
from wiki_app.integrations.neo4j import get_driver

ROOT = Path(__file__).resolve().parent


def main():
    dataset = json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))
    run = str(uuid4())
    results = []
    with get_driver().session(database=get_settings().neo4j.database) as session:
        version = session.run(
            "CALL dbms.components() YIELD versions RETURN versions[0] AS version"
        ).single()["version"]
        with session.begin_transaction() as tx:
            tx.run(
                """
                UNWIND $facts AS row
                MERGE (a:HopFixture {run:$run, name:row[0]})
                MERGE (b:HopFixture {run:$run, name:row[2]})
                CREATE (a)-[:FIXTURE_FACT {kind:row[1], doc:row[3], version:row[4], ref:row[5]}]->(b)
            """,
                run=run,
                facts=dataset["facts"],
            ).consume()
            for question, seed, depth, expected in dataset["cases"]:
                if depth not in (1, 2, 3):
                    raise ValueError("跳数必须在 1 到 3 之间")
                # 每条边均须满足版本和类型约束，同一路径排除重复实体。
                query = f"""
                    MATCH p=(a:HopFixture {{run:$run, name:$seed}})-[:FIXTURE_FACT*1..{depth}]->(b)
                    WHERE all(r IN relationships(p) WHERE r.kind IN $allowed AND r.version=$versions[r.doc])
                      AND all(n IN nodes(p) WHERE single(m IN nodes(p) WHERE m=n))
                    RETURN DISTINCT last(relationships(p)).ref AS ref ORDER BY ref
                """
                actual = [
                    r["ref"]
                    for r in tx.run(
                        query,
                        run=run,
                        seed=seed,
                        allowed=dataset["allowed"],
                        versions=dataset["documents"],
                    )
                ]
                results.append(
                    {
                        "question": question,
                        "seed": seed,
                        "depth": depth,
                        "expected": sorted(expected),
                        "actual": actual,
                        "passed": actual == sorted(expected),
                    }
                )
            tx.rollback()
        remaining = session.run(
            "MATCH (n:HopFixture {run:$run}) RETURN count(n) AS n", run=run
        ).single()["n"]
    output = {"neo4j": version, "remaining_fixture_nodes": remaining, "cases": results}
    (ROOT / "case_results.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if remaining or not all(r["passed"] for r in results):
        raise SystemExit("核对逐题结果失败")
    print(
        f"{len(results)} cases passed on Neo4j {version}, {remaining} fixture nodes persisted"
    )


if __name__ == "__main__":
    main()
