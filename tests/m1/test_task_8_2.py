from sre_agent.evaluation.labels import CaseLabel
from sre_agent.evaluation.scoring import score_method


def finding(rank, service, *, status="supported", indicator=None, evidence=()):
    return {"rank": rank, "status": status, "root_cause_entity": service,
            "indicator": indicator, "supporting_evidence_ids": evidence}


def test_scores_only_published_predictions_keeps_failed_runs_and_case_denominators():
    labels = [
        CaseLabel(case_id="a", group="shared", service="db", indicator="db_cpu", answerable=True,
                  semantic_support=(("e1", "e2"), ("equivalent",))),
        CaseLabel(case_id="b", group="shared", service="web", indicator=None, indicator_na_reason="missing column",
                  answerable=False),
    ]
    rows = [
        {"case_id": "a", "repeat": 1, "status": "completed", "cost_usd": 0.02, "elapsed_seconds": 1,
         "inspected_services": ["db"], "report": {"status": "supported", "findings": [
             finding(2, "db", indicator="cpu", evidence=["equivalent"]), finding(1, "db")]}},
        {"case_id": "a", "repeat": 2, "status": "failed", "elapsed_seconds": 10,
         "report": {"status": "supported", "findings": [finding(1, "db", indicator="cpu")]}},
        {"case_id": "b", "repeat": 1, "status": "completed", "cost_usd": 0.01, "elapsed_seconds": 2,
         "report": {"status": "insufficient_evidence", "findings": [
             finding(1, "web", status="insufficient_evidence")]}},
    ]
    result = score_method(labels, rows, repeats=2)
    assert result["counts"] == {"cases": 2, "groups": 1, "expected_runs": 4, "failed": 1, "missing": 1}
    assert result["service_ac"]["1"] == {"rate": .25, "cases": 2}
    assert result["indicator_ac"]["1"] == {"rate": .5, "cases": 1}
    assert result["correct_refusal"] == {"rate": .5, "cases": 1}
    assert result["semantic_support"] == {"rate": .5, "cases": 1}
    assert result["wrong_confirmation_service"]["rate"] == 0
    assert result["p95_seconds"] == {"value": 10, "samples": 3}
    assert result["cost"]["known_usd"] == 0.03 and result["cost"]["unknown_started_runs"] == 1
    assert result["runs"][0]["matched_evidence_group"] == ["equivalent"]
    assert result["runs"][1]["services"] == []
    assert result["mechanism_hit"] == {"rate": None, "cases": 0}


def test_zero_denominators_and_missing_positions_remain_visible():
    label = CaseLabel(case_id="a", group="g", service="db", indicator=None, indicator_na_reason="missing")
    result = score_method([label], [], repeats=3, method="BARO")
    assert result["counts"]["missing"] == 3
    assert result["service_ac"]["1"] == {"rate": 0, "cases": 1}
    assert result["indicator_ac"]["1"] == {"rate": None, "cases": 0}
    assert result["inspected_at_root"] == {"rate": None, "cases": 0}
    assert result["cost"]["known_usd"] is None


def test_score_uses_the_frozen_ablation_subset_even_when_its_results_are_missing(tmp_path):
    import json
    from subprocess import run
    from sys import executable

    data = tmp_path / "labels.json"
    results = tmp_path / "results.jsonl"
    manifest = tmp_path / "manifest.json"
    labels = [CaseLabel(case_id=name, group=name, service="db", indicator="db_cpu").model_dump()
              for name in ("selected", "excluded")]
    data.write_text(json.dumps({"protocol": "rcaeval-re2-ob-service-indicator-v1", "labels": labels}), encoding="utf-8")
    results.touch()
    manifest.write_text('{"cases":["selected"],"repeats":3}', encoding="utf-8")
    command = [executable, "-m", "sre_agent.evaluation.scoring", "--labels", str(data),
               "--results", str(results), "--case-manifest", str(manifest), "--repeats", "3"]
    outcome = run(command, capture_output=True, text=True, timeout=15)
    assert outcome.returncode == 0, outcome.stderr
    report = json.loads(outcome.stdout)
    assert report["counts"]["cases"] == 1 and report["counts"]["missing"] == 3
    assert {row["case_id"] for row in report["runs"]} == {"selected"}
