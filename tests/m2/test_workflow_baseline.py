"""Frozen, executable characterization of the inherited investigation behavior."""

import hashlib
import json
import subprocess
from pathlib import Path

from test_trace_groups import split_results

from sre_agent.agent.context import _trace_core
from sre_agent.agent.runtime import RuntimeConfig
from sre_agent.agent.trace_groups import assemble_trace_groups
from sre_agent.domain.models import Candidate


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "docs/reports/investigation-workflow-baseline.json"


def _samples(results):
    return [
        {"service": row.entity, "evidence_id": ref, **row.content}
        for result in results
        for row, ref in zip(result.records, result.evidence_ids, strict=True)
    ]


def _characterize(*, duplicate=False, missing_incident_child=False):
    context, ledger, results = split_results(
        duplicate=duplicate, missing_incident_child=missing_incident_child
    )
    assembly = assemble_trace_groups(context, ledger, results, caller="front", callee="app")
    candidate = Candidate(root_cause_entity="app", granularity="entity", status="insufficient_evidence")
    core = _trace_core(_samples(results), [candidate])
    group_roles = [
        {role: len(refs) for role, refs in group.roles.items()}
        for group in assembly.groups
    ]
    return {
        "alert_is_caller": context.request.alert_service == "front",
        "core_ref_count": len(core),
        "group_count": len(assembly.groups),
        "group_roles": group_roles,
        "complete_group_count": sum(group.complete for group in assembly.groups),
        "ambiguous_ref_count": len(assembly.ambiguous_refs),
        "group_gaps": [list(group.gaps) for group in assembly.groups],
        "all_group_refs_have_receipts": all(
            group.receipt_ids.get(ref)
            for group in assembly.groups
            for refs in group.roles.values()
            for ref in refs
        ),
    }


def test_frozen_trace_differences_and_relation_roles():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert set(manifest["characterizations"]) == {"complete", "ambiguous", "missing_incident_child"}
    assert _characterize() == manifest["characterizations"]["complete"]
    assert _characterize(duplicate=True) == manifest["characterizations"]["ambiguous"]
    assert _characterize(missing_incident_child=True) == manifest["characterizations"]["missing_incident_child"]
    assert set(manifest["differences"]) == {
        "normal_incident_roles", "ambiguous_association", "equivalent_support",
        "counterevidence", "alert_association",
    }
    assert all(manifest["differences"].values())


def test_frozen_profiles_load_independently_and_source_fingerprints_are_reproducible():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert set(manifest["profiles"]) == {
        "legacy-v1:B1", "legacy-v1:B2", "trace-pairs-v2:B2-coverage",
        "evidence-loop-v1:B2-coverage",
    }
    for name, config in manifest["profiles"].items():
        loaded = RuntimeConfig.model_validate(config)
        assert f"{loaded.version}:{loaded.strategy}" == name
        assert loaded.model_dump(mode="json", exclude_none=True) == config
    for path, digest in manifest["source_sha256"].items():
        source = subprocess.run(
            ["git", "show", f"{manifest['baseline_commit']}:{path}"],
            cwd=ROOT, capture_output=True, check=True,
        ).stdout
        assert hashlib.sha256(source).hexdigest() == digest
