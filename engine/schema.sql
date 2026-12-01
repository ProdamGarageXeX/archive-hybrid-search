CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS archive24;

CREATE TABLE IF NOT EXISTS archive24.sources (
    digest text PRIMARY KEY,
    name text NOT NULL,
    documents integer NOT NULL DEFAULT 0,
    chunks integer NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS archive24.documents (
    id text PRIMARY KEY,
    source_digest text NOT NULL REFERENCES archive24.sources(digest),
    title text NOT NULL,
    year integer,
    doc_type text NOT NULL,
    persons text[] NOT NULL,
    places text[] NOT NULL
);

CREATE TABLE IF NOT EXISTS archive24.chunks (
    document_id text NOT NULL REFERENCES archive24.documents(id) ON DELETE CASCADE,
    position integer NOT NULL,
    original text NOT NULL,
    terms tsvector NOT NULL,
    embedding vector(384) NOT NULL,
    PRIMARY KEY (document_id, position)
);

CREATE INDEX IF NOT EXISTS archive24_chunks_terms ON archive24.chunks USING gin (terms);
CREATE INDEX IF NOT EXISTS archive24_documents_year ON archive24.documents (year);

CREATE TABLE IF NOT EXISTS archive24.source_profiles (
    digest text PRIMARY KEY REFERENCES archive24.sources(digest) ON DELETE CASCADE,
    shingles bigint[] NOT NULL
);

CREATE TABLE IF NOT EXISTS archive24.hidden_entities (
    kind text NOT NULL CHECK (kind IN ('person', 'place')),
    value text NOT NULL,
    PRIMARY KEY (kind, value)
);
