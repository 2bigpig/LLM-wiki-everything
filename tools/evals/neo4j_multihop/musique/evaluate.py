"""对 MuSiQue-Answerable 验证集评估标题图扩展的段落召回。"""

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from public.evaluate import DEPTHS, graph_distances, lexical_rank, rank_at_depth, title_mention_graph

REVISION = "763b65f844118a148e92bb88e7de5cb191b4c5dc"
URL = (
    f"https://huggingface.co/datasets/dgslibisey/MuSiQue/resolve/{REVISION}/"
    "musique_ans_v1.0_dev.jsonl?download=true"
)
SHA256 = "15fa63794d18a94ce12411aca6e2327e65b6e83b0b1490efab3f1962e48abf3b"
EXPECTED_COUNTS = {2: 1252, 3: 760, 4: 405}
K = 5


def load_rows(dataset):
    if dataset.exists():
        content = dataset.read_bytes()
    else:
        with urlopen(URL, timeout=60) as response:
            content = response.read()
    if hashlib.sha256(content).hexdigest() != SHA256:
        raise ValueError("MuSiQue validation dataset checksum mismatch")
    if not dataset.exists():
        dataset.parent.mkdir(parents=True, exist_ok=True)
        dataset.write_bytes(content)
    rows = sorted((json.loads(line) for line in content.splitlines()), key=lambda row: row["id"])
    counts = Counter(len(row["question_decomposition"]) for row in rows)
    if counts != EXPECTED_COUNTS or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Unexpected validation groups or duplicate IDs")
    return rows


def evaluate(row):
    paragraphs = row["paragraphs"]
    indices = [paragraph["idx"] for paragraph in paragraphs]
    titles = [paragraph["title"] for paragraph in paragraphs]
    bodies = [paragraph["paragraph_text"] for paragraph in paragraphs]
    # 重名段落分别计分，以官方段落编号和标注确定证据。
    gold = {paragraph["idx"] for paragraph in paragraphs if paragraph["is_supporting"]}
    hops = len(row["question_decomposition"])
    decomposition_gold = {step["paragraph_support_idx"] for step in row["question_decomposition"]}
    if not row["answerable"] or len(set(indices)) != len(indices) or len(gold) != hops or gold != decomposition_gold:
        raise ValueError(f"Invalid validation row {row['id']}")
    lexical = lexical_rank(row["question"], titles, bodies)
    distances = graph_distances(lexical[0], title_mention_graph(titles, bodies))
    baseline_complete = gold <= {indices[position] for position in lexical[:K]}
    for depth in DEPTHS:
        retrieved = [indices[position] for position in rank_at_depth(lexical, distances, depth)[:K]]
        hits = len(gold.intersection(retrieved))
        yield {
            "id": row["id"],
            "question_hops": hops,
            "has_duplicate_titles": len(set(titles)) < len(titles),
            "depth": depth,
            "k": K,
            "gold_count": len(gold),
            "hits": hits,
            "retrieved_count": len(retrieved),
            "gold_paragraph_indices": " ".join(map(str, sorted(gold))),
            "retrieved_paragraph_indices": " ".join(map(str, retrieved)),
            "baseline_complete": baseline_complete,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True, help="JSONL cache path")
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    rows = load_rows(arguments.dataset)
    totals = {(group, depth): Counter() for group in ("all", "2-hop", "3-hop", "4-hop") for depth in DEPTHS}
    arguments.output.mkdir(parents=True, exist_ok=True)
    with (arguments.output / "per_query.csv").open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=list(next(evaluate(rows[0]))), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            for result in evaluate(row):
                writer.writerow(result)
                complete = result["hits"] == result["gold_count"]
                for group in ("all", f"{result['question_hops']}-hop"):
                    total = totals[group, result["depth"]]
                    total["questions"] += 1
                    total["duplicate_title_questions"] += result["has_duplicate_titles"]
                    total["complete"] += complete
                    total["complete_gains_vs_lexical"] += complete and not result["baseline_complete"]
                    total["complete_losses_vs_lexical"] += not complete and result["baseline_complete"]
                    total["recall_sum"] += result["hits"] / result["gold_count"]
                    total["precision_sum"] += result["hits"] / result["retrieved_count"]
                    total["underfilled"] += result["retrieved_count"] < K
    summary = {
        "engine": "standalone Python",
        "dataset": "MuSiQue-Answerable v1.0 validation",
        "source": URL,
        "sha256": SHA256,
        "groups": [
            {
                "group": group,
                "depth": depth,
                "k": K,
                "questions": total["questions"],
                "duplicate_title_questions": total["duplicate_title_questions"],
                "underfilled": total["underfilled"],
                "complete": total["complete"],
                "complete_gains_vs_lexical": total["complete_gains_vs_lexical"],
                "complete_losses_vs_lexical": total["complete_losses_vs_lexical"],
                "full_evidence_recall": total["complete"] / total["questions"],
                "macro_recall": total["recall_sum"] / total["questions"],
                "macro_precision": total["precision_sum"] / total["questions"],
            }
            for (group, depth), total in totals.items()
        ],
    }
    with (arguments.output / "summary.json").open("w", encoding="utf-8", newline="\n") as output:
        output.write(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
