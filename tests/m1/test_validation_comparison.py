from importlib.util import find_spec

from sre_agent.evaluation.labels import CaseLabel


def test_validation_comparison_accounts_for_correct_misses_and_blocked_errors():
    assert find_spec("sre_agent.evaluation.validation_comparison"), "offline candidate comparison is missing"
    from sre_agent.evaluation.validation_comparison import compare_validation

    labels = [
        CaseLabel(case_id=case, group=case, service="database", indicator=None, indicator_na_reason="no label")
        for case in ("correct", "incorrect")
    ]
    rows = [
        {"case_id": case, "method": "B2", "status": "completed",
         "raw_candidate": {"status": "supported", "root_cause_entity": entity},
         "report": {"status": "insufficient_evidence", "findings": []}}
        for case, entity in (("correct", "database"), ("incorrect", "web"))
    ]
    result = compare_validation(labels, rows)
    assert result["before"]["service_ac"]["1"]["rate"] == .5
    assert result["after"]["service_ac"]["1"]["rate"] == 0
    assert result["service_transitions"]["correct_rejected"] == 1
    assert result["service_transitions"]["wrong_blocked"] == 1


def test_missing_candidates_are_not_model_refusals_or_validation_rejections():
    from sre_agent.evaluation.validation_comparison import compare_validation

    label = CaseLabel(case_id="a", group="a", service="db", indicator=None, indicator_na_reason="no label")
    rows = [{"case_id": "a", "method": "B1", "status": "completed", "stop_reason": "context_limit",
             "actual_model_attempts": 0, "raw_candidate": None, "report": {"status": "insufficient_evidence"}}]
    result = compare_validation([label], rows, repeats=2)
    assert result["candidate_counts"] == {"saved": 0, "absent_in_recorded_runs": 1, "missing_runs": 1}
    assert result["service_transitions"] == {}
