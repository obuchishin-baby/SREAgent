from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import psycopg
import pytest

from test_task_4_1 import run_input, store


pytestmark = pytest.mark.integration


def test_one_claim_and_atomic_terminal_result(store, run_input):
    run_id = store.submit(run_input, {"version": "v1"})["run_id"]
    barrier = Barrier(2, timeout=5)

    def claim():
        barrier.wait()
        return store.claim()

    with ThreadPoolExecutor(max_workers=2) as executor:
        claims = list(executor.map(lambda _: claim(), range(2)))
    assert claims.count(None) == 1
    claimed = next(row for row in claims if row is not None)
    assert claimed["run_id"] == run_id
    assert claimed["request"] == run_input.model_dump(mode="json")
    assert claimed["config"] == {"version": "v1"}

    # A separate connection can lock the row while the worker is outside the store.
    with psycopg.connect(store.dsn) as observer:
        observer.execute("SELECT 1 FROM runs WHERE run_id = %s FOR UPDATE NOWAIT", (run_id,))

    execution_id = claimed["execution_id"]
    report = {"status": "insufficient_evidence"}
    raw_candidate = {"entity": "checkout"}
    # Force the terminal event insert to fail and check that the result rolls back with it.
    with psycopg.connect(store.dsn) as db:
        db.execute("ALTER TABLE run_events ADD CONSTRAINT test_reject_event CHECK (false) NOT VALID")
    with pytest.raises(psycopg.errors.CheckViolation):
        store.finish(run_id, execution_id, status="completed", report=report)
    running = store.get(run_id)
    assert running["status"] == "running"
    assert running["report"] is None
    assert running["finished_at"] is None
    with psycopg.connect(store.dsn) as db:
        db.execute("ALTER TABLE run_events DROP CONSTRAINT test_reject_event")

    assert store.finish(
        run_id, execution_id, status="completed", report=report,
        raw_candidate=raw_candidate, stop_reason="budget",
    )
    saved = store.get(run_id)
    assert (saved["status"], saved["report"], saved["raw_candidate"]) == (
        "completed", report, raw_candidate,
    )
    assert saved["stop_reason"] == "budget"
    assert saved["started_at"] <= saved["finished_at"]
    assert not store.finish(run_id, execution_id, status="failed")


def test_partial_evidence_pagination_and_expired_fence(store, run_input):
    run_id = store.submit(run_input, {})["run_id"]
    execution_id = store.claim()["execution_id"]
    evidence = {"evidence_id": "ev-1", "run_id": run_id, "source": "metrics"}
    assert not store.append(run_id, "wrong-execution", {"kind": "wrong"}, [evidence])
    assert store.append(run_id, execution_id, {"kind": "tool"}, [evidence])
    assert store.append(run_id, execution_id, {"kind": "hypothesis"}, [evidence])
    assert store.evidence(run_id) == [evidence]

    first = store.events(run_id, limit=1)
    rest = store.events(run_id, after=first[0]["seq"], limit=50)
    combined = first + rest
    assert [row["seq"] for row in combined] == sorted({row["seq"] for row in combined})
    assert [row["kind"] for row in combined][-2:] == ["tool", "hypothesis"]

    with psycopg.connect(store.dsn) as db:
        db.execute(
            "UPDATE runs SET lease_expires_at = clock_timestamp() - interval '1 second'"
            " WHERE run_id = %s", (run_id,),
        )
    assert not store.append(run_id, execution_id, {"kind": "late"})
    assert not store.finish(run_id, execution_id, status="completed", report={})
    assert store.expire() == 1
    assert store.expire() == 0
    assert not store.append(run_id, execution_id, {"kind": "late"})
    assert store.claim() is None
    assert store.get(run_id)["status"] == "failed"
    assert store.get(run_id)["stop_reason"] == "lease_expired"
    assert store.evidence(run_id) == [evidence]
    assert store.events(run_id)[-1]["stop_reason"] == "lease_expired"
