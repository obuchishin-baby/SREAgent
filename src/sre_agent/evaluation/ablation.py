import argparse
import hashlib
import json
from decimal import Decimal, ROUND_UP
from pathlib import Path

from .blind import audit_knowledge
from .batch_budget import Price
from sre_agent.knowledge.embedding import DIMENSION, MODEL
from sre_agent.knowledge.hybrid import RANK_LIMIT, RRF_K
from sre_agent.knowledge.vector_index import MIN_SIMILARITY


def freeze_ablation(m1, knowledge):
    selected = m1["m2_subset"]
    if len(set(selected)) != len(selected) or len(selected) < 10 or not set(selected) <= set(m1["cases"]):
        raise ValueError("invalid preselected shared cases")
    release = "m2-v1"
    methods = {
        "B1": {"strategy": "B1", "knowledge_mode": "off", "knowledge_version": None},
        "B2": {"strategy": "B2", "knowledge_mode": "off", "knowledge_version": None},
        "B3-keyword": {"strategy": "B2", "knowledge_mode": "keyword", "knowledge_version": release},
        "B3-hybrid": {"strategy": "B2", "knowledge_mode": "hybrid", "knowledge_version": release},
    }
    slots = [f"{case}:{method}:{repeat}" for case in selected for method in methods for repeat in range(1, 4)]
    budget = m1["budget"]
    pricing = m1["cost_basis"]
    price = Price(pricing["input_per_million"], pricing["output_per_million"])
    per_run = price.upper_bound(budget["input_tokens"], budget["output_tokens"], budget["generation_requests"])
    maximum = (per_run * len(slots)).quantize(Decimal(".01"), rounding=ROUND_UP)
    return {
        "version": "re2-ob-m2-ablation-v1",
        "parent_manifest_sha256": hashlib.sha256(json.dumps(m1, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
        "cases": selected, "methods": methods, "repeats": 3, "slots": slots,
        "observation_files": m1["observation_files"], "reviewed_knowledge_files": audit_knowledge(knowledge),
        "model": m1["model"], "prompt_version": m1["prompt_version"], "budget": m1["budget"],
        "provider": m1["provider"], "alert_service": m1["alert_service"], "alert": m1["alert"],
        "cost_basis": pricing, "max_runs": len(slots), "max_total_cost_usd": str(maximum),
        "embedding": {"model": MODEL, "dimension": DIMENSION, "cost_usd": 0, "index": "exact pgvector cosine",
                      "rrf_k": RRF_K, "rank_limit": RANK_LIMIT, "minimum_cosine_similarity": MIN_SIMILARITY},
    }


def main():
    parser = argparse.ArgumentParser(description="Freeze the preselected repeated M2 ablation manifest.")
    parser.add_argument("--m1", type=Path, default=Path("evaluation/public/run_manifest.json"))
    parser.add_argument("--knowledge", type=Path, default=Path("knowledge"))
    parser.add_argument("--output", type=Path, default=Path("evaluation/public/ablation_manifest.json"))
    options = parser.parse_args()
    result = freeze_ablation(json.loads(options.m1.read_text(encoding="utf-8")), options.knowledge)
    with options.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
