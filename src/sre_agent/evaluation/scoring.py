import argparse
import json
from collections import Counter, defaultdict
from decimal import Decimal
from math import ceil, isfinite
from pathlib import Path
from statistics import mean

from .labels import PROTOCOL, CaseLabel, canonical_signal


TOP_K = (1, 3, 5)


def predictions(row):
    if row["status"] != "completed":
        return [], [], []
    if row.get("method") == "BARO":
        indicators = list(dict.fromkeys(row["ranks"]))
        return list(dict.fromkeys(indicator.split("_", 1)[0] for indicator in indicators)), indicators, []
    findings = sorted(
        (finding for finding in (row.get("report") or {}).get("findings", []) if finding["status"] == "supported"),
        key=lambda finding: finding["rank"],
    )
    services, indicators = [], []
    for finding in findings:
        service = finding["root_cause_entity"].strip().lower()
        services.append(service)
        if indicator := finding.get("indicator"):
            name = canonical_signal(indicator.strip().lower().removeprefix(f"{service}_"))
            indicators.append(f"{service}_{name}")
    return list(dict.fromkeys(services)), list(dict.fromkeys(indicators)), findings


def score_run(label, row):
    services, indicators, findings = predictions(row)
    refusal = row["status"] == "completed" and (row.get("report") or {}).get("status") == "insufficient_evidence"
    matching_group = next(
        (list(group) for group in label.semantic_support or () for finding in findings
         if finding["root_cause_entity"].strip().lower() == label.service
         and set(group) <= set(finding.get("supporting_evidence_ids", ()))),
        None,
    )
    confirmed = bool(services)
    ranks = row.get("candidate_ranks", [])
    ranked_services = list(dict.fromkeys(rank.partition("_")[0] for rank in ranks))
    initial = row.get("initial_ranks", ranks)
    initial_services = list(dict.fromkeys(rank.partition("_")[0] for rank in initial))
    raw = row.get("raw_candidate") or {}
    raw_service = (raw.get("root_cause_entity") or "").strip().lower()
    raw_signal = canonical_signal((raw.get("indicator") or "").strip().lower().removeprefix(f"{raw_service}_"))
    effective_indicators = set()
    effective = set()
    for event in row.get("events", []):
        action, result = event.get("next_check") or {}, event.get("result") or {}
        if action.get("name") in {"query_metrics", "query_traces", "search_logs", "get_db_diagnostics"} and result.get("status") == "ok":
            target = action["arguments"].get("service")
            if any(record.get("entity") == target for record in result.get("records", [])):
                effective.add(target)
            signal = action["arguments"].get("signal")
            if action["name"] == "query_metrics" and signal and any(
                r.get("entity") == target and r.get("content", {}).get("signal") == signal
                for r in result.get("records", [])
            ):
                effective_indicators.add(f"{target}_{canonical_signal(signal)}")
    return {
        "initial_service_rank": initial_services.index(label.service) + 1 if label.service in initial_services else None,
        "initial_indicator_rank": initial.index(label.indicator) + 1 if label.indicator in initial else None,
        "effective_indicator_inspection": label.indicator in effective_indicators,
        "raw_service_hit": raw_service == label.service, "raw_indicator_hit": f"{raw_service}_{raw_signal}" == label.indicator,
        "candidate_service_rank": ranked_services.index(label.service) + 1 if label.service in ranked_services else None,
        "candidate_indicator_rank": ranks.index(label.indicator) + 1 if label.indicator in ranks else None,
        "effective_inspection": label.service in effective, "stop_reason": row.get("stop_reason"),
        "case_id": label.case_id, "group": label.group, "repeat": row["repeat"], "status": row["status"],
        "services": services, "indicators": indicators, "failure": row.get("failure"),
        "service_label": label.service, "indicator_label": label.indicator,
        "mechanism_label": label.mechanism,
        "mechanism_hit": any(finding.get("mechanism") == label.mechanism
                             and (label.service is None or finding["root_cause_entity"].strip().lower() == label.service)
                             for finding in findings) if label.mechanism is not None else None,
        "service_rank": services.index(label.service) + 1 if label.service in services else None,
        "indicator_rank": indicators.index(label.indicator) + 1 if label.indicator in indicators else None,
        "inspected": (label.service in row.get("inspected_services", [])
                      if label.service is not None and row.get("method") != "BARO" else None),
        "eligible_refusal": label.answerable,
        "refusal": refusal,
        "confirmed": confirmed,
        "wrong_service": any(service != label.service for service in services) if label.service is not None else None,
        "wrong_semantic": any(
            (label.service is not None and finding["root_cause_entity"].strip().lower() != label.service)
            or not any(set(group) <= set(finding.get("supporting_evidence_ids", ()))
                       for group in label.semantic_support)
            for finding in findings
        ) if label.semantic_support is not None and row.get("method") != "BARO" else None,
        "matched_evidence_group": matching_group,
        "semantic_scored": label.semantic_support is not None and row.get("method") != "BARO",
        "elapsed_seconds": row.get("elapsed_seconds"), "cost_usd": row.get("cost_usd"),
        "actual_model_attempts": row.get("actual_model_attempts"), "tool_attempts": row.get("tool_attempts"),
        "input_tokens": row.get("input_tokens"), "output_tokens": row.get("output_tokens"),
    }


def case_rate(rows, applicable, hit):
    by_case = defaultdict(list)
    for row in rows:
        if applicable(row):
            by_case[row["case_id"]].append(bool(hit(row)))
    return {"rate": mean(mean(values) for values in by_case.values()) if by_case else None,
            "cases": len(by_case)}


def nonnegative(values):
    if any(type(value) not in (int, float) or not isfinite(value) or value < 0 for value in values):
        raise ValueError("invalid elapsed time or cost")
    return values


def score_method(labels, results, *, repeats=1, method=None):
    case_ids = {label.case_id for label in labels}
    if not case_ids or len(case_ids) != len(labels) or type(repeats) is not int or repeats < 1:
        raise ValueError("invalid score case list or repeat count")
    rows = {}
    for entry in results:
        if method is None and not rows:
            method = entry.get("method")
        if entry.get("method") != method:
            raise ValueError("results contain more than one method")
        row = entry | {"repeat": entry.get("repeat", 1)}
        key = row["case_id"], row["repeat"]
        if (key[0] not in case_ids or type(key[1]) is not int or not 1 <= key[1] <= repeats or key in rows
                or row["status"] not in {"completed", "failed"}):
            raise ValueError("unknown, duplicate or invalid result")
        rows[key] = row
    scored = [
        score_run(label, rows.get((label.case_id, repeat), {"repeat": repeat, "status": "missing", "method": method}))
        for label in labels for repeat in range(1, repeats + 1)
    ]
    counts = Counter(row["status"] for row in scored)
    times = sorted(nonnegative([row["elapsed_seconds"] for row in scored if row["elapsed_seconds"] is not None]))
    costs = nonnegative([row["cost_usd"] for row in scored if row["cost_usd"] is not None])
    confirmed = lambda row: row["confirmed"]
    has_service = lambda row: row["service_label"] is not None
    has_semantic = lambda row: row["semantic_scored"]
    candidate_ac = {}
    for dimension in ("service", "indicator"):
        eligible = lambda row: row[f"{dimension}_label"] is not None
        candidate_ac[f"candidate_{dimension}_ac"] = {
            str(k): case_rate(scored, eligible, lambda row: 0 < (row[f"candidate_{dimension}_rank"] or 0) <= k)
            for k in TOP_K
        }
    return {
        **candidate_ac,
        "effective_indicator_inspection": case_rate(scored, lambda r: r["indicator_label"] is not None,
                                                   lambda r: r["effective_indicator_inspection"]),
        "raw_service_hit": case_rate(scored, has_service, lambda r: r["raw_service_hit"]),
        "raw_indicator_hit": case_rate(scored, lambda r: r["indicator_label"] is not None, lambda r: r["raw_indicator_hit"]),
        "effective_inspection": case_rate(scored, has_service, lambda row: row["effective_inspection"]),
        "budget_stops": dict(Counter(row["stop_reason"] for row in scored if row["stop_reason"] in {
            "context_limit", "model_token_limit", "tool_attempt_limit", "execution_deadline", "model_request_limit",
        })),
        "counts": {"cases": len(case_ids), "groups": len({label.group for label in labels}),
                   "expected_runs": len(scored), "failed": counts["failed"], "missing": counts["missing"]},
        "service_ac": {
            str(k): case_rate(scored, has_service, lambda row: 0 < (row["service_rank"] or 0) <= k)
            for k in TOP_K
        },
        "indicator_ac": {
            str(k): case_rate(scored, lambda row: row["indicator_label"] is not None,
                              lambda row: 0 < (row["indicator_rank"] or 0) <= k)
            for k in TOP_K
        },
        "coverage": case_rate(scored, lambda row: True, confirmed),
        "mechanism_hit": case_rate(scored, lambda row: row["mechanism_label"] is not None,
                                   lambda row: row["mechanism_hit"]),
        "inspected_at_root": case_rate(scored, lambda row: row["inspected"] is not None, lambda row: row["inspected"]),
        "correct_refusal": case_rate(scored, lambda row: row["eligible_refusal"] is False, lambda row: row["refusal"]),
        "incorrect_refusal": case_rate(scored, lambda row: row["eligible_refusal"] is True, lambda row: row["refusal"]),
        "semantic_support": case_rate(scored, has_semantic, lambda row: row["matched_evidence_group"]),
        "wrong_confirmation_service": case_rate(scored, has_service, lambda row: row["wrong_service"]),
        "wrong_confirmation_service_among_confirmed": case_rate(
            scored, lambda row: confirmed(row) and has_service(row), lambda row: row["wrong_service"],
        ),
        "wrong_confirmation_semantic": case_rate(scored, has_semantic, lambda row: row["wrong_semantic"]),
        "wrong_confirmation_semantic_among_confirmed": case_rate(
            scored, lambda row: confirmed(row) and has_semantic(row), lambda row: row["wrong_semantic"],
        ),
        "p95_seconds": {"value": times[ceil(.95 * len(times)) - 1] if times else None, "samples": len(times)},
        "cost": {"known_usd": float(sum(Decimal(str(cost)) for cost in costs)) if costs else None,
                 "unknown_started_runs": len(rows) - len(costs)},
        "runs": scored,
    }


def main():
    parser = argparse.ArgumentParser(description="Score saved results without model calls.")
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True, help="JSONL results for one fixed method")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--case-manifest", type=Path, help="Use exactly the preselected cases and repeat count.")
    parser.add_argument("--compare-validation", action="store_true")
    args = parser.parse_args()
    payload = json.loads(args.labels.read_text(encoding="utf-8"))
    if payload["protocol"] != PROTOCOL:
        parser.error("unexpected label protocol")
    labels = [CaseLabel.model_validate(item) for item in payload["labels"]]
    if args.case_manifest:
        selection = json.loads(args.case_manifest.read_text(encoding="utf-8"))
        by_id = {label.case_id: label for label in labels}
        cases = selection["cases"]
        if (not cases or len(set(cases)) != len(cases) or not set(cases) <= by_id.keys()
                or args.repeats != selection.get("repeats", 1) or len(by_id) != len(labels)):
            parser.error("invalid case manifest or repeat count")
        labels = [by_id[case_id] for case_id in cases]
    with args.results.open(encoding="utf-8") as stream:
        results = [json.loads(line) for line in stream]
    if len({row["method"] for row in results}) > 1:
        parser.error("run the scorer separately for each method")
    if args.compare_validation:
        from .validation_comparison import compare_validation

        report = compare_validation(labels, results, repeats=args.repeats)
    else:
        report = score_method(labels, results, repeats=args.repeats)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
