import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from sre_agent.domain.models import RunContext, RunInput, ToolResult, ToolStatus


def context(*, pin="fixture-v1", version="unknown"):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return RunContext(
        run_id="test", dataset_snapshot_id="snapshot", software_version=version,
        knowledge_version=pin, allowed_services={"db-api", "billing"},
        request=RunInput(alert_service="db-api", alert="test", window_start=start,
                         window_end=start + timedelta(minutes=5)),
    )


def release(root, version, documents):
    entries = []
    for name, service, versions, state, body in documents:
        path = root / f"{version}-{name}.md"
        path.write_text(body, encoding="utf-8")
        entries.append(dict(
            document_id=name, path=path.name, version="1.0", source="https://example.org/manual",
            review_status=state, reviewer="test reviewer", kind="generic_runbook",
            services=[service], software_versions=versions,
            sha256=hashlib.sha256(body.encode()).hexdigest(),
        ))
    (root / "manifest.json").write_text(
        json.dumps({"version": version, "documents": entries}), encoding="utf-8",
    )


@pytest.fixture
def corpus(tmp_path):
    release(tmp_path, "fixture-v1", [
        ("allowed", "db-api", ["1.2"], "reviewed", "# Runbook\n\n## Check queue {#queue}\n\nDB-API E_CONN-42 pressure.\n"),
        ("other", "billing", [], "reviewed", "## Check queue {#queue}\nE_CONN-42 " * 3),
        ("draft", "*", [], "draft", "## Draft {#draft}\nE_CONN-42"),
        ("generic", "*", [], "reviewed", "## Generic {#generic}\nE_CONN-42 can recur."),
    ])
    return tmp_path


def test_filtering_applicability_and_serialized_knowledge(corpus):
    from sre_agent.tools.runbooks import RunbookQuery, RunbookSearch, RunbookSearchResult

    search = RunbookSearch(corpus)
    query = RunbookQuery(service="db-api", query="E_CONN-42")
    unknown = search.search(context(), query)
    assert {hit.ref.document_id: hit.applicability for hit in unknown.hits} == {
        "allowed": "unconfirmed", "generic": "generic",
    }
    incompatible = search.search(context(version="2.0"), query)
    assert [hit.ref.document_id for hit in incompatible.hits] == ["generic"]
    match = search.search(context(version="1.2"), query)
    assert isinstance(match, ToolResult)
    assert match.status == ToolStatus.OK
    assert match.knowledge_version == "fixture-v1"
    assert match.records == match.evidence_ids == ()
    assert {ref.section for ref in match.knowledge_refs} == {"queue", "generic"}
    assert match.model_dump()["hits"][0]["ref"]["version"] == "1.0"
    assert any(hit.applicability == "matched" for hit in match.hits)
    assert RunbookSearchResult.model_validate_json(match.model_dump_json()) == match
    with pytest.raises(ValidationError):
        RunbookSearchResult.model_validate({**match.model_dump(), "evidence_ids": ["forged"]})


def test_version_isolation_and_missing_or_bad_corpus(corpus):
    from sre_agent.tools.runbooks import RunbookQuery, RunbookSearch

    query = RunbookQuery(service="db-api", query="E_CONN-42")
    search = RunbookSearch(corpus)
    v1 = search.search(context(), query)
    archive = corpus / "versions"
    archive.mkdir()
    (corpus / "manifest.json").replace(archive / "fixture-v1.json")
    release(corpus, "fixture-v2", [
        ("new", "*", [], "reviewed", "## New {#new}\nE_CONN-42 only in v2."),
    ])
    assert RunbookSearch(corpus).search(context(), query) == v1
    assert search.search(context(pin="fixture-v2"), query).knowledge_refs[0].document_id == "new"
    assert search.search(context(pin="absent"), query).status == ToolStatus.UNAVAILABLE
    assert search.search(context(pin=None), query).status == ToolStatus.UNAVAILABLE
    (corpus / "fixture-v2-new.md").write_text("modified", encoding="utf-8")
    assert RunbookSearch(corpus).search(context(pin="fixture-v2"), query).status == ToolStatus.ERROR


def test_limits_statuses_and_early_scope_check(corpus, monkeypatch):
    from sre_agent.tools.runbooks import RunbookQuery, RunbookSearch

    search = RunbookSearch(corpus, max_hits=1, max_text_bytes=12)
    query = RunbookQuery(service="db-api", query="E_CONN-42")
    result = search.search(context(), query)
    assert result.returned_count == 1 and result.truncated
    assert len(result.hits[0].text.encode()) <= 12
    assert search.search(context(), RunbookQuery(service="db-api", query="E_CONN-43")).status == ToolStatus.EMPTY

    def timed_out(*args):
        raise TimeoutError

    monkeypatch.setattr(Path, "read_bytes", timed_out)
    search = RunbookSearch(corpus)
    rejected = search.search(context(), RunbookQuery(service="secret", query="queue"))
    assert rejected.status == ToolStatus.REJECTED and rejected.knowledge_refs == ()
    timeout = search.search(context(), query)
    assert timeout.status == ToolStatus.TIMEOUT and timeout.knowledge_refs == ()
