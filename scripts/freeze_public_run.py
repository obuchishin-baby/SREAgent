import argparse
import hashlib
import json
from pathlib import Path

from sre_agent.agent.model import PROMPT_VERSION
from sre_agent.domain.models import BudgetConfig

from download_public import ROOT


def freeze(split_bytes, audit):
    split_hash = hashlib.sha256(split_bytes).hexdigest()
    split = json.loads(split_bytes)
    if audit["split_sha256"] != split_hash or audit["case_count"] != len(split["test"]):
        raise ValueError("blind export differs from the frozen split")
    services = sorted(split["test_by_service"])
    faults = sorted(split["test_by_fault"])
    # Two distinct services per fault and two distinct fault groups per service.
    strata = {(service, faults[(index + offset) % len(faults)])
              for index, service in enumerate(services) for offset in (0, 1)}
    picked = {}
    for item in split["test"]:
        stratum = item["service"], item["fault"]
        if stratum in strata:
            picked.setdefault(stratum, item["case_id"])
    if len(picked) != 10:
        raise ValueError("invalid preselected M2 strata")
    case_ids = [case["case_id"] for case in split["test"]]
    slots = [f"{case_id}:{method}" for case_id in case_ids for method in ("B1", "B2")]
    return {
        "version": "re2-ob-m1-run-v1", "split_sha256": split_hash,
        "observation_files": audit["observation_files"], "reviewed_knowledge_files": audit["reviewed_knowledge_files"],
        "cases": case_ids, "slots": slots, "m2_subset": sorted(picked.values()),
        "model": "deepseek-flash", "provider": "deepseek", "prompt_version": PROMPT_VERSION,
        "knowledge_mode": "off", "alert_service": "frontend",
        "alert": "Online Boutique performance alert. Investigate the likely source using observed telemetry.",
        "budget": BudgetConfig(tool_attempts=24, tool_record_limit=6).model_dump(mode="json"),
        "baseline": {"reference": "RCAEval 1.7.0 BARO", "protocol": "same blind window; metrics only"},
        "max_runs": len(slots), "max_total_cost_usd": "5.00",
        "cost_basis": {"date": "2026-12-03", "currency": "USD",
                       "source": "https://api-docs.deepseek.com/quick_start/pricing/",
                       "input_per_million": "0.30", "output_per_million": "1.20",
                       "policy": "peak uncached upper estimate; unknown usage reserves full per-run cap",
                       "development_usage": "M0 v6 used 115407 reported tokens across seven synthetic runs"},
    }


def main():
    parser = argparse.ArgumentParser(description="Freeze the public model batch before viewing any scores.")
    parser.add_argument("--split", type=Path, default=ROOT / "evaluation/public/split.json")
    parser.add_argument("--audit", type=Path, default=ROOT / "artifacts/m1/public-test-v1/audit.json")
    parser.add_argument("--output", type=Path, default=ROOT / "evaluation/public/run_manifest.json")
    args = parser.parse_args()
    frozen = freeze(args.split.read_bytes(), json.loads(args.audit.read_text(encoding="utf-8")))
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(frozen, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
