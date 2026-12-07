CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

CREATE TABLE IF NOT EXISTS runbook_vectors (
    release text NOT NULL,
    model text NOT NULL,
    ref text NOT NULL,
    digest text NOT NULL,
    embedding vector(512) NOT NULL,
    PRIMARY KEY (release, model, ref)
);
