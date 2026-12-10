"""Triage uses trusted available modalities and the authorized incident scope."""

import json

import pytest
from pydantic import ValidationError

from test_runtime_profile import external_runtime

from sre_agent.agent.runtime import RuntimeConfig, build_runtime
from sre_agent.agent.workflow import choose_triage_checks, triage_capability_gaps
from sre_agent.domain.investigation import CapabilityCatalog, ClaimRef, InvestigationState
from sre_agent.domain.models import Candidate
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry


def test_runtime_capabilities_exclude_unavailable_sources_and_bind_authorized_scope(tmp_path):
    scope, reader = external_runtime(tmp_path)
    path = tmp_path / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["cases"][0]["modalities"]["logs"] = "unavailable"
    path.write_text(json.dumps(manifest))
    reader.cases["c"]["modalities"]["logs"] = "unavailable"
    tools = ToolRegistry(scope, reader, ledger=EvidenceLedger())
    catalog = CapabilityCatalog.from_runtime(scope, tools, reader)
    names = {entry.name for entry in catalog.capabilities}
    assert {"metrics", "traces"} <= names and "logs" not in names
    assert all(set(item.entities) <= scope.allowed_services and item.data_source == reader.source
               and item.tool_name in {schema["function"]["name"] for schema in tools.schemas()}
               for item in catalog.capabilities)
    assert all(item.windows for item in catalog.capabilities)


def test_latency_triage_is_bounded_and_never_splits_untrusted_window(tmp_path):
    scope, reader = external_runtime(tmp_path)
    scope = scope.model_copy(update={"software_version": "prod-v1"})
    catalog = CapabilityCatalog.from_runtime(scope, ToolRegistry(scope, reader, ledger=EvidenceLedger()), reader)
    state = InvestigationState(scope=scope, activity="triage", budget_ref="b")
    checks = choose_triage_checks(state, catalog)
    assert 1 <= len(checks) <= 3
    assert all(action.arguments["service"] == scope.request.alert_service for action in checks)
    assert all(action.arguments.get("window_start") == scope.request.window_start.isoformat()
               and action.arguments.get("window_end") == scope.request.window_end.isoformat()
               for action in checks if "window_start" in action.arguments)
    assert len(choose_triage_checks(state, catalog, max_telemetry_calls=1)) == 1


def test_missing_change_feed_is_a_capability_gap_without_failed_probe(tmp_path):
    scope, reader = external_runtime(tmp_path)
    scope = scope.model_copy(update={"request": scope.request.model_copy(update={"alert": "release caused errors"})})
    tools = ToolRegistry(scope, reader, ledger=EvidenceLedger())
    catalog = CapabilityCatalog.from_runtime(scope, tools, reader)
    state = InvestigationState(scope=scope, activity="triage", budget_ref="b")
    gaps = triage_capability_gaps(state, catalog)
    assert any(gap.kind == "capability_unavailable" and "change" in gap.detail for gap in gaps)
    assert all(action.name != "query_changes" for action in choose_triage_checks(state, catalog))
    assert tools.attempts == 0


def test_active_claim_and_guide_bounds_keep_deferred_edge_with_claim(tmp_path):
    scope, _ = external_runtime(tmp_path)
    claims = tuple(ClaimRef(claim_id=f"c{i}", revision=1,
        candidate=Candidate(root_cause_entity="middle", granularity="entity",
            status="insufficient_evidence", propagation_edges=[{
                "source": "middle", "target": "edge", "evidence_ids": ("ev",)}]))
        for i in range(4))
    state = InvestigationState(scope=scope, activity="triage", active_claims=claims[:3],
        deferred_claims=claims[3:], guide_progress={"g1": "s1", "g2": "s1"}, budget_ref="b")
    assert state.deferred_claims[0].candidate.propagation_edges
    with pytest.raises(ValidationError):
        InvestigationState(scope=scope, activity="triage", active_claims=claims, budget_ref="b")
    with pytest.raises(ValidationError):
        InvestigationState(scope=scope, activity="triage", guide_progress={"a":"x","b":"x","c":"x"},
                           budget_ref="b")


def test_business_runtime_carries_same_trusted_catalog_as_tools(tmp_path):
    scope, reader = external_runtime(tmp_path)
    config = RuntimeConfig(version="business-investigation-v1", source_version=reader.source,
        prompt_version=scope.software_version, strategy="B2-coverage", budget=scope.budget)
    bundle = build_runtime(scope, reader, EvidenceLedger(), config)
    assert bundle.capabilities == CapabilityCatalog.from_runtime(scope, bundle.tools, reader)


def test_capability_catalog_includes_advertised_followup_and_evidence_tools(tmp_path):
    scope, reader = external_runtime(tmp_path)
    tools = ToolRegistry(scope, reader, ledger=EvidenceLedger(), ranked=True,
                         followup=True, trace_pairs_v2=True)
    advertised = {item["function"]["name"] for item in tools.schemas()}
    catalog = CapabilityCatalog.from_runtime(scope, tools, reader)
    listed = {item.tool_name for item in catalog.capabilities}
    assert {"get_dependencies", "query_trace_pairs", "read_evidence"} <= advertised
    assert {"get_dependencies", "query_trace_pairs", "read_evidence"} <= listed
