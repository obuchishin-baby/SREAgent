import argparse
import os
from hashlib import sha256
from math import ceil
from pathlib import Path
from time import monotonic

import psycopg

from .chunks import document_chunks, load_manifest
from .embedding import MODEL, LocalEmbedding


MIN_SIMILARITY = 0.30
TOP_K = 20


def _text(chunk):
    return f"{chunk.title}\n{chunk.text}"


def _digest(chunk):
    return sha256(_text(chunk).encode()).hexdigest()


def _vector(values):
    return "[" + ",".join(map(str, values)) + "]"


class PgVectorIndex:
    def __init__(self, dsn):
        self._dsn = dsn
        self._embedder = LocalEmbedding()

    def build(self, root, release):
        manifest = load_manifest(root.resolve(), release)
        chunks = [chunk for doc in manifest.documents
                  if doc.kind == "generic_runbook" and doc.review_status == "reviewed" and doc.reviewer
                  for chunk in document_chunks(root.resolve(), doc, "generic")]
        vectors = self._embedder.embed([_text(chunk) for chunk in chunks])
        migration = Path(__file__).resolve().parents[3] / "migrations/002_vectors.sql"
        with psycopg.connect(self._dsn, connect_timeout=5) as db:
            db.execute("SELECT pg_advisory_xact_lock(9102)")
            db.execute(migration.read_text(encoding="utf-8"))
            db.execute("DELETE FROM runbook_vectors WHERE release=%s AND model=%s", (release, MODEL))
            with db.cursor() as cursor:
                cursor.executemany(
                    "INSERT INTO runbook_vectors VALUES (%s,%s,%s,%s,%s::vector)",
                    [(release, MODEL, chunk.ref.knowledge_ref, _digest(chunk), _vector(vector))
                     for chunk, vector in zip(chunks, vectors, strict=True) if any(vector)],
                )
        return sum(any(vector) for vector in vectors)

    def search(self, release, chunks, query, *, deadline):
        candidates = {chunk.ref.knowledge_ref: chunk for chunk in chunks}
        query_vector, = self._embedder.embed([query])
        if not candidates or not any(query_vector):
            return []
        if not self._dsn:
            raise OSError("vector database is not configured")
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        with psycopg.connect(self._dsn, connect_timeout=ceil(remaining)) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            db.execute("SELECT set_config('statement_timeout', %s, true)", (str(max(1, int(remaining * 1000))),))
            stored = dict(db.execute(
                "SELECT ref,digest FROM runbook_vectors WHERE release=%s AND model=%s AND ref=ANY(%s)",
                (release, MODEL, list(candidates)),
            ).fetchall())
            if stored != {ref: _digest(chunk) for ref, chunk in candidates.items()}:
                raise ValueError("missing or stale vectors in the pinned release")
            rows = db.execute("""
                SELECT ref, embedding <=> %s::vector AS distance
                FROM runbook_vectors WHERE release=%s AND model=%s AND ref=ANY(%s)
                ORDER BY distance, ref LIMIT %s
            """, (_vector(query_vector), release, MODEL, list(candidates), TOP_K)).fetchall()
        return [candidates[ref] for ref, distance in rows if distance <= 1 - MIN_SIMILARITY]


def main():
    parser = argparse.ArgumentParser(description="Build the pinned runbook vector index in PostgreSQL.")
    parser.add_argument("--root", type=Path, default=Path("knowledge"))
    parser.add_argument("--release", default="m2-v1")
    args = parser.parse_args()
    dsn = os.getenv("SRE_VECTOR_DATABASE_URL")
    if not dsn:
        parser.error("set SRE_VECTOR_DATABASE_URL for the knowledge index database")
    print(PgVectorIndex(dsn).build(args.root, args.release))


if __name__ == "__main__":
    main()
