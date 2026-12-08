"""Offline checks for the published full/removed evidence pair."""

import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
EXPECTED = json.loads((HERE / "expected.json").read_text(encoding="utf-8"))


def load(case: str, modality: str) -> list[dict]:
    path = HERE / "observations" / case / f"{modality}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def main() -> None:
    cases = EXPECTED["cases"]
    full = next(case for case, data in cases.items() if data["variant"] == "full")
    removed = next(case for case, data in cases.items() if data["variant"] == "removed")
    modalities = ("metrics", "logs", "diagnostics")
    full_data = {modality: load(full, modality) for modality in modalities}
    removed_data = {modality: load(removed, modality) for modality in modalities}
    assert full_data["metrics"] == removed_data["metrics"]
    assert full_data["logs"] == removed_data["logs"]
    full_ids = {r["source_record_id"] for records in full_data.values() for r in records}
    removed_ids = {r["source_record_id"] for records in removed_data.values() for r in records}
    assert full_ids - removed_ids == set(EXPECTED["removed_record_ids"])
    assert not removed_ids - full_ids
    assert all(set(support) <= full_ids for support in EXPECTED["support_sets"])
    assert all(not set(support) <= removed_ids for support in EXPECTED["support_sets"])
    states = [r for r in full_data["diagnostics"] if r["source_record_id"] in full_ids - removed_ids]
    assert all(r["content"].get("checked_out") is True and
               r["content"].get("lifecycle_events_complete") is True for r in states)
    outcomes = {row["case_id"]: row for row in json.loads((HERE / "recorded-outcome.json").read_text(encoding="utf-8"))}
    assert outcomes[full]["reviewed_raw_status"] == "supported" and outcomes[full]["supported_mechanism"]
    assert outcomes[removed]["reviewed_raw_status"] == "insufficient_evidence" and outcomes[removed]["model_abstained"]
    assert all(row["failed"] == 0 for row in outcomes.values())
    print("PASS: full case has linked evidence; removed case lacks the decisive state records.")
    print("Recorded model result: full=supported, removed=insufficient_evidence.")


if __name__ == "__main__":
    main()
