import argparse
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .batch_budget import BatchLedger, BudgetExceeded
from .blind import audit_knowledge, audit_observations, checked_file


ROOT = Path("/eval")
RESULT_FILES = {"batch.sqlite", "batch.sqlite-journal", "BARO.jsonl",
                *(f"{method}.jsonl{suffix}" for method in ("B1", "B2", "B2-ranked", "B3-keyword", "B3-hybrid")
                  for suffix in ("", ".part"))}


def check_boundary(role, root=ROOT):
    readable = {"runner": {"observations", "results"}, "scorer": {"answers", "results"}}[role]
    if {path.name for path in root.iterdir()} != readable:
        raise ValueError("unexpected evaluation mount")
    readonly = readable if role == "scorer" else {"observations"}
    for name in readable:
        actual = bool(os.statvfs(root / name).f_flag & os.ST_RDONLY)
        if actual != (name in readonly):
            raise ValueError(f"incorrect mount access for {name}")
    for path in (root / "results").iterdir():
        if path.name not in RESULT_FILES:
            raise ValueError("unexpected file in evaluation results mount")
        checked_file(path)
    if role == "runner":
        return {"role": role, "observations": audit_observations(root / "observations"),
                "knowledge": audit_knowledge(Path("/app/knowledge"))}
    if "SRE_MODEL_API_KEY" in os.environ:
        raise ValueError("model credential in scorer")
    if {path.name for path in (root / "answers").iterdir()} != {"labels.json", "provenance.json"}:
        raise ValueError("unexpected file in scorer answers mount")
    for path in (root / "answers").iterdir():
        checked_file(path)
    return {"role": role, "answers_readonly": True, "results_readonly": True}


def probe_ledger(results):
    settings = {"slots": ["interrupted", "over-budget"], "max_runs": 2, "max_total_cost_usd": "0.01"}
    with TemporaryDirectory(prefix=".ledger-probe-", dir=results) as scratch:
        path = Path(scratch) / "batch.sqlite"
        with BatchLedger(path, settings) as ledger:
            if not ledger.reserve("interrupted", "0.01"):
                raise ValueError("fresh probe reservation failed")
        with BatchLedger(path, settings) as ledger:
            if ledger.reserve("interrupted", "0.01") or ledger.records()["interrupted"].get("failure") != "interrupted":
                raise ValueError("probe reservation did not survive reopening")
            try:
                ledger.reserve("over-budget", "0.01")
            except BudgetExceeded:
                return True
            raise ValueError("probe cost limit not enforced")


def read_frozen_manifest(manifest, expected_sha256=None):
    if not os.statvfs(manifest).f_flag & os.ST_RDONLY:
        raise ValueError("the run manifest must be mounted read-only")
    raw = checked_file(manifest).read_bytes()
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest() != expected_sha256:
        raise ValueError("run manifest digest differs from the host selection; rebuild the runtime image")
    return json.loads(raw)


def verify_frozen_inputs(boundary, manifest, expected_sha256=None):
    frozen = read_frozen_manifest(manifest, expected_sha256)
    if (boundary["observations"] != frozen["observation_files"]
            or boundary["knowledge"] != frozen["reviewed_knowledge_files"]):
        raise ValueError("audited data differ from the frozen inputs")


def main():
    parser = argparse.ArgumentParser(description="Verify evaluation mounts from inside the selected container.")
    parser.add_argument("role", choices=("runner", "scorer"))
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--manifest-sha256")
    args = parser.parse_args()
    if args.manifest and args.role != "runner":
        parser.error("only the runner checks the frozen inputs")
    boundary = check_boundary(args.role)
    if args.role == "runner":
        if args.manifest:
            verify_frozen_inputs(boundary, args.manifest, args.manifest_sha256)
            boundary["frozen_inputs_match"] = True
        boundary["result_ledger_ok"] = probe_ledger(ROOT / "results")
    print(json.dumps(boundary, sort_keys=True))


if __name__ == "__main__":
    main()
