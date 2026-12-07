import argparse
import hashlib
import json
from datetime import date
from decimal import Decimal, ROUND_UP
from pathlib import Path

from sre_agent.evaluation.ablation import freeze_ablation
from sre_agent.evaluation.batch_budget import Price


def revise(original, knowledge, checked_date):
    if original["version"] != "re2-ob-m1-run-v1" or original["model"] != "deepseek-flash":
        raise ValueError("expected the original DeepSeek Flash M1 manifest")
    budget = original["budget"] | {"input_tokens": 24000}
    pricing = original["cost_basis"] | {"date": checked_date}
    price = Price(pricing["input_per_million"], pricing["output_per_million"])
    reserve = price.upper_bound(budget["input_tokens"], budget["output_tokens"], budget["generation_requests"])
    cap = (reserve * len(original["slots"])).quantize(Decimal(".01"), rounding=ROUND_UP)
    parent = hashlib.sha256(json.dumps(original, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    revised = original | {
        "version": "re2-ob-m1-run-v2", "parent_manifest_sha256": parent, "budget": budget,
        "cost_basis": pricing, "max_total_cost_usd": str(cap),
        "revision_note": "Input envelope verified on development cases. Original public test outcomes were already observed.",
    }
    return revised, freeze_ablation(revised, knowledge) | {"version": "re2-ob-m2-ablation-v2"}


def main():
    parser = argparse.ArgumentParser(description="Freeze revised M1 and M2 manifests at verified unchanged rates.")
    parser.add_argument("--pricing-date", type=date.fromisoformat, required=True)
    args = parser.parse_args()
    folder = Path("evaluation/public")
    original = json.loads((folder / "run_manifest.json").read_bytes())
    manifests = revise(original, Path("knowledge"), args.pricing_date.isoformat())
    outputs = [folder / "run_manifest_v2.json", folder / "ablation_manifest_v2.json"]
    if any(path.exists() for path in outputs):
        parser.error("revised manifests already exist")
    for path, manifest in zip(outputs, manifests, strict=True):
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(manifest, indent=2) + "\n")
        print(f"{path}: {len(manifest['slots'])} slots, USD {manifest['max_total_cost_usd']}")


if __name__ == "__main__":
    main()
