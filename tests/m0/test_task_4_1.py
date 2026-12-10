import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from sre_agent.domain.models import RunInput
from sre_agent.storage.runs import IdempotencyConflict, RunStore


pytestmark = pytest.mark.integration


@pytest.fixture
def store():
    dsn = os.environ.get("SRE_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set SRE_TEST_DATABASE_URL to an isolated PostgreSQL database")
    schema_name = f"m0_storage_{uuid4().hex}"
    schema = sql.Identifier(schema_name)
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            store = RunStore(make_conninfo(dsn, options=f"-c search_path={schema_name}"))
            store.migrate()
            yield store
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


@pytest.fixture
def run_input():
    return RunInput(
        alert_service="checkout",
        alert="Pool saturation",
        window_start="2026-12-01T16:00:00+08:00",
        window_end="2026-12-01T16:15:00+08:00",
    )


def test_concurrent_idempotency_preserves_canonical_request_and_first_config(store, run_input):
    barrier = Barrier(2, timeout=5)
    equivalent = RunInput.model_validate(run_input.model_dump(mode="json"))

    def submit(request, version):
        barrier.wait()
        return store.submit(request, {"version": version}, "same-key")

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(submit, run_input, "first")
        second = executor.submit(submit, equivalent, "second")
        first, second = first.result(), second.result()

    assert first["run_id"] == second["run_id"]
    run_id = first["run_id"]
    saved = store.get(run_id)
    assert saved["request"] == run_input.model_dump(mode="json")
    assert saved["request"]["window_start"] == "2026-12-01T08:00:00Z"
    assert saved["config"]["version"] in {"first", "second"}
    with pytest.raises(IdempotencyConflict):
        store.submit(run_input.model_copy(update={"alert": "different"}), {}, "same-key")
    claimed = store.claim()
    assert claimed["run_id"] == run_id
    assert store.claim() is None
    assert store.finish(run_id, claimed["execution_id"], status="failed", stop_reason="test")
    assert store.submit(run_input, {"version": "new"}, "same-key")["status"] == "failed"
    assert store.get(run_id)["config"] == saved["config"]


def test_versioned_runtime_config_stays_bound_to_the_first_idempotent_run(store, run_input):
    from sre_agent.settings import RunSettings

    new = RunSettings(dataset_snapshot_id="external-999", allowed_services=("checkout", "database"),
        software_version="ops-lite-v2", strategy="B2-coverage",
        runtime_version="evidence-loop-v1", evidence_event_version=2).model_dump(mode="json")
    old = RunSettings(dataset_snapshot_id="external-999", allowed_services=("checkout", "database"),
        strategy="B2", runtime_version="legacy-v1").model_dump(mode="json")
    first = store.submit(run_input, new, "runtime-profile-key")
    retried = store.submit(run_input, old, "runtime-profile-key")
    assert retried["run_id"] == first["run_id"]
    assert store.get(first["run_id"])["config"] == new


def test_repeat_migration_unkeyed_submissions_and_unknown_reads(store, run_input):
    first = store.submit(run_input, {})
    store.migrate()
    second = store.submit(run_input, {})
    assert first["run_id"] != second["run_id"]
    assert store.get(first["run_id"])["created_at"] is not None
    assert store.get("unknown") is None
    assert store.events("unknown") == []
    assert store.evidence("unknown") == []
