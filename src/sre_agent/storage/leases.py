from uuid import uuid4

from psycopg import Connection
from psycopg.types.json import Jsonb

from sre_agent.domain.models import RunStatus


def claim_run(db: Connection, lease_seconds: int) -> dict | None:
    return db.execute(
        """
        WITH next_run AS (
            SELECT run_id FROM runs WHERE status = 'queued'
            ORDER BY created_at, run_id LIMIT 1 FOR UPDATE SKIP LOCKED
        )
        UPDATE runs AS run
        SET status = 'running', execution_id = %s, started_at = clock_timestamp(),
            lease_expires_at = clock_timestamp() + %s * interval '1 second'
        FROM next_run WHERE run.run_id = next_run.run_id
        RETURNING run.run_id, run.execution_id, run.request, run.config, run.status,
                  run.started_at, run.lease_expires_at
        """,
        (str(uuid4()), lease_seconds),
    ).fetchone()


def lock_live_execution(db: Connection, run_id: str, execution_id: str) -> bool:
    locked = db.execute(
        """
        SELECT lease_expires_at FROM runs
        WHERE run_id = %s AND execution_id = %s AND status = 'running'
        FOR UPDATE
        """,
        (run_id, execution_id),
    ).fetchone()
    if locked is None:
        return False
    # Check the database clock after acquiring the lock, including any time spent waiting.
    return db.execute(
        "SELECT %s > clock_timestamp() AS live", (locked["lease_expires_at"],),
    ).fetchone()["live"]


def insert_event(db: Connection, run_id: str, event: dict) -> int:
    # The caller holds the run row lock, which serializes sequence assignment.
    return db.execute(
        """
        INSERT INTO run_events (run_id, seq, payload)
        SELECT %s, COALESCE(MAX(seq), 0) + 1, %s
        FROM run_events WHERE run_id = %s
        RETURNING seq
        """,
        (run_id, Jsonb(event), run_id),
    ).fetchone()["seq"]


def finish_run(
    db: Connection, run_id: str, *, status: RunStatus, report, raw_candidate, stop_reason,
) -> None:
    db.execute(
        """
        UPDATE runs SET status = %s, report = %s, raw_candidate = %s, stop_reason = %s,
                        finished_at = clock_timestamp(), lease_expires_at = NULL
        WHERE run_id = %s
        """,
        (
            status.value, None if report is None else Jsonb(report),
            None if raw_candidate is None else Jsonb(raw_candidate), stop_reason, run_id,
        ),
    )
    insert_event(db, run_id, {
        "kind": "finished", "status": status.value, "stop_reason": stop_reason,
    })


EXPIRY_BATCH_SIZE = 50


def expire_batch(db: Connection) -> int:
    expired = db.execute(
        """
        SELECT run_id FROM runs
        WHERE status = 'running' AND lease_expires_at <= statement_timestamp()
        ORDER BY lease_expires_at, run_id LIMIT %s FOR UPDATE SKIP LOCKED
        """,
        (EXPIRY_BATCH_SIZE,),
    ).fetchall()
    for row in expired:
        finish_run(
            db, row["run_id"], status=RunStatus.FAILED,
            report=None, raw_candidate=None, stop_reason="lease_expired",
        )
    return len(expired)
