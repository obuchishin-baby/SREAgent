from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_held_out_queries_and_offline_result():
    from sre_agent.evaluation.retrieval import evaluate, load_queries

    directory = ROOT / "evaluation" / "retrieval"
    held_out = load_queries(directory / "queries.jsonl")
    dev = load_queries(directory / "dev_queries.jsonl")
    assert len(held_out) >= 12
    assert {row.query_id for row in held_out}.isdisjoint(row.query_id for row in dev)
    assert {row.query for row in held_out}.isdisjoint(row.query for row in dev)
    report = evaluate(ROOT / "knowledge", held_out, knowledge_version="m0-v1", k=3)
    assert report["relevant_queries"] > 0
    assert report["no_match_queries"] > 0
    assert report["recall_at_k"] >= 0.75
    assert report["mrr_at_k"] >= 0.75
    assert report["no_match_empty_rate"] == 1
    assert len(report["queries"]) == len(held_out)
    assert all(row["status"] in {"ok", "empty"} for row in report["queries"])


def test_metrics_use_all_relevant_sections_and_first_reciprocal_rank():
    from sre_agent.evaluation.retrieval import relevance_scores

    assert relevance_scores(("x", "a", "c"), {"a", "b", "c"}) == (pytest.approx(2 / 3), 0.5)
    assert relevance_scores((), {"a"}) == (0.0, 0.0)
