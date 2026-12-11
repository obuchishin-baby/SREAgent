import json

from test_external_validation import external_case

from sre_agent.agent.context import build_context, estimate_tokens, visible_evidence_ids
from sre_agent.domain.models import Candidate, SourceRecord, ToolResult
from sre_agent.storage.evidence import EvidenceLedger


def test_compaction_keeps_four_linked_roles_split_across_tool_results():
    context, _, original, candidate = external_case()
    ledger = EvidenceLedger()
    results = []
    support = set()
    for phase, pair in (("normal", original.records[:2]), ("incident", original.records[2:])):
        noise = [SourceRecord(source_record_id=f"{phase}-noise-{index}", entity="front",
            event_time=1700000000 + (10 if phase == "normal" else 70),
            original_location="noise", content={"trace_id": f"noise-{phase}-{index}",
                "span_id": f"n{index}", "span_name": "noise-" + "x" * 250,
                "phase": phase}) for index in range(25)]
        rows = [*noise[:12], *pair, *noise[12:]]
        result = ToolResult(status="ok", source=original.source, query_window=original.query_window,
                            coverage=original.coverage, records=rows)
        refs = ledger.add_result(context, result)
        support.update(refs[12:14])
        results.append(result.model_copy(update={"evidence_ids": refs}))
    candidate = candidate.model_copy(update={"supporting_evidence_ids": tuple(support)})
    messages = build_context(context, "VERIFY", [candidate], results, [], limit=14_000)
    state = json.loads(messages[1]["content"])
    kept = {sample["evidence_id"] for observation in state["observations"]
            for sample in observation.get("trace_samples", [])}
    assert state["compacted"] and support <= kept
    assert estimate_tokens(messages, [], propagation=True) <= 14_000
    assert all(ledger.read(context, ref) is not None for ref in support)


def test_compaction_protects_two_active_edges_and_a_counterreference():
    context, _, original, base = external_case()
    ledger = EvidenceLedger()
    results = []
    refs_by_phase = {}
    for phase, pair in (("normal", original.records[:2]), ("incident", original.records[2:])):
        noise = [pair[0].model_copy(update={"source_record_id": f"noise-{phase}-{n}",
            "content": pair[0].content | {"trace_id": f"unrelated-{n}-{phase}",
                                          "span_name": "x" * 250}}) for n in range(20)]
        parent_result = ToolResult(status="ok", source=original.source,
            query_window=original.query_window, coverage=original.coverage,
            records=(*noise[:10], *pair, *noise[10:]))
        parent_refs = ledger.add_result(context, parent_result)
        results.append(parent_result.model_copy(update={"evidence_ids": parent_refs}))
        child = pair[1].model_copy(update={"source_record_id": f"db-{phase}", "entity": "db",
            "content": pair[1].content | {"span_id": "db", "parent_span_id": "c",
                                          "parent_service": "app", "span_name": "sql"}})
        child_result = ToolResult(status="ok", source=original.source,
            query_window=original.query_window, coverage=original.coverage, records=(child,))
        child_refs = ledger.add_result(context, child_result)
        results.append(child_result.model_copy(update={"evidence_ids": child_refs}))
        refs_by_phase[phase] = (*parent_refs[10:12], *child_refs)
    all_refs = {ref for refs in refs_by_phase.values() for ref in refs}
    front_app = tuple(ref for refs in refs_by_phase.values() for ref in refs[:2])
    app_db = tuple(ref for refs in refs_by_phase.values() for ref in refs[1:])
    first = base.model_copy(update={"supporting_evidence_ids": front_app,
        "counter_evidence_ids": (refs_by_phase["incident"][2],),
        "propagation_edges": (base.propagation_edges[0].model_copy(update={"evidence_ids": front_app}),)})
    second = Candidate(root_cause_entity="db", granularity="entity", status="supported",
        supporting_evidence_ids=app_db, propagation_edges=[
            {"source": "db", "target": "app", "evidence_ids": app_db}])
    messages = build_context(context, "VERIFY", [first, second], results, [], limit=16_000)
    state = json.loads(messages[1]["content"])
    kept = {sample["evidence_id"] for observation in state["observations"]
            for sample in observation.get("trace_samples", [])}
    assert state["compacted"] and all_refs <= kept
    assert kept <= {ref for result in results for ref in result.evidence_ids}
    assert estimate_tokens(messages, [], propagation=True) <= 16_000


def test_deleted_decisive_span_is_never_reintroduced_by_compaction():
    context, ledger, original, candidate = external_case()
    noise = [original.records[0].model_copy(update={"source_record_id": f"noise-{n}",
        "content": original.records[0].content | {"trace_id": f"unrelated-{n}",
                                                "span_name": "noise-" + "x" * 250}})
             for n in range(20)]
    partial = original.model_copy(update={"records": (*original.records[:-1], *noise),
                                          "evidence_ids": ()})
    partial = partial.model_copy(update={"evidence_ids": ledger.add_result(context, partial)})
    messages = build_context(context, "VERIFY", [candidate], [partial], [], limit=8_000)
    assert json.loads(messages[1]["content"])["compacted"]
    assert original.evidence_ids[-1] not in visible_evidence_ids(messages)
    assert set(visible_evidence_ids(messages)) <= set(partial.evidence_ids)
    assert ledger.read(context, original.evidence_ids[-1]) is not None
