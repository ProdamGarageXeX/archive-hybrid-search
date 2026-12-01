import argparse
import json
import sys
from pathlib import Path

from . import DuplicateDocument, enrich_entities, ingest, initialize
from .evaluate import evaluate


def main():
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Архивная коллекция")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init", help="создать схему в DATABASE_URL")
    commands.add_parser("enrich-entities", help="выделить сущности в уже загруженных делах")
    upload = commands.add_parser("import", help="добавить файлы DOCX")
    upload.add_argument("files", nargs="+", type=Path)
    check = commands.add_parser("evaluate", help="сравнить FTS, E5 и гибридный поиск")
    check.add_argument("judgments", nargs="?", type=Path, default=Path(__file__).with_name("judgments.jsonl"))
    check.add_argument("--split", choices=("dev", "test"), default="test")
    check.add_argument("--k", type=int, default=5)
    args = parser.parse_args()
    if args.command == "init":
        initialize()
    elif args.command == "enrich-entities":
        count = enrich_entities(lambda n: print(f"Обработано дел: {n}", flush=True))
        print(f"Сущности обновлены в {count} делах.")
    elif args.command == "import":
        duplicates = False
        for path in args.files:
            try:
                print(json.dumps({"source": path.name, **ingest(path, path.name)}, ensure_ascii=False))
            except DuplicateDocument as exc:
                print(json.dumps({"source": path.name, "error": str(exc)}, ensure_ascii=False))
                duplicates = True
        if duplicates:
            raise SystemExit(1)
    else:
        print(json.dumps(evaluate(args.judgments, args.split, args.k), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
