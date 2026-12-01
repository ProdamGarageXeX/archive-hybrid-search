"""Статистика фактического корпуса: python -m corpus путь.docx [ещё.docx]."""
import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

from . import read_documents


def describe(path):
    years, types = Counter(), Counter()
    sizes, words, chunk_sizes = [], [], []
    for doc in read_documents(path, path.name):
        sizes.append(len(doc["chunks"]))
        chunk_sizes.extend(map(len, doc["chunks"]))
        words.append(sum(len(c.split()) for c in doc["chunks"]))
        years[str(doc["year"] or "не извлечён")] += 1
        types[doc["doc_type"]] += 1
    return {
        "source": path.name, "documents": len(sizes), "chunks": sum(sizes),
        "mean_indexed_words_per_document_with_overlap": round(statistics.mean(words), 1) if words else 0,
        "max_chunk_characters": max(chunk_sizes, default=0), "years": years, "types": types,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("files", nargs="+", type=Path)
    for file in cli.parse_args().files:
        print(json.dumps(describe(file), ensure_ascii=False))
