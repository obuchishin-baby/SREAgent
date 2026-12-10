from test_external_validation import external_case

from sre_agent.agent.trace_groups import assemble_trace_groups
from sre_agent.storage.evidence import EvidenceLedger


def split_results(*, duplicate=False, missing_incident_child=False, reverse=False):
    context, _, original, _ = external_case()
    rows = list(original.records)
    if missing_incident_child:
        rows.pop()
    if duplicate:
        rows.append(rows[0].model_copy(update={"source_record_id": "duplicate-parent"}))
    if reverse:
        rows.reverse()
    ledger = EvidenceLedger()
    returned = []
    for phase in ("normal", "abnormal"):
        subset = tuple(row for row in rows if row.content["phase"] == phase)
        result = original.model_copy(update={"records": subset, "evidence_ids": ()})
        returned.append(result.model_copy(update={"evidence_ids": ledger.add_result(context, result)}))
    return context, ledger, returned


def test_cross_result_group_has_four_readable_roles_and_receipts():
    context, ledger, results = split_results()
    assembly = assemble_trace_groups(context, ledger, results, caller="front", callee="app")
    group, = assembly.groups
    assert group.complete and group.caller_operation == group.callee_operation == "buy"
    assert set(group.roles) == {"normal_parent", "normal_child", "incident_parent", "incident_child"}
    assert all(len(refs) == 1 for refs in group.roles.values())
    assert all(ledger.read(context, ref) is not None and group.receipt_ids[ref]
               for refs in group.roles.values() for ref in refs)


def test_group_semantics_do_not_depend_on_result_or_record_order():
    first = split_results()
    second = split_results(reverse=True)
    a = assemble_trace_groups(*first[:2], first[2], caller="front", callee="app")
    b = assemble_trace_groups(*second[:2], list(reversed(second[2])), caller="front", callee="app")
    assert [(group.caller_operation, group.callee_operation, group.complete, group.gaps)
            for group in a.groups] == [(group.caller_operation, group.callee_operation, group.complete, group.gaps)
                                       for group in b.groups]


def test_duplicate_span_is_explicitly_ambiguous_and_not_a_complete_witness():
    context, ledger, results = split_results(duplicate=True)
    assembly = assemble_trace_groups(context, ledger, results, caller="front", callee="app")
    assert assembly.ambiguous_refs
    assert all(not group.complete for group in assembly.groups)


def test_missing_child_preserves_partial_group_and_named_gap():
    context, ledger, results = split_results(missing_incident_child=True)
    assembly = assemble_trace_groups(context, ledger, results, caller="front", callee="app")
    group, = assembly.groups
    assert not group.complete and "incident_pair_missing" in group.gaps
    assert group.roles["incident_parent"]
    assert not group.roles["incident_child"]


def test_missing_parent_preserves_partial_group_and_named_gap():
    context, ledger, results = split_results()
    incident = results[1]
    without_parent = incident.model_copy(update={
        "records": tuple(row for row in incident.records if row.entity != "front"),
        "evidence_ids": tuple(ref for ref, row in zip(incident.evidence_ids, incident.records)
                              if row.entity != "front"),
    })
    assembly = assemble_trace_groups(context, ledger, (results[0], without_parent),
                                     caller="front", callee="app")
    group, = assembly.groups
    assert not group.complete and "incident_pair_missing" in group.gaps
    assert not group.roles["incident_parent"]
    assert group.roles["incident_child"]


def test_no_valid_pair_never_claims_complete_group():
    context, ledger, results = split_results()
    children = tuple(result.model_copy(update={
        "records": tuple(row for row in result.records if row.entity == "app"),
        "evidence_ids": tuple(ref for ref, row in zip(result.evidence_ids, result.records)
                              if row.entity == "app"),
    }) for result in results)
    assembly = assemble_trace_groups(context, ledger, children, caller="front", callee="app")
    assert not any(group.complete for group in assembly.groups)
    assert len(assembly.unmatched_refs) == 2


def test_multiple_operations_are_separate_evidence_groups():
    context, _, original, _ = external_case()
    rows = list(original.records)
    for row in original.records:
        copied = row.model_copy(update={"source_record_id": "other-" + row.source_record_id,
            "content": {**row.content, "trace_id": "other-" + row.content["trace_id"],
                        "span_name": "return"}})
        rows.append(copied)
    ledger = EvidenceLedger()
    result = original.model_copy(update={"records": tuple(rows), "evidence_ids": ()})
    result = result.model_copy(update={"evidence_ids": ledger.add_result(context, result)})
    assembly = assemble_trace_groups(context, ledger, (result,), caller="front", callee="app")
    assert {group.caller_operation for group in assembly.groups} == {"buy", "return"}
    assert all(group.complete for group in assembly.groups)


def test_group_ignores_reference_not_present_in_that_tool_return():
    context, ledger, results = split_results()
    forged = results[1].model_copy(update={"records": ()})
    assembly = assemble_trace_groups(context, ledger, (results[0], forged),
                                     caller="front", callee="app")
    assert all(not group.complete for group in assembly.groups)
