"""HotpotQA distractor paragraph retrieval with local title-mention graphs."""

import argparse
import csv
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from urllib.request import urlopen

REVISION = "1908d6afbbead072334abe2965f91bd2709910ab"
URL = (
    f"https://huggingface.co/datasets/hotpotqa/hotpot_qa/resolve/{REVISION}/"
    "distractor/validation-00000-of-00001.parquet"
)
SHA256 = "c20b638ca82b21d04fe12e14ff417ad05153d4d215a65de54497fca4e972f7c6"
DEPTHS = (0, 1, 2, 3)
BUDGETS = (3, 5)
TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


def tokenize(text):
    return TOKEN.findall(text.casefold())


def lexical_rank(question, titles, paragraphs):
    """以候选集内的 BM25 排序，标题词额外计入一次。"""
    documents = [
        Counter(tokenize(f"{title} {title} {body}"))
        for title, body in zip(titles, paragraphs, strict=True)
    ]
    lengths = [sum(document.values()) for document in documents]
    average_length = sum(lengths) / len(documents)
    scores = [0.0] * len(documents)
    for term in sorted(set(tokenize(question))):
        frequencies = [document[term] for document in documents]
        frequency = sum(count > 0 for count in frequencies)
        idf = math.log1p((len(documents) - frequency + 0.5) / (frequency + 0.5))
        for index, count in enumerate(frequencies):
            normalizer = 1.2 * (0.25 + 0.75 * lengths[index] / average_length)
            scores[index] += idf * count * 2.2 / (count + normalizer)
    return sorted(range(len(documents)), key=lambda index: (-scores[index], titles[index], index))


def title_mention_graph(titles, paragraphs):
    """段落正文出现另一段的完整规范化标题时，建立无向边。"""
    neighbors = [set() for _ in titles]
    bodies = [" " + " ".join(tokenize(body)) + " " for body in paragraphs]
    for target, title in enumerate(titles):
        mention = " " + " ".join(tokenize(title)) + " "
        for source, body in enumerate(bodies):
            if source != target and mention in body:
                neighbors[source].add(target)
                neighbors[target].add(source)
    return neighbors


def graph_distances(seed, neighbors):
    distances = {seed: 0}
    frontier = {seed}
    for depth in DEPTHS[1:]:
        frontier = set().union(*(neighbors[index] for index in frontier)) - distances.keys()
        distances.update(dict.fromkeys(frontier, depth))
    return distances


def rank_at_depth(lexical, distances, depth):
    # 保留词法首选，其后优先考虑可达节点，同距离沿用词法排序。
    return sorted(lexical, key=lambda index: min(distances.get(index, depth + 1), depth + 1))


def evaluate(row):
    titles = row["context"]["title"]
    paragraphs = [" ".join(sentences) for sentences in row["context"]["sentences"]]
    gold = set(row["supporting_facts"]["title"])
    if len(set(titles)) != len(titles) or not gold or not gold <= set(titles):
        raise ValueError(f"Invalid context or supporting titles for {row['id']}")
    lexical = lexical_rank(row["question"], titles, paragraphs)
    distances = graph_distances(lexical[0], title_mention_graph(titles, paragraphs))
    for depth in DEPTHS:
        ranking = rank_at_depth(lexical, distances, depth)
        for budget in BUDGETS:
            retrieved = ranking[:budget]
            hits = len({titles[index] for index in retrieved} & gold)
            yield {
                "id": row["id"],
                "type": row["type"],
                "depth": depth,
                "k": budget,
                "gold_count": len(gold),
                "hits": hits,
                "retrieved_count": len(retrieved),
                "retrieved_context_indices": " ".join(map(str, retrieved)),
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True, help="Parquet cache path")
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    from pyarrow.parquet import read_table

    if not arguments.dataset.exists():
        arguments.dataset.parent.mkdir(parents=True, exist_ok=True)
        with urlopen(URL, timeout=60) as response:
            content = response.read()
        if hashlib.sha256(content).hexdigest() != SHA256:
            raise ValueError("Downloaded dataset checksum mismatch")
        arguments.dataset.write_bytes(content)
    if hashlib.sha256(arguments.dataset.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Cached dataset checksum mismatch")

    rows = sorted(read_table(arguments.dataset).to_pylist(), key=lambda row: row["id"])
    if len(rows) != 7405 or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Unexpected validation size or duplicate IDs")
    totals = {
        (group, depth, budget): Counter()
        for group in ("all", "bridge", "comparison")
        for depth in DEPTHS
        for budget in BUDGETS
    }
    arguments.output.mkdir(parents=True, exist_ok=True)
    with (arguments.output / "per_query.csv").open("w", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(
            output, fieldnames=list(next(evaluate(rows[0]))), lineterminator="\n"
        )
        writer.writeheader()
        for row in rows:
            for result in evaluate(row):
                writer.writerow(result)
                for group in ("all", result["type"]):
                    total = totals[group, result["depth"], result["k"]]
                    total["questions"] += 1
                    total["complete"] += result["hits"] == result["gold_count"]
                    total["recall_sum"] += result["hits"] / result["gold_count"]
                    total["precision_sum"] += result["hits"] / result["retrieved_count"]
                    total["underfilled"] += result["retrieved_count"] < result["k"]
    summary = {
        "engine": "standalone Python",
        "source": URL,
        "sha256": SHA256,
        "groups": [
            {
                "group": group,
                "depth": depth,
                "k": budget,
                "questions": total["questions"],
                "underfilled": total["underfilled"],
                "complete": total["complete"],
                "full_evidence_recall": total["complete"] / total["questions"],
                "macro_recall": total["recall_sum"] / total["questions"],
                "macro_precision": total["precision_sum"] / total["questions"],
            }
            for (group, depth, budget), total in totals.items()
        ],
    }
    (arguments.output / "summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
