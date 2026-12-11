import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


MILLION = Decimal(1_000_000)


class BudgetExceeded(RuntimeError):
    pass


def amount(value):
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise ValueError("cost must be finite and nonnegative")
    return result


@dataclass(frozen=True)
class Price:
    input_per_million: str
    output_per_million: str

    def upper_bound(self, input_tokens, output_tokens, requests=1):
        if any(type(value) is not int or value < 0 for value in (input_tokens, output_tokens, requests)):
            raise ValueError("invalid token or request count")
        charge = input_tokens * amount(self.input_per_million) + output_tokens * amount(self.output_per_million)
        return charge * requests / MILLION


class BatchLedger:
    """Record reservations before dispatch, with the entire batch pinned to one manifest."""

    def __init__(self, path, manifest):
        fingerprint = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.slots = frozenset(manifest["slots"])
        self.max_runs = manifest["max_runs"]
        self.max_cost = amount(manifest["max_total_cost_usd"])
        if (not self.slots or len(self.slots) != len(manifest["slots"])
                or type(self.max_runs) is not int or self.max_runs <= 0):
            raise ValueError("invalid batch limits or slots")
        with closing(sqlite3.connect(path)) as setup, setup:
            setup.execute("BEGIN IMMEDIATE")
            setup.execute("CREATE TABLE IF NOT EXISTS manifest (id INTEGER PRIMARY KEY CHECK(id=1), hash TEXT)")
            setup.execute(
                "CREATE TABLE IF NOT EXISTS attempts ("
                "slot TEXT PRIMARY KEY, cap TEXT NOT NULL, known_cost TEXT, result TEXT)"
            )
            setup.execute("INSERT OR IGNORE INTO manifest VALUES (1, ?)", (fingerprint,))
        self._db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=rw", uri=True)
        try:
            if self._db.execute("SELECT hash FROM manifest WHERE id=1").fetchone() != (fingerprint,):
                raise ValueError("batch manifest changed")
        except BaseException:
            self._db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._db.close()

    def reserved_or_known_cost(self):
        rows = self._db.execute("SELECT COALESCE(known_cost, cap) FROM attempts")
        return sum((amount(row[0]) for row in rows), Decimal(0))

    def reserve(self, slot, cap):
        if slot not in self.slots:
            raise ValueError("slot absent from frozen batch")
        reservation = amount(cap)
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            if self._db.execute("SELECT 1 FROM attempts WHERE slot=?", (slot,)).fetchone():
                return False
            if self._db.execute("SELECT count(*) FROM attempts").fetchone()[0] >= self.max_runs:
                raise BudgetExceeded("batch run limit")
            if self.reserved_or_known_cost() + reservation > self.max_cost:
                raise BudgetExceeded("batch cost limit")
            self._db.execute("INSERT INTO attempts VALUES (?, ?, NULL, NULL)", (slot, str(reservation)))
        return True

    def finish(self, slot, result, *, cost):
        if result["status"] not in {"completed", "failed"}:
            raise ValueError("invalid terminal batch result")
        known = str(amount(cost)) if cost is not None else None
        payload = json.dumps(result, allow_nan=False)
        with self._db:
            update = self._db.execute(
                "UPDATE attempts SET known_cost=?, result=? WHERE slot=? AND result IS NULL",
                (known, payload, slot),
            )
            if update.rowcount != 1:
                raise ValueError("slot has no pending reservation")

    def records(self):
        return {
            slot: json.loads(result) if result is not None else {"status": "failed", "failure": "interrupted"}
            for slot, result in self._db.execute("SELECT slot, result FROM attempts")
        }

    def position(self, slot):
        """Expose a saved position for conservative parent-ledger recovery."""
        row = self._db.execute(
            "SELECT cap, known_cost, result FROM attempts WHERE slot=?", (slot,)).fetchone()
        return ({"cap": row[0], "known_cost": row[1],
                 "result": json.loads(row[2]) if row[2] is not None else None}
                if row is not None else None)
