"""Run and independently score a blinded local connection-lifecycle pair."""

import argparse
import json
import os
from decimal import Decimal
from pathlib import Path

from sre_agent.agent.model import DeepSeekConfig, DeepSeekModel
from sre_agent.domain.models import BudgetConfig, SourceRecord
from sre_agent.tools.snapshots import SnapshotReader

from .batch_budget import BatchLedger, Price
from .campaign_budget import reserve_stage_slot
from .lab_diagnostics import diagnose_case
from .ops_batch import probe
from .public_batch import _write_results


def run_batch(manifest, reader, directory, model, *, campaign=None,
              campaign_stage_id=None, campaign_phase=None):
    if (campaign is None) != (campaign_stage_id is None) or (
            campaign is None and campaign_phase is not None) or (
            campaign is not None and campaign_phase is None):
        raise ValueError("campaign, stage ID and phase must be supplied together")
    if 'cumulative_estimate_cap_usd' in manifest:
        prior = Decimal(manifest.get('previous_estimated_usd', '0'))
        cap = Decimal(manifest['cumulative_estimate_cap_usd'])
        batch = Decimal(manifest['max_total_cost_usd'])
        if not all(value.is_finite() for value in (prior, cap, batch)) or prior < 0 or prior + batch > cap:
            raise ValueError('batch exceeds the cumulative cost cap')
    if manifest["methods"] != ["B2"]:
        raise ValueError("the lifecycle pair requires independent dynamic investigation")
    slots = {f"{case_id}:B2:1": (case_id, "B2", 1) for case_id in manifest["cases"]}
    if list(slots) != manifest["slots"]:
        raise ValueError("slots differ from frozen manifest")
    budget = BudgetConfig.model_validate(manifest["budget"])
    price = Price(**manifest["price"])
    reserve = price.upper_bound(budget.input_tokens, budget.output_tokens, budget.generation_requests)
    if campaign is not None:
        campaign.register_stage(campaign_stage_id, campaign_phase, manifest)
    with BatchLedger(directory / "batch.sqlite", manifest) as ledger:
        for slot, (case_id, method, _) in slots.items():
            admitted = (ledger.reserve(slot, reserve) if campaign is None else
                        reserve_stage_slot(campaign, ledger, campaign_stage_id, slot, reserve))
            if not admitted:
                continue
            try:
                row = diagnose_case(reader, case_id, method, model, budget=budget,
                                    evidence_review=manifest.get('evidence_review', False))
                attempts = row["model_attempts"]
                usage = [attempt["usage"] for attempt in attempts if attempt["usage"] is not None]
                row.update(
                    input_tokens=sum(item["input_tokens"] for item in usage),
                    output_tokens=sum(item["output_tokens"] for item in usage),
                    unknown_usage_attempts=len(attempts) - len(usage),
                    tool_attempts=sum(event["kind"] == "check" for event in row["events"]),
                )
                cost = None if row["unknown_usage_attempts"] else price.upper_bound(
                    row["input_tokens"], row["output_tokens"])
            except Exception as error:
                row = {"status": "failed", "failure": type(error).__name__}
                cost = None
            row.update(cost_usd=None, estimated_cost_upper_usd=float(cost) if cost is not None else None)
            ledger.finish(slot, row, cost=cost)
            if campaign is not None:
                campaign.finish(campaign_stage_id, slot, cost=cost)
        records = ledger.records()
        _write_results(directory, slots, records, manifest["methods"])
        return {"finished": len(records), "expected": len(slots),
                "failed": sum(row["status"] == "failed" for row in records.values()),
                "reserved_or_estimated_usd": str(ledger.reserved_or_known_cost())}


def score_saved_run(answer, row, raw_records):
    originals = {record.source_record_id: record for record in map(SourceRecord.model_validate, raw_records)}
    references = {}
    invalid = set()
    for event in row.get("events", []):
        result = event.get("result") or {}
        if result.get("status") != "ok":
            continue
        for ref, payload in zip(result.get("evidence_ids", []), result.get("records", [])):
            record = SourceRecord.model_validate(payload)
            if originals.get(record.source_record_id) != record:
                invalid.add(ref)
            else:
                references[ref] = record.source_record_id
    findings = [finding for finding in (row.get("report") or {}).get("findings", [])
                if finding.get("status") == "supported"]
    supported = []
    entity_support = []
    for finding in findings:
        refs = finding.get("supporting_evidence_ids", [])
        valid = bool(refs) and all(ref in references and ref not in invalid for ref in refs)
        cited = {references[ref] for ref in refs if ref in references}
        source_supported = (row["status"] == "completed" and answer["sufficient"]
                            and finding["root_cause_entity"] == answer["entity"] and valid
                            and any(set(group) <= cited for group in answer["support_sets"]))
        entity_support.append(source_supported and finding.get("mechanism") in (None, answer["mechanism"]))
        supported.append(source_supported and finding.get("mechanism") == answer["mechanism"])
    raw = row.get("raw_candidate") or {}
    return {
        "expected_runs": 1,
        "failed": int(row["status"] != "completed"),
        "raw_mechanism_hit": row["status"] == "completed" and raw.get("root_cause_entity") == answer["entity"]
                             and raw.get("mechanism") == answer["mechanism"],
        "published": bool(findings),
        "supported_entity": any(entity_support),
        "supported_mechanism": any(supported),
        "wrong_confirmation": any(not correct for correct in entity_support),
        "correct_abstention": row["status"] == "completed" and not answer["sufficient"] and not findings
                              and (row.get("report") or {}).get("status") == "insufficient_evidence",
    }


def score(manifest, root):
    rows = [json.loads(line) for line in (root / "results/B2.jsonl").read_bytes().splitlines()]
    by_case = {row["case_id"]: row for row in rows}
    if len(by_case) != len(rows) or set(by_case) != set(manifest["cases"]):
        raise ValueError("missing or duplicate paired position")
    output = []
    for case_id in manifest["cases"]:
        answer = json.loads((root / "answers" / f"{case_id}.json").read_bytes())
        raw_records = []
        for path in (root / "answers/records" / case_id).glob("*.jsonl"):
            raw_records.extend(json.loads(line) for line in path.read_bytes().splitlines())
        row_score = {"case_id": case_id, **score_saved_run(answer, by_case[case_id], raw_records)}
        if manifest.get('review_scoring') == 'candidate-review-v1':
            from .candidate_review import score_review
            row_score.update(score_review(answer, by_case[case_id]))
        output.append(row_score)
    return {"B2": output}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("probe-runner", "probe-scorer", "run", "score"))
    args = parser.parse_args()
    frozen = Path("/app/ops-plan.json")
    if not os.statvfs(frozen).f_flag & os.ST_RDONLY:
        raise ValueError("manifest must be read-only")
    manifest = json.loads(frozen.read_bytes())
    root = Path("/eval")
    role = "runner" if args.mode in {"probe-runner", "run"} else "scorer"
    boundary = probe(role, manifest, root)
    if args.mode.startswith("probe"):
        output = boundary
    elif args.mode == "run":
        output = run_batch(manifest, SnapshotReader(root / "observations"), root / "results",
                           DeepSeekModel(DeepSeekConfig.from_env()))
    else:
        output = score(manifest, root)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
