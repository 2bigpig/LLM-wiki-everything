"""Run the pinned HotpotQA validation projection in Docker Neo4j."""

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from uuid import uuid4

from wiki_app.config import get_settings
from wiki_app.integrations.neo4j import close_driver, get_driver

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from public import evaluate as reference

BATCH_SIZE = 100
CREATE = """
UNWIND $graphs AS graph
CALL (graph) {
    UNWIND range(0, graph.size - 1) AS idx
    CREATE (paragraph:HotpotQaEvalParagraph {run_id: $run_id, idx: idx})
    WITH idx, paragraph ORDER BY idx
    RETURN collect(paragraph) AS paragraphs
}
FOREACH (edge IN graph.edges |
    FOREACH (source IN [paragraphs[edge[0]]] |
        FOREACH (target IN [paragraphs[edge[1]]] |
            CREATE (source)-[:HOTPOT_QA_EVAL_MENTION]->(target)
        )
    )
)
RETURN graph.id AS id, elementId(paragraphs[graph.seed]) AS seed
"""
TRAVERSE = """
UNWIND $seeds AS entry
MATCH (seed:HotpotQaEvalParagraph) WHERE elementId(seed) = entry.seed
MATCH path = (seed)-[:HOTPOT_QA_EVAL_MENTION*1..{depth}]-(target:HotpotQaEvalParagraph)
WHERE target <> seed
RETURN entry.id AS id, target.idx AS idx, min(length(path)) AS distance
"""
REMAINING = (
    "MATCH (node:HotpotQaEvalParagraph {run_id: $run_id}) RETURN count(node) AS count"
)


def run(dataset, baseline_path, output, limit):
    from pyarrow.parquet import read_table

    if hashlib.sha256(dataset.read_bytes()).hexdigest() != reference.SHA256:
        raise ValueError("Dataset checksum mismatch")
    rows = sorted(read_table(dataset).to_pylist(), key=lambda row: row["id"])
    if len(rows) != 7405 or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Unexpected validation size or duplicate IDs")
    if limit is not None:
        rows = rows[:limit]

    with baseline_path.open(encoding="utf-8", newline="") as baseline_file:
        reader = csv.DictReader(baseline_file)
        fieldnames = reader.fieldnames
        baseline = {(r["id"], int(r["depth"]), int(r["k"])): r for r in reader}

    driver = get_driver()
    if driver is None:
        raise RuntimeError("Neo4j is disabled")
    run_id = uuid4().hex
    totals = {}
    distances_verified = Counter()
    nodes_created = edges_created = 0
    output.mkdir(parents=True, exist_ok=True)
    with (
        driver.session(database=get_settings().neo4j.database) as session,
        (output / "per_query.csv").open(
            "w", encoding="utf-8", newline=""
        ) as output_file,
    ):
        writer = csv.DictWriter(output_file, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        for start in range(0, len(rows), BATCH_SIZE):
            batch = rows[start : start + BATCH_SIZE]
            graphs = []
            prepared = {}
            for row in batch:
                titles = row["context"]["title"]
                bodies = [
                    " ".join(sentences) for sentences in row["context"]["sentences"]
                ]
                gold = set(row["supporting_facts"]["title"])
                lexical = reference.lexical_rank(row["question"], titles, bodies)
                neighbors = reference.title_mention_graph(titles, bodies)
                edges = [
                    [source, target]
                    for source, targets in enumerate(neighbors)
                    for target in sorted(targets)
                    if source < target
                ]
                graphs.append(
                    {
                        "id": row["id"],
                        "size": len(titles),
                        "seed": lexical[0],
                        "edges": edges,
                    }
                )
                prepared[row["id"]] = (
                    titles,
                    gold,
                    lexical,
                    reference.graph_distances(lexical[0], neighbors),
                )

            # 每题只连接自己的段落节点，每批从同一个事务查询并回滚。
            with session.begin_transaction(timeout=30) as transaction:
                projection = transaction.run(CREATE, graphs=graphs, run_id=run_id)
                seeds = projection.data()
                counters = projection.consume().counters
                if counters.nodes_created != sum(graph["size"] for graph in graphs):
                    raise ValueError("Unexpected Cypher projection size")
                if counters.relationships_created != sum(
                    len(graph["edges"]) for graph in graphs
                ):
                    raise ValueError("Unexpected Cypher relationship count")
                nodes_created += counters.nodes_created
                edges_created += counters.relationships_created
                if {r["id"] for r in seeds} != prepared.keys() or len(seeds) != len(
                    batch
                ):
                    raise ValueError("Missing or duplicate Cypher seeds")
                found = {}
                for depth in reference.DEPTHS[1:]:
                    by_question = {g["id"]: {g["seed"]: 0} for g in graphs}
                    for record in transaction.run(
                        TRAVERSE.format(depth=depth), seeds=seeds
                    ):
                        by_question[record["id"]][record["idx"]] = record["distance"]
                    found[depth] = by_question
                transaction.rollback()

            for row in batch:
                question_id = row["id"]
                titles, gold, lexical, expected_distances = prepared[question_id]
                for depth in reference.DEPTHS:
                    if depth:
                        distances = found[depth][question_id]
                        expected = {
                            idx: d
                            for idx, d in expected_distances.items()
                            if d <= depth
                        }
                        if distances != expected:
                            raise ValueError(
                                f"Cypher distance mismatch: {question_id}, depth {depth}"
                            )
                        distances_verified[depth] += 1
                    else:
                        distances = {lexical[0]: 0}
                    ranking = reference.rank_at_depth(lexical, distances, depth)
                    for k in reference.BUDGETS:
                        retrieved = ranking[:k]
                        hits = len({titles[idx] for idx in retrieved} & gold)
                        result = {
                            "id": question_id,
                            "type": row["type"],
                            "depth": depth,
                            "k": k,
                            "gold_count": len(gold),
                            "hits": hits,
                            "retrieved_count": len(retrieved),
                            "retrieved_context_indices": " ".join(map(str, retrieved)),
                        }
                        if {
                            key: str(value) for key, value in result.items()
                        } != baseline[question_id, depth, k]:
                            raise ValueError(
                                f"Prediction mismatch: {question_id}, depth {depth}, k {k}"
                            )
                        writer.writerow(result)
                        for group in ("all", row["type"]):
                            total = totals.setdefault((group, depth, k), Counter())
                            total["questions"] += 1
                            total["complete"] += hits == len(gold)
                            total["recall_sum"] += hits / len(gold)
                            total["precision_sum"] += hits / len(retrieved)
                            total["underfilled"] += len(retrieved) < k

        remaining = session.run(REMAINING, run_id=run_id).single(strict=True)["count"]
        if remaining:
            raise RuntimeError(f"Unexpected persisted evaluation nodes: {remaining}")

    summary = {
        "engine": driver.get_server_info().agent,
        "source": reference.URL,
        "sha256": reference.SHA256,
        "questions": len(rows),
        "distance_matches_by_depth": distances_verified,
        "prediction_matches": len(rows)
        * len(reference.DEPTHS)
        * len(reference.BUDGETS),
        "batch_size": BATCH_SIZE,
        "rolled_back_batches": (len(rows) + BATCH_SIZE - 1) // BATCH_SIZE,
        "nodes_created_then_rolled_back": nodes_created,
        "relationships_created_then_rolled_back": edges_created,
        "remaining_eval_nodes": remaining,
        "groups": [
            {
                "group": group,
                "depth": depth,
                "k": k,
                "questions": total["questions"],
                "underfilled": total["underfilled"],
                "complete": total["complete"],
                "full_evidence_recall": total["complete"] / total["questions"],
                "macro_recall": total["recall_sum"] / total["questions"],
                "macro_precision": total["precision_sum"] / total["questions"],
            }
            for (group, depth, k), total in sorted(totals.items())
        ],
    }
    (output / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, help="Run the first N IDs as a smoke test")
    args = parser.parse_args()
    try:
        run(args.dataset, args.baseline, args.output, args.limit)
    finally:
        close_driver()
