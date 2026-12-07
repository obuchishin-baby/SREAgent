import argparse
import json
import os
from functools import partial
from importlib.metadata import version
from pathlib import Path
from time import monotonic

from sre_agent.evaluation.baselines import public_baro
from sre_agent.evaluation.blind import audit_observations, checked_file
from sre_agent.evaluation.isolation import ROOT, check_boundary, read_frozen_manifest


IMPLEMENTATION = "1.7.0"
PROTOCOL = "same blind window; metrics only; RCAEval preprocessing"


def run_cases(root, cases, output, rank_case, digest=None):
    identity = {"method": "BARO", "implementation": IMPLEMENTATION, "protocol": PROTOCOL}
    if digest is not None:
        identity["manifest_sha256"] = digest
    resume = digest is not None and output.exists()
    saved = 0
    if resume:
        with checked_file(output).open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                if (not line.endswith("\n") or saved >= len(cases) or row.get("case_id") != cases[saved]["case_id"]
                        or any(row.get(key) != value for key, value in identity.items())
                        or row.get("status") not in {"completed", "failed"} or row.get("cost_usd") != 0
                        or not isinstance(row.get("ranks"), list) or not all(isinstance(rank, str) for rank in row["ranks"])):
                    raise ValueError("existing BARO rows do not match the frozen batch; original file retained")
                saved += 1
    if resume and saved == len(cases):
        return
    with output.open("a" if resume else "x", encoding="utf-8", newline="\n") as stream:
        for case in cases[saved:]:
            started = monotonic()
            result = identity | {"case_id": case["case_id"], "cost_usd": 0}
            try:
                result.update(status="completed", ranks=rank_case(root, case))
            except Exception as error:
                result.update(status="failed", ranks=[], failure=type(error).__name__)
            result["elapsed_seconds"] = monotonic() - started
            stream.write(json.dumps(result, allow_nan=False) + "\n")
            stream.flush()


def main():
    parser = argparse.ArgumentParser(description="Run the installed upstream BARO implementation on blind metrics.")
    parser.add_argument("--observations", type=Path, default=ROOT / "observations")
    parser.add_argument("--output", type=Path, default=ROOT / "results/BARO.jsonl")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--manifest-sha256")
    args = parser.parse_args()
    if version("RCAEval") != IMPLEMENTATION:
        parser.error("the baseline is pinned to RCAEval 1.7.0")
    if bool(args.manifest) != bool(args.manifest_sha256):
        parser.error("supply both the frozen manifest and its SHA-256")
    if args.manifest:
        if (args.observations != ROOT / "observations" or args.output != ROOT / "results/BARO.jsonl"
                or {"SRE_MODEL_API_KEY", "SRE_VECTOR_DATABASE_URL"} & os.environ.keys()):
            parser.error("formal BARO requires isolated mounts and no model or database credentials")
        frozen = read_frozen_manifest(args.manifest, args.manifest_sha256)
        boundary = check_boundary("runner")
        if (boundary["observations"] != frozen["observation_files"] or boundary["knowledge"] != frozen["reviewed_knowledge_files"]
                or frozen.get("baseline") != {"reference": "RCAEval 1.7.0 BARO", "protocol": "same blind window; metrics only"}):
            parser.error("BARO inputs or protocol differ from the frozen M1 selection")
    else:
        audit_observations(args.observations)
    cases = json.loads((args.observations / "manifest.json").read_bytes())["cases"]
    if args.manifest and [case["case_id"] for case in cases] != frozen["cases"]:
        parser.error("BARO cases differ from the frozen M1 selection")
    from RCAEval.e2e.baro import baro

    run_cases(args.observations, cases, args.output, partial(public_baro, method=baro), args.manifest_sha256)


if __name__ == "__main__":
    main()
