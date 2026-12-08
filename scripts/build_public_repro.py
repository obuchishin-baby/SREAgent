"""Build the small, allowlisted connection-lifecycle reproduction fixture.

The input is the ignored local experiment. The output is safe to review in Git.
No raw model transcript, SQLite database, credential, or frozen archive is copied.
"""

from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "artifacts/m2/candidate-evidence-review-dev"
DEST = ROOT / "repro/connection-lifecycle"
CASES = ("local-lab-101", "local-lab-102")
MODALITIES = ("metrics", "logs", "diagnostics")
CONTENT_FIELDS = frozenset({
    "request_id", "connection_id", "held_ms", "query_id", "pool_id",
    "checked_out", "lifecycle_events_complete", "event", "signal", "value", "capacity",
})
RESULT_FIELDS = (
    "case_id", "initial_raw_status", "reviewed_raw_status", "model_abstained",
    "publisher_blocked", "published", "supported_mechanism", "failed",
)


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    if not SOURCE.exists():
        raise SystemExit("Local ignored experiment is unavailable; use the checked-in fixture.")
    for case in CASES:
        for modality in MODALITIES:
            src = SOURCE / "observations" / case / f"{modality}.jsonl"
            records = []
            for line in src.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)
                content = item["content"]
                if set(content) - (CONTENT_FIELDS | {"backend_pid"}):
                    raise ValueError(f"Unexpected content field in {src}")
                if set(item) - {"source_record_id", "entity", "event_time", "content", "original_location"}:
                    raise ValueError(f"Unexpected record field in {src}")
                records.append({
                    "source_record_id": item["source_record_id"],
                    "entity": item["entity"],
                    "event_time": item["event_time"],
                    "content": {key: content[key] for key in content if key in CONTENT_FIELDS},
                })
            dest = DEST / "observations" / case / f"{modality}.jsonl"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records), encoding="utf-8")

    manifest = json.loads((SOURCE / "observations/manifest.json").read_text(encoding="utf-8"))
    write_json(DEST / "observations/manifest.json", manifest)
    pair = json.loads((SOURCE / "answers/pair-audit.json").read_text(encoding="utf-8"))
    write_json(DEST / "expected.json", {
        "cases": {case: {"variant": pair["cases"][case]["variant"]} for case in CASES},
        "removed_record_ids": [row["source_record_id"] for row in pair["only_difference"]["removed_records"]],
        "support_sets": pair["support_sets"],
        "independent_groups": 1,
    })
    scores = json.loads((ROOT / "artifacts/m2/candidate-evidence-review-v4-live-scores/scores.json").read_text(encoding="utf-8"))
    write_json(DEST / "recorded-outcome.json", [
        {key: item[key] for key in RESULT_FIELDS} for item in scores["B2"]
    ])


if __name__ == "__main__":
    main()
