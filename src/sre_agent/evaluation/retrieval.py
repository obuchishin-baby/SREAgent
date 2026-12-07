"""Offline, section-level BM25 evaluation for a pinned runbook release."""

import argparse
import json
import os
from collections import Counter
from collections.abc import Sequence, Set
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from time import perf_counter

from sre_agent.domain.models import BudgetConfig, RunContext, RunInput, Text, ToolStatus
from sre_agent.tools.runbooks import RunbookQuery, RunbookSearch


class JudgedQuery(RunbookQuery):
    query_id: Text
    relevant: frozenset[Text]


def load_queries(path: Path) -> tuple[JudgedQuery, ...]:
    rows = tuple(
        JudgedQuery.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    )
    if not rows or len({row.query_id for row in rows}) != len(rows):
        raise ValueError("query set must be nonempty with unique IDs")
    return rows


def relevance_scores(ranking: Sequence[str], relevant: Set[str]) -> tuple[float, float]:
    recall = len(relevant.intersection(ranking)) / len(relevant)
    reciprocal_rank = next(
        (1 / rank for rank, section in enumerate(ranking, start=1) if section in relevant), 0.0,
    )
    return recall, reciprocal_rank


def evaluate(
    root: Path, queries: Sequence[JudgedQuery], *, knowledge_version: str, k: int = 3, vector_index=None,
) -> dict:
    if not queries:
        raise ValueError("query set must be nonempty")
    if vector_index is None:
        search = RunbookSearch(root, max_hits=k)
    else:
        from sre_agent.knowledge.hybrid import HybridRunbookSearch

        search = HybridRunbookSearch(root, vector_index, max_hits=k)
    budget = BudgetConfig(tool_record_limit=k)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    relevant_scores = []
    no_match_empty = []
    statuses: Counter[str] = Counter()
    for item in queries:
        query = RunbookQuery(query=item.query, service=item.service, version=item.version)
        context = RunContext(
            run_id=item.query_id, dataset_snapshot_id="retrieval-offline",
            allowed_services={item.service}, software_version="unknown",
            knowledge_version=knowledge_version, budget=budget,
            request=RunInput(
                alert_service=item.service, alert="Offline retrieval evaluation",
                window_start=start, window_end=start + timedelta(minutes=1),
            ),
        )
        started = perf_counter()
        result = search.search(context, query)
        elapsed_ms = (perf_counter() - started) * 1000
        ranking = tuple(ref.knowledge_ref for ref in result.knowledge_refs)
        statuses[result.status.value] += 1
        row = {
            "query_id": item.query_id,
            **query.model_dump(),
            "status": result.status.value,
            "error": result.error,
            "returned_count": result.returned_count,
            "mode": result.mode, "vector_status": result.vector_status, "embedding_calls": result.embedding_calls,
            "embedding_cost_usd": result.embedding_cost_usd,
            "truncated": result.truncated,
            "elapsed_ms": elapsed_ms,
            "ranking": [
                {"ref": hit.ref.knowledge_ref, "score": hit.score, "path": hit.path,
                 "line": hit.line, "source": hit.source, "applicability": hit.applicability}
                for hit in result.hits
            ],
            "relevant": sorted(item.relevant),
        }
        if item.relevant:
            recall, rr = relevance_scores(ranking, item.relevant)
            relevant_scores.append((recall, rr))
            row.update(recall_at_k=recall, reciprocal_rank_at_k=rr)
        else:
            is_empty = result.status == ToolStatus.EMPTY
            no_match_empty.append(is_empty)
            row["correctly_empty"] = is_empty
        rows.append(row)
    return {
        "mode": "keyword" if vector_index is None else "hybrid",
        "algorithm": "BM25" if vector_index is None else "BM25 + pgvector cosine + RRF",
        "fallback_queries": sum(row["mode"] == "keyword_fallback" for row in rows),
        "embedding_calls": sum(row["embedding_calls"] for row in rows),
        "embedding_cost_usd": sum(row["embedding_cost_usd"] or 0 for row in rows),
        "knowledge_version": knowledge_version,
        "k": k,
        "relevant_queries": len(relevant_scores),
        "recall_at_k": mean(score[0] for score in relevant_scores) if relevant_scores else None,
        "mrr_at_k": mean(score[1] for score in relevant_scores) if relevant_scores else None,
        "no_match_queries": len(no_match_empty),
        "no_match_empty_rate": mean(no_match_empty) if no_match_empty else None,
        "statuses": dict(statuses),
        "queries": rows,
        "limitations": "This small labeled query set measures offline ranking for one corpus release.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--queries", type=Path, required=True)
    parser.add_argument("--knowledge-version", required=True)
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--mode", choices=("keyword", "hybrid"), default="keyword")
    args = parser.parse_args()
    if args.k <= 0:
        parser.error("--k must be positive")
    index = None
    if args.mode == "hybrid":
        from sre_agent.knowledge.vector_index import PgVectorIndex

        dsn = os.getenv("SRE_VECTOR_DATABASE_URL")
        if not dsn:
            parser.error("set SRE_VECTOR_DATABASE_URL for hybrid evaluation")
        index = PgVectorIndex(dsn)
    report = evaluate(args.root, load_queries(args.queries), knowledge_version=args.knowledge_version,
                      k=args.k, vector_index=index)
    print(json.dumps(report, indent=2))
    return int(bool(report["statuses"].keys() - {"ok", "empty"}))


if __name__ == "__main__":
    raise SystemExit(main())
