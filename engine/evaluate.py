import hashlib
import json
from statistics import mean, median
from time import perf_counter

from . import METHODS, _connect, search


def evaluate(path, split, k):
    items = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    items = [row for row in items if row["split"] == split]
    if not items:
        raise ValueError("Выбранная часть разметки пуста.")
    expected = {doc_id for item in items for doc_id in item["relevant"]}
    with _connect() as db:
        present = {row["id"] for row in db.execute(
            "SELECT id FROM archive24.documents WHERE id = ANY(%s)", (list(expected),))}
        indexed = db.execute("SELECT count(*) AS n FROM archive24.documents").fetchone()["n"]
    if expected != present:
        raise ValueError(f"В базе отсутствует эталонных дел: {len(expected - present)}. Импортируйте том V.")
    report = {"split": split, "k": k, "queries": len(items), "indexed_documents": indexed,
              "judgments_sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "methods": {}}
    for method in METHODS:
        records = []
        for item in items:
            start = perf_counter()
            results = search(item["query"], k, method=method)["results"]
            duration = perf_counter() - start
            ids = [row["id"] for row in results]
            ranks = [i for i, value in enumerate(ids, 1) if value in item["relevant"]]
            records.append(dict(query=item["query"], expected=item["relevant"], returned=ids,
                                hit=int(bool(ranks)), rr=1 / ranks[0] if ranks else 0,
                                seconds=round(duration, 4)))
        report["methods"][method] = {
            "hit_at_k": round(mean(x["hit"] for x in records), 4),
            "mrr_at_k": round(mean(x["rr"] for x in records), 4),
            "median_seconds": round(median(x["seconds"] for x in records), 4),
            "cases": records,
        }
    return report
