from pathlib import Path

from sre_agent.evaluation.blind import audit_knowledge
from sre_agent.evaluation.retrieval import load_queries
from sre_agent.knowledge.chunks import load_chunks, load_manifest


ROOT = Path(__file__).resolve().parents[2]


def test_m2_corpus_preserves_m0_and_has_disjoint_held_out_queries():
    knowledge = ROOT / "knowledge"
    old = load_manifest(knowledge, "m0-v1")
    assert (knowledge / "versions/m2-v1.json").is_file(), "expanded M2 release is missing"
    release = load_manifest(knowledge, "m2-v1")
    assert 10 <= len(release.documents) <= 20
    assert set(old.documents) <= set(release.documents)
    chunks = tuple(load_chunks(knowledge, release.version, "database", None, lambda: None))
    refs = {chunk.ref.knowledge_ref for chunk in chunks}
    queries = ROOT / "evaluation/retrieval"
    held_out = load_queries(queries / "m2_queries.jsonl")
    dev = load_queries(queries / "dev_queries.jsonl") + load_queries(queries / "m2_dev_queries.jsonl")
    assert len(held_out) >= 20
    assert all(query.relevant <= refs for query in held_out)
    assert any(not query.relevant for query in held_out)
    assert {row.query.casefold() for row in held_out}.isdisjoint(row.query.casefold() for row in dev)
    assert audit_knowledge(knowledge)
