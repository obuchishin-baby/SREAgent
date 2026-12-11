import json

from sre_agent.domain.models import SourceRecord


def test_supplementary_external_source_audit_is_loaded_from_pair_audit(tmp_path):
    from scripts.replay_frozen_stages import external_audit

    answers = tmp_path
    (answers / "traces").mkdir()
    (answers / "external-204.json").write_text(json.dumps({"root_services": ["root"]}))
    source_ids = ["normal:traces:1", "normal:traces:2",
                  "abnormal:traces:3", "abnormal:traces:4"]
    with (answers / "traces/external-204.jsonl").open("w") as stream:
        for source_id in source_ids:
            stream.write(SourceRecord(source_record_id=source_id, entity="root",
                                      original_location="synthetic.jsonl", event_time=1700000000,
                                      content={"phase": source_id.split(":")[0]}).model_dump_json() + "\n")
    pair_audit = {"supplement_group": {"source_audit": {
        "case_id": "external-204", "root_services": ["root"],
        "independently_valid_support_sets": [{"source": "root", "target": "dashboard",
                                                "records": source_ids}]}}}
    audit = external_audit("external-204", answers, {"cases": []}, pair_audit)
    assert audit.applicability == "applicable"
    assert len(audit.alternatives) == 1
    assert {key[1] for key in audit.alternatives[0]} == set(source_ids)
    assert audit.required_edges[("root", "dashboard")] == audit.alternatives[0]
