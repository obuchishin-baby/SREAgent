import json
import os
from importlib.util import find_spec
from pathlib import Path
from time import monotonic
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from sre_agent.domain.models import RunContext, RunInput
from sre_agent.evaluation.blind import audit_knowledge
from sre_agent.tools.runbooks import RunbookQuery


ROOT = Path(__file__).resolve().parents[2]


def test_expanding_knowledge_preserves_frozen_m1_hashes():
    manifest = json.loads((ROOT / "evaluation/public/run_manifest.json").read_text(encoding="utf-8"))
    assert audit_knowledge(ROOT / "knowledge", release="m0-v1") == manifest["reviewed_knowledge_files"]


def test_hybrid_filters_before_vector_search_and_reports_fallback():
    assert find_spec("sre_agent.knowledge.hybrid"), "hybrid retrieval is missing"
    from sre_agent.knowledge.hybrid import HybridRunbookSearch

    context = RunContext(
        run_id="test", dataset_snapshot_id="snap", software_version="1.0.0",
        allowed_services=["database"], knowledge_version="m2-v1",
        request=RunInput(alert_service="database", alert="latency", window_start=1705348800, window_end=1705348860),
    )
    class VectorStore:
        def __init__(self, fail=False):
            self.fail = fail

        def search(self, release, chunks, query, *, deadline):
            if self.fail:
                raise OSError("vector store unavailable")
            assert release == "m2-v1" and all(chunk.ref.document_id != "foreign" for chunk in chunks)
            selected = next(chunk for chunk in chunks if chunk.ref.document_id == "query-stats")
            return [selected]

    query = RunbookQuery(service="database", query="statement counter statistics")
    hit = HybridRunbookSearch(ROOT / "knowledge", VectorStore()).search(context, query)
    assert hit.mode == "hybrid" and hit.status == "ok" and hit.embedding_calls == 1 and hit.embedding_cost_usd == 0
    fallback = HybridRunbookSearch(ROOT / "knowledge", VectorStore(fail=True)).search(context, query)
    assert fallback.mode == "keyword_fallback" and fallback.vector_status == "error"
    assert fallback.hits and not fallback.evidence_ids


def test_offline_hybrid_retrieval_records_fallbacks_and_embedding_usage():
    from sre_agent.evaluation.retrieval import JudgedQuery, evaluate

    class Offline:
        def search(self, *args, **kwargs):
            raise OSError("offline")

    report = evaluate(ROOT / "knowledge", [
        JudgedQuery(query_id="test", service="database", query="statement statistics",
                    relevant={"query-stats@1.0.0#deltas"}),
    ], knowledge_version="m2-v1", vector_index=Offline())
    assert report["mode"] == "hybrid" and report["fallback_queries"] == 1
    assert report["embedding_calls"] == 1 and report["embedding_cost_usd"] == 0


def test_hybrid_is_a_valid_frozen_worker_mode(monkeypatch):
    from sre_agent.settings import trusted_settings

    monkeypatch.setenv("SRE_KNOWLEDGE_MODE", "hybrid")
    monkeypatch.delenv("SRE_KNOWLEDGE_VERSION", raising=False)
    settings = trusted_settings()
    assert settings["knowledge_mode"] == "hybrid" and settings["knowledge_version"] == "m2-v1"


@pytest.mark.integration
def test_pgvector_indexes_the_pinned_corpus_and_respects_the_filtered_set():
    assert find_spec("sre_agent.knowledge.vector_index"), "pgvector index is missing"
    from sre_agent.knowledge.chunks import load_chunks
    from sre_agent.knowledge.vector_index import PgVectorIndex

    dsn = os.getenv("SRE_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("isolated PostgreSQL is required")
    schema = f"m2_vectors_{uuid4().hex}"
    name = sql.Identifier(schema)
    with psycopg.connect(dsn, autocommit=True) as database:
        database.execute(sql.SQL("CREATE SCHEMA {}").format(name))
        try:
            index = PgVectorIndex(make_conninfo(dsn, options=f"-c search_path={schema},public"))
            index.build(ROOT / "knowledge", "m2-v1")
            chunks = list(load_chunks(ROOT / "knowledge", "m2-v1", "database", None, lambda: None))
            applicable = [chunk for chunk in chunks if chunk.ref.document_id == "query-stats"]
            result = index.search("m2-v1", applicable, "Compare statement counters between snapshots",
                                  deadline=monotonic() + 10)
            assert result and result[0].ref.section == "deltas"
            assert {chunk.ref.document_id for chunk in result} == {"query-stats"}
        finally:
            database.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(name))
