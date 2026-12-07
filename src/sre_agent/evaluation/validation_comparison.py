from collections import Counter

from .scoring import score_method


def compare_validation(labels, results, *, repeats=1):
    if any(row.get("method") == "BARO" for row in results):
        raise ValueError("BARO has no publication validation stage")
    before_results = []
    for row in results:
        candidate = row.get("raw_candidate")
        report = None
        if candidate is not None:
            report = {"status": candidate["status"], "findings": [candidate | {"rank": 1}]}
        before_results.append(row | {"report": report})
    before = score_method(labels, before_results, repeats=repeats)
    after = score_method(labels, results, repeats=repeats)
    transitions = Counter()
    for raw, final in zip(before["runs"], after["runs"], strict=True):
        if not raw["confirmed"] or raw["service_label"] is None:
            continue
        if raw["service_rank"] == 1 and final["service_rank"] != 1:
            transitions["correct_rejected" if not final["confirmed"] else "correct_displaced"] += 1
        elif raw["service_rank"] != 1 and not final["confirmed"]:
            transitions["wrong_blocked"] += 1
    saved = sum(row.get("raw_candidate") is not None for row in results)
    return {"before": before, "after": after, "service_transitions": dict(transitions),
            "candidate_counts": {"saved": saved, "absent_in_recorded_runs": len(results) - saved,
                                 "missing_runs": after["counts"]["missing"]}}
