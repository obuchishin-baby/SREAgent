"""Re-score saved development runs against isolated records, without model calls."""

import argparse
import json
import sqlite3
from pathlib import Path

from sre_agent.domain.models import SourceRecord
from sre_agent.evaluation.lab_pair import score_saved_run as score_local
from sre_agent.evaluation.ops_lite import score_saved_run as score_external
from sre_agent.evaluation.stages import IsolatedSupport, score_stages


ROOT = Path(__file__).resolve().parents[1]


def records(path):
    with path.open("rb") as stream:
        for line in stream:
            if line.strip():
                yield SourceRecord.model_validate_json(line).model_dump(mode="json")


def ledger_rows(path):
    with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True) as db:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError(f"invalid SQLite ledger: {path}")
        return [(slot, json.loads(payload)) for slot, payload in db.execute(
            "SELECT slot, result FROM attempts ORDER BY slot") if payload is not None]


def local_audit(case, answers):
    answer = json.loads((answers / f"{case}.json").read_bytes())
    pair_audit = json.loads((answers / "pair-audit.json").read_bytes())
    source = answers / "records/local-lab-102"
    verified = {}
    for modality in ("metrics", "logs", "diagnostics"):
        for record in records(source / f"{modality}.jsonl"):
            verified[(f"snapshot:{case}:{modality}", record["source_record_id"])] = record
    ids = {key[1]: key for key in verified}
    alternatives = tuple(frozenset(ids[source_id] for source_id in group)
                         for group in pair_audit["support_sets"])
    return IsolatedSupport("applicable", alternatives, frozenset({answer["entity"]}), verified,
                           allowed_granularities=frozenset({"mechanism"}))


def external_audit(case, answers, source_audit, pair_audit):
    full_case = {"external-201": "external-201", "external-203": "external-201",
                 "external-204": "external-204", "external-205": "external-204"}.get(case)
    if full_case is None:
        return IsolatedSupport("unknown", (), frozenset(), {})
    if full_case == "external-201":
        reviewed = next(item for item in source_audit["cases"] if item["case_id"] == full_case)
    else:
        reviewed = pair_audit["supplement_group"]["source_audit"]
        if reviewed["case_id"] != full_case:
            raise ValueError("supplementary source audit is for a different case")
    answer = json.loads((answers / f"{case}.json").read_bytes())
    needed = {source_id for item in reviewed["independently_valid_support_sets"]
              for source_id in item["records"]}
    verified = {}
    for record in records(answers / "traces" / f"{full_case}.jsonl"):
        if record["source_record_id"] in needed:
            verified[(f"snapshot:{case}:traces", record["source_record_id"])] = record
    alternatives = tuple(frozenset((f"snapshot:{case}:traces", source_id)
                                   for source_id in item["records"])
                         for item in reviewed["independently_valid_support_sets"])
    if len(verified) != len(needed):
        raise ValueError("independently reviewed external source records are missing")
    required_edges = {(item["source"], item["target"]): frozenset(
        (f"snapshot:{case}:traces", source_id) for source_id in item["records"])
        for item in reviewed["independently_valid_support_sets"]}
    return IsolatedSupport("applicable", alternatives, frozenset(answer["root_services"]),
                           verified, required_edges=required_edges)


def replay(root):
    frozen = root / "artifacts/m2/frozen-inputs"
    external_answers = frozen / "holdout/answers"
    local_answers = frozen / "local/answers"
    source_audit = json.loads((root / "artifacts/m2/candidate-review-holdout/source-audit.json").read_bytes())
    pair_audit = json.loads((external_answers / "pair-audit.json").read_bytes())
    runs = []
    for filename, group in (("connection-lifecycle-v4.sqlite", "local"),
                            ("holdout-baseline-v3.sqlite", "external"),
                            ("holdout-feedback-v3.sqlite", "external")):
        for slot, row in ledger_rows(root / "repro/evaluation-ledgers" / filename):
            case = slot.split(":", 1)[0]
            if group == "local":
                answer = json.loads((local_answers / f"{case}.json").read_bytes())
                raw = [record for modality in ("metrics", "logs", "diagnostics")
                       for record in records(local_answers / "records" / case / f"{modality}.jsonl")]
                scored = score_local(answer, row, raw)
                audit = local_audit(case, local_answers)
            else:
                answer = json.loads((external_answers / f"{case}.json").read_bytes())
                raw = records(external_answers / "traces" / f"{case}.jsonl")
                scored = score_external(answer, row, raw, publication=True)
                audit = external_audit(case, external_answers, source_audit, pair_audit)
            stages = score_stages(row, audit)
            runs.append({"slot": slot, "ledger": filename, "case": case, "method": slot.split(":")[1],
                         "observed_development_run": True, "saved_status": row["status"],
                         "independent_score": scored, "stage_review": stages})
    return {"version": "frozen-stage-replay-v1", "model_api_calls": 0,
            "positions": len(runs), "runs": runs,
            "limitations": ["Old runs did not record complete model request messages; context visibility is not recorded.",
                            "Source audits are isolated in the external source audit and frozen pair audit."]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = replay(args.root)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                           encoding="utf-8")
    print(json.dumps({"positions": output["positions"], "output": str(args.output)}))


if __name__ == "__main__":
    main()
