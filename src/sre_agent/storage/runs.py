from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from hashlib import sha256
import json

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from sre_agent.domain.models import Evidence, RunInput, RunStatus
from sre_agent.domain.investigation import ContextManifest
from sre_agent.storage.workflow_events import expand_workflow_events
from sre_agent.storage.leases import (
    EXPIRY_BATCH_SIZE,
    claim_run,
    expire_batch,
    finish_run,
    insert_event,
    lock_live_execution,
)


class IdempotencyConflict(Exception):
    """The idempotency key is already bound to a different request."""


def rebuild_model_input(events, evidence, request_id: str) -> tuple[list[dict], list[dict], ContextManifest | str]:
    """Return exactly the recorded request; old events remain explicitly unknown."""
    events = expand_workflow_events(events)
    event = next((item for item in events if item.get("kind") == "model_input"
                  and item.get("request_id") == request_id), None)
    if event is None or not event.get("input_payload") or not event.get("context_manifest"):
        return [], [], "not_recorded"
    payload = event["input_payload"]
    messages, schemas = payload.get("messages"), payload.get("schemas")
    if not isinstance(messages, list) or not isinstance(schemas, list):
        raise ValueError("recorded input payload is malformed")
    digest = sha256(json.dumps([messages, schemas], ensure_ascii=False,
        sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    if digest != event.get("payload_digest"):
        raise ValueError("model input payload digest mismatch")
    manifest = ContextManifest.model_validate(event["context_manifest"])
    if manifest.request_id != request_id or manifest.payload_digest != digest:
        raise ValueError("model input manifest digest or request mismatch")
    user_payload = next((json.loads(message["content"]) for message in messages
        if message.get("role") == "user" and isinstance(message.get("content"), str)), {})
    delivered = user_payload.get("evidence", ()) if isinstance(user_payload, dict) else ()
    for record in manifest.delivered:
        item = next((entry for entry in delivered if entry.get("evidence_id") == record.evidence_id
                     and entry.get("atomic_group_id") == record.atomic_group_id), None)
        if (item is None or item.get("fields") != record.field_values
                or item.get("content_digest") != record.content_digest):
            raise ValueError("manifest delivered fields differ from recorded input")
        if record.text_range is not None:
            excerpt = item.get("text_excerpt", {})
            if (excerpt.get("start"), excerpt.get("end")) != record.text_range:
                raise ValueError("manifest text range differs from recorded input")
    known = {item.get("evidence_id"): item.get("content_digest") for item in evidence
             if isinstance(item, dict)}
    for record in manifest.delivered:
        if record.evidence_id in known and known[record.evidence_id] not in (None, record.content_digest):
            raise ValueError("stored evidence digest differs from recorded input")
    return messages, schemas, manifest


class RunStore:
    def __init__(self, dsn: str):
        self.dsn = dsn

    @contextmanager
    def _transaction(self) -> Iterator[psycopg.Connection[DictRow]]:
        with psycopg.connect(self.dsn, connect_timeout=5, row_factory=dict_row) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            db.execute("""
                SET LOCAL lock_timeout = '3s';
                SET LOCAL statement_timeout = '5s';
                SET LOCAL idle_in_transaction_session_timeout = '5s';
                SET LOCAL TIME ZONE 'UTC';
            """)
            yield db

    def migrate(self) -> None:
        migration = Path(__file__).resolve().parents[3] / "migrations" / "001_core.sql"
        script = migration.read_text(encoding="utf-8")
        with self._transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(4101, hashtext(current_schema()))")
            db.execute(script)

    def submit(
        self, request: RunInput, config: dict, idempotency_key: str | None = None,
    ) -> dict:
        canonical = request.model_dump(mode="json")
        with self._transaction() as db:
            inserted = db.execute(
                """
                INSERT INTO runs (run_id, idempotency_key, request, config)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (idempotency_key) DO NOTHING
                RETURNING run_id, status
                """,
                (str(uuid4()), idempotency_key, Jsonb(canonical), Jsonb(config)),
            ).fetchone()
            if inserted is not None:
                return inserted

            # The conflicting insert may have committed after the INSERT's snapshot.
            existing = db.execute(
                "SELECT run_id, status, request FROM runs WHERE idempotency_key = %s",
                (idempotency_key,),
            ).fetchone()
            if existing["request"] != canonical:
                raise IdempotencyConflict("Idempotency key already belongs to another request")
            return {"run_id": existing["run_id"], "status": existing["status"]}

    def get(self, run_id: str) -> dict | None:
        with self._transaction() as db:
            return db.execute(
                """
                SELECT run_id, request, config, status, report, raw_candidate, stop_reason,
                       created_at, started_at, finished_at, lease_expires_at
                FROM runs WHERE run_id = %s
                """,
                (run_id,),
            ).fetchone()

    def events(self, run_id: str, after: int = 0, limit: int = 50) -> list[dict]:
        with self._transaction() as db:
            rows = db.execute(
                """
                SELECT seq, payload, created_at FROM run_events
                WHERE run_id = %s AND seq > %s ORDER BY seq LIMIT %s
                """,
                (run_id, after, limit),
            ).fetchall()
            return [
                {**row["payload"], "seq": row["seq"], "created_at": row["created_at"]}
                for row in rows
            ]

    def evidence(self, run_id: str) -> list[dict]:
        with self._transaction() as db:
            rows = db.execute(
                """
                SELECT payload FROM run_evidence WHERE run_id = %s
                ORDER BY event_seq, evidence_id
                """,
                (run_id,),
            ).fetchall()
            return [row["payload"] for row in rows]

    def claim(self, lease_seconds: int = 240) -> dict | None:
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        with self._transaction() as db:
            return claim_run(db, lease_seconds)

    def append(
        self, run_id: str, execution_id: str, event: dict,
        evidence: Iterable[Evidence | dict] = (),
    ) -> bool:
        with self._transaction() as db:
            if not lock_live_execution(db, run_id, execution_id):
                return False
            seq = insert_event(db, run_id, event)
            records = []
            for item in evidence:
                payload = item.model_dump(mode="json") if isinstance(item, Evidence) else item
                if payload.get("run_id", run_id) != run_id:
                    raise ValueError("Evidence belongs to another run")
                records.append((
                    run_id, payload["evidence_id"], seq, Jsonb({**payload, "run_id": run_id}),
                ))
            if records:
                db.cursor().executemany(
                    """
                    INSERT INTO run_evidence (run_id, evidence_id, event_seq, payload)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (run_id, evidence_id) DO NOTHING
                    """,
                    records,
                )
            return True

    def finish(
        self, run_id: str, execution_id: str, *, status: RunStatus | str,
        report=None, raw_candidate=None, stop_reason: str | None = None,
    ) -> bool:
        status = RunStatus(status)
        if status not in (RunStatus.COMPLETED, RunStatus.FAILED):
            raise ValueError("finish requires completed or failed")
        with self._transaction() as db:
            if not lock_live_execution(db, run_id, execution_id):
                return False
            finish_run(
                db, run_id, status=status, report=report,
                raw_candidate=raw_candidate, stop_reason=stop_reason,
            )
            return True

    def expire(self) -> int:
        total = 0
        while True:
            with self._transaction() as db:
                count = expire_batch(db)
            total += count
            if count < EXPIRY_BATCH_SIZE:
                return total
