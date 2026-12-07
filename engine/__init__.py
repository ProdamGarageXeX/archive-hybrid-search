"""Поиск по архивным делам и транзакционный импорт DOCX."""
import hashlib
import json
import os
import unicodedata
from itertools import groupby
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from corpus import normalize, normalize_for_reading, read_documents
from corpus import ner
from . import content
from .encoder import TokenLimit, encoder

ICONS = {"Протокол": "protocol", "Журнал": "journal", "Указ": "decree", "Мнение": "opinion"}
FILTER_SQL = {"year_from": "year >= %s", "year_to": "year <= %s", "doc_type": "doc_type = %s",
              "person": "%s = ANY(persons)", "place": "%s = ANY(places)"}
METHODS = ("fts", "e5", "hybrid")
SEARCH_METHODS = (*METHODS, "bm25_hybrid")
IMPORT_LOCK = 2482701


class QueryTooLong(ValueError):
    pass


class DuplicateDocument(ValueError):
    pass


def _connect():
    return psycopg.connect(os.environ.get("DATABASE_URL", "postgresql:///archive_search"),
                           row_factory=dict_row)


def initialize():
    schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
    with _connect() as db:
        db.execute(schema)


def _vector_text(array):
    return json.dumps(array.tolist(), separators=(",", ":"), allow_nan=False)


def _store_batch(cursor, model, document_id, title, offset, batch):
    vectors = model.run([item[2] for item in batch])
    cursor.executemany("""
        INSERT INTO archive24.chunks (document_id, position, original, terms, embedding)
        VALUES (%s, %s, %s, setweight(to_tsvector('russian', %s), 'A') ||
                setweight(to_tsvector('russian', %s), 'D'), %s::vector)
    """, [(document_id, offset + i, original, title, normalized, _vector_text(vector))
          for i, ((original, normalized, _), vector) in enumerate(zip(batch, vectors, strict=True))])


def source_profile(cursor, digest):
    row = cursor.execute("SELECT shingles FROM archive24.source_profiles WHERE digest = %s",
                         (digest,)).fetchone()
    if row is not None:
        return set(row["shingles"])
    rows = cursor.execute("""
        SELECT d.id, c.original FROM archive24.documents d
        JOIN archive24.chunks c ON c.document_id = d.id
        WHERE d.source_digest = %s ORDER BY d.id, c.position
    """, (digest,))
    shingles = set()
    for _, chunks in groupby(rows, key=lambda row: row["id"]):
        content.add_shingles(shingles, (row["original"] for row in chunks))
    cursor.execute("INSERT INTO archive24.source_profiles VALUES (%s, %s)", (digest, list(shingles)))
    return shingles


def ingest(path, source_name, progress=None):
    def report(stage, done=0, total=0):
        if progress is not None:
            progress(stage, done, total)

    path = Path(path)
    report("parsing")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    source_name = unicodedata.normalize("NFC", Path(source_name.replace("\\", "/")).name)
    with _connect() as db, db.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", (IMPORT_LOCK,))
        known = cursor.execute("SELECT digest, name FROM archive24.sources ORDER BY name").fetchall()
        for item in known:
            if source_name.casefold() == unicodedata.normalize("NFC", item["name"]).casefold():
                raise DuplicateDocument(f"Файл с названием «{item['name']}» уже загружен.")
            if item["digest"] == digest:
                raise DuplicateDocument(f"Этот файл уже загружен как «{item['name']}» (совпадает полностью).")

        # Первый проход измеряет объём и строит признаки без загрузки модели.
        shingles = set()
        total = 0
        for doc in read_documents(path, source_name):
            content.add_shingles(shingles, doc["chunks"])
            total += len(doc["chunks"])
        if not total:
            raise ValueError("В файле отсутствуют архивные документы с текстом.")
        for i, item in enumerate(known):
            report("duplicates", i, len(known))
            score = content.similarity(shingles, source_profile(cursor, item["digest"]))
            if score >= 0.95:
                percentage = f"{score:.1%}".replace(".", ",")
                raise DuplicateDocument(f"Текст совпадает с «{item['name']}» на {percentage}.")

        cursor.execute("""
            INSERT INTO archive24.sources (digest, name) VALUES (%s, %s)
        """, (digest, source_name))
        documents = chunks = processed = 0
        report("indexing", processed, total)
        for doc in read_documents(path, source_name):
            persons, places = ner.extract((), original=doc["original"])
            cursor.execute("""
                INSERT INTO archive24.documents (id, source_digest, title, year, doc_type, persons, places)
                VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id
            """, (doc["id"], digest, doc["title"], doc["year"], doc["doc_type"], persons, places))
            if cursor.fetchone() is None:
                processed += len(doc["chunks"])
                continue
            title = normalize(doc["title"])
            model = encoder()
            offset = 0
            batch = []
            for raw in doc["chunks"]:
                for passage in model.passages(title, raw):
                    batch.append(passage)
                    if len(batch) == model.batch_size:
                        _store_batch(cursor, model, doc["id"], title, offset, batch)
                        offset += len(batch)
                        batch.clear()
                processed += 1
                report("indexing", processed, total)
            if batch:
                _store_batch(cursor, model, doc["id"], title, offset, batch)
                offset += len(batch)
            if offset == 0:
                raise ValueError("В документе отсутствует текст для индексации.")
            chunks += offset
            documents += 1
        report("saving")
        cursor.execute("UPDATE archive24.sources SET documents=%s, chunks=%s WHERE digest=%s",
                       (documents, chunks, digest))
        cursor.execute("INSERT INTO archive24.source_profiles VALUES (%s, %s)", (digest, list(shingles)))
    return dict(documents=documents, chunks=chunks, duplicate=False)


def _filters(filters):
    if filters.keys() - FILTER_SQL.keys():
        raise ValueError("Неизвестный фильтр поиска.")
    filters = {k: v for k, v in filters.items() if v is not None}
    for name in ("year_from", "year_to"):
        if name in filters and (type(filters[name]) is not int or not 1 <= filters[name] <= 9999):
            raise ValueError("Укажите год от 1 до 9999.")
    if filters.get("year_from", 1) > filters.get("year_to", 9999):
        raise ValueError("Начало периода должно предшествовать его окончанию.")
    conditions = " AND ".join(FILTER_SQL[k] for k in filters)
    return conditions or "TRUE", list(filters.values())


# Каждый способ сначала выбирает лучший фрагмент каждого дела. Слияние учитывает
# ранг дела в двух списках, поэтому число фрагментов одного дела не занимает выдачу.
SEMANTIC_CTE = """
    sem_best AS (
        SELECT DISTINCT ON (c.document_id) c.document_id, c.position, 1 - (c.embedding <=> %s::vector) AS similarity
        FROM archive24.chunks c JOIN eligible d ON d.id = c.document_id
        ORDER BY c.document_id, similarity DESC, c.position
    ), sem AS (
        SELECT *, row_number() OVER (ORDER BY similarity DESC, document_id) AS rank FROM sem_best
    )"""
LEXICAL_CTE = """
    keywords AS (
        SELECT string_agg(quote_literal(term), ' | ')::tsquery AS query
        FROM unnest(tsvector_to_array(to_tsvector('russian', %s))) AS terms(term)
    ), lex_best AS (
        SELECT DISTINCT ON (c.document_id) c.document_id, c.position, ts_rank_cd(c.terms, keywords.query) AS relevance
        FROM archive24.chunks c JOIN eligible d ON d.id = c.document_id CROSS JOIN keywords
        WHERE c.terms @@ keywords.query
        ORDER BY c.document_id, relevance DESC, c.position
    ), lex AS (
        SELECT *, row_number() OVER (ORDER BY relevance DESC, document_id) AS rank FROM lex_best
    )"""
BM25_CTE = """
    keywords AS (
        SELECT unnest(tsvector_to_array(to_tsvector('russian', %s))) AS term
    ), counts AS MATERIALIZED (
        SELECT c.document_id, c.position, t.lexeme, cardinality(t.positions) AS tf
        FROM archive24.chunks c JOIN eligible d ON d.id = c.document_id
        CROSS JOIN LATERAL unnest(c.terms) AS t
    ), lengths AS MATERIALIZED (
        SELECT document_id, position, sum(tf) AS size
        FROM counts GROUP BY document_id, position
    ), corpus_size AS (
        SELECT count(*) AS n, avg(size) AS avg_len FROM lengths
    ), matches AS MATERIALIZED (
        SELECT counts.* FROM counts JOIN keywords ON keywords.term = counts.lexeme
    ), idf AS (
        SELECT lexeme, ln(1 + (n - count(*) + 0.5) / (count(*) + 0.5)) AS weight
        FROM matches CROSS JOIN corpus_size GROUP BY lexeme, n
    ), bm25 AS (
        SELECT document_id, position,
               sum(idf.weight * (tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * size / avg_len))) AS relevance
        FROM matches JOIN idf USING (lexeme)
        JOIN lengths USING (document_id, position) CROSS JOIN corpus_size
        GROUP BY document_id, position
    ), lex_best AS (
        SELECT DISTINCT ON (document_id) document_id, position, relevance
        FROM bm25 ORDER BY document_id, relevance DESC, position
    ), lex AS (
        SELECT *, row_number() OVER (ORDER BY relevance DESC, document_id) AS rank FROM lex_best
    )"""
FUSIONS = {
    "e5": "SELECT document_id, position, similarity AS score FROM sem",
    "fts": "SELECT document_id, position, relevance AS score FROM lex",
    "hybrid": """
        SELECT sem.document_id,
            CASE WHEN COALESCE(0.3 / (60 + lex.rank), 0) > 0.7 / (60 + sem.rank)
                 THEN lex.position ELSE sem.position END AS position,
            61 * (0.7 / (60 + sem.rank) + COALESCE(0.3 / (60 + lex.rank), 0)) AS score
        FROM sem LEFT JOIN lex USING (document_id)
    """,
}


def search(query, top_k=10, filters=None, *, method="hybrid"):
    query = query.strip()
    if not any(ch.isalnum() for ch in query):
        raise ValueError("Введите запрос со словами или цифрами.")
    if len(query) > 1000:
        raise QueryTooLong("Длина запроса ограничена 1000 знаками.")
    if type(top_k) is not int or not 1 <= top_k <= 50:
        raise ValueError("top_k должно быть целым числом от 1 до 50.")
    if method not in SEARCH_METHODS:
        raise ValueError("Неизвестный способ ранжирования.")
    where, params = _filters(filters or {})
    ctes = [f"eligible AS (SELECT id FROM archive24.documents WHERE {where})"]
    normalized = normalize(query)
    if method != "fts":
        model = encoder()
        try:
            embedding = model.run(["query: " + normalized])[0]
        except TokenLimit as exc:
            raise QueryTooLong(str(exc)) from exc
        ctes.append(SEMANTIC_CTE)
        params.append(_vector_text(embedding))
    if method != "e5":
        ctes.append(BM25_CTE if method == "bm25_hybrid" else LEXICAL_CTE)
        params.append(normalized)
    fusion = "hybrid" if method == "bm25_hybrid" else method
    ctes.append("fused AS (" + FUSIONS[fusion] + ")")
    # total_found вычисляется в том же снимке базы, до LIMIT.
    sql = "WITH " + ", ".join(ctes) + """
        SELECT d.id, d.title, d.year, d.doc_type, d.persons, d.places, s.name AS source,
               c.original, c.position, f.score, count(*) OVER () AS total_found
        FROM fused f JOIN archive24.documents d ON d.id = f.document_id
        JOIN archive24.sources s ON s.digest = d.source_digest
        JOIN archive24.chunks c ON (c.document_id, c.position) = (f.document_id, f.position)
        ORDER BY f.score DESC, d.id LIMIT %s
    """
    with _connect() as db:
        rows = db.execute(sql, [*params, top_k]).fetchall()
    results = []
    for row in rows:
        original = row["original"]
        excerpt = original if len(original) <= 360 else original[:360].rsplit(" ", 1)[0] + "…"
        image = ICONS.get(row["doc_type"], "report")
        results.append(dict(id=row["id"], title=row["title"], date=str(row["year"] or ""),
                            excerpt=excerpt, score=round(float(row["score"]), 6),
                            entities=dict(persons=row["persons"], places=row["places"]),
                            image_url=f"/static/images/{image}.svg", source=row["source"],
                            chunk_text=original, position=row["position"], doc_type=row["doc_type"]))
    return dict(results=results, total_found=rows[0]["total_found"] if rows else 0)


def read_fragment(document_id, position):
    with _connect() as db:
        row = db.execute("""
            SELECT d.title, s.name AS source, c.original,
                   (SELECT count(*) FROM archive24.chunks WHERE document_id = c.document_id) AS total_chunks
            FROM archive24.chunks c
            JOIN archive24.documents d ON d.id = c.document_id
            JOIN archive24.sources s ON s.digest = d.source_digest
            WHERE c.document_id = %s AND c.position = %s
        """, (document_id, position)).fetchone()
    if row:
        row["normalized"] = normalize_for_reading(row["original"])
    return row


def list_sources():
    with _connect() as db:
        return db.execute("""
            SELECT digest, name, documents, chunks FROM archive24.sources
            ORDER BY name, digest
        """).fetchall()


def delete_sources(digests):
    with _connect() as db:
        db.execute("SELECT pg_advisory_xact_lock(%s)", (IMPORT_LOCK,))
        # Lock the source records before deleting their documents and cascading to chunks.
        rows = db.execute("""
            SELECT digest FROM archive24.sources WHERE digest = ANY(%s)
            ORDER BY digest FOR UPDATE
        """, (digests,)).fetchall()
        selected = [row["digest"] for row in rows]
        db.execute("DELETE FROM archive24.documents WHERE source_digest = ANY(%s)", (selected,))
        return db.execute("DELETE FROM archive24.sources WHERE digest = ANY(%s)", (selected,)).rowcount


def source_topics(digest):
    with _connect() as db:
        if not db.execute("SELECT 1 FROM archive24.sources WHERE digest = %s", (digest,)).fetchone():
            return None
        rows = db.execute("""
            WITH numbered AS (
                SELECT c.original, row_number() OVER (ORDER BY c.document_id, c.position) AS n,
                       count(*) OVER () AS total
                FROM archive24.chunks c JOIN archive24.documents d ON d.id = c.document_id
                WHERE d.source_digest = %s
            )
            SELECT original FROM numbered WHERE mod(n - 1, greatest(1, (total + 239) / 240)) = 0
            ORDER BY n LIMIT 240
        """, (digest,)).fetchall()
    return content.topics([row["original"] for row in rows])


def facets():
    with _connect() as db:
        expressions = {"types": "doc_type", "persons": "unnest(persons)", "places": "unnest(places)"}
        values = {key: [r["value"] for r in db.execute(
            f"SELECT DISTINCT {expression} AS value FROM archive24.documents ORDER BY value")]
            for key, expression in expressions.items()}
        hidden = db.execute("SELECT kind, value FROM archive24.hidden_entities ORDER BY value").fetchall()
    values["hidden"] = {}
    for name in ("persons", "places"):
        removed = [r["value"] for r in hidden if r["kind"] == name[:-1]]
        values["hidden"][name] = removed
        excluded = set(removed)
        values[name] = [value for value in values[name] if value not in excluded]
    return values


def set_entity_hidden(kind, value, hidden):
    with _connect() as db:
        if hidden:
            db.execute("INSERT INTO archive24.hidden_entities (kind, value) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                       (kind, value))
        else:
            db.execute("DELETE FROM archive24.hidden_entities WHERE kind = %s AND value = %s", (kind, value))


def enrich_entities(progress=None):
    """Обновляет метаданные старых дел без переиндексации векторов."""
    ner.recognizer()
    count = 0
    with _connect() as db, db.cursor("entity_documents") as rows:
        db.execute("SELECT pg_advisory_xact_lock(%s)", (IMPORT_LOCK,))
        rows.execute("""
            SELECT d.id, array_agg(c.original ORDER BY c.position) AS chunks
            FROM archive24.documents d JOIN archive24.chunks c ON c.document_id = d.id
            GROUP BY d.id ORDER BY d.id
        """)
        for count, item in enumerate(rows, start=1):
            persons, places = ner.extract(item["chunks"])
            db.execute("UPDATE archive24.documents SET persons = %s, places = %s WHERE id = %s",
                       (persons, places, item["id"]))
            if progress is not None and count % 100 == 0:
                progress(count)
    return count
