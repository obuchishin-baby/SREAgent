"""Durable parent reservations shared by evaluation stages and revisions."""

import hashlib
import json
import sqlite3
from contextlib import closing
from decimal import Decimal
from pathlib import Path

from .batch_budget import BudgetExceeded, amount


def _fingerprint(value):
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


class CampaignLedger:
    """Reserve a campaign position before its immutable stage batch dispatches it."""

    def __init__(self, path, config):
        phases = config["phase_positions"]
        positions = config["max_positions"]
        if (not isinstance(phases, dict) or not phases
                or any(not isinstance(phase, str) or not phase or type(limit) is not int or limit <= 0
                       for phase, limit in phases.items())
                or type(positions) is not int or positions <= 0 or sum(phases.values()) != positions):
            raise ValueError("invalid campaign position limits")
        self.phases = phases.copy()
        self.max_positions = positions
        self.max_cost = amount(config["max_total_cost_usd"])
        fingerprint = _fingerprint(config)
        path = Path(path)
        with closing(sqlite3.connect(path)) as setup, setup:
            setup.execute("BEGIN IMMEDIATE")
            setup.execute("CREATE TABLE IF NOT EXISTS campaign "
                          "(id INTEGER PRIMARY KEY CHECK(id=1), hash TEXT NOT NULL)")
            setup.execute("CREATE TABLE IF NOT EXISTS stages "
                          "(stage_id TEXT PRIMARY KEY, phase TEXT NOT NULL, hash TEXT NOT NULL, "
                          "slots_json TEXT NOT NULL)")
            setup.execute("CREATE TABLE IF NOT EXISTS reservations "
                          "(slot TEXT PRIMARY KEY, stage_id TEXT NOT NULL, cap TEXT NOT NULL, "
                          "known_cost TEXT, state TEXT NOT NULL)")
            setup.execute("INSERT OR IGNORE INTO campaign VALUES (1, ?)", (fingerprint,))
        self._db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=rw", uri=True)
        if self._db.execute("SELECT hash FROM campaign WHERE id=1").fetchone() != (fingerprint,):
            self._db.close()
            raise ValueError("campaign changed")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._db.close()

    def register_stage(self, stage_id, phase, manifest):
        if not isinstance(stage_id, str) or not stage_id or phase not in self.phases:
            raise ValueError("invalid campaign stage")
        slots = manifest["slots"]
        if (not isinstance(slots, list) or not slots or len(slots) != len(set(slots))
                or any(not isinstance(slot, str) or not slot for slot in slots)
                or type(manifest.get("max_runs")) is not int or manifest["max_runs"] != len(slots)):
            raise ValueError("invalid frozen stage slots")
        amount(manifest["max_total_cost_usd"])
        fingerprint = _fingerprint(manifest)
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            existing = self._db.execute(
                "SELECT phase, hash FROM stages WHERE stage_id=?", (stage_id,)).fetchone()
            if existing:
                if existing != (phase, fingerprint):
                    raise ValueError("stage manifest changed")
                return False
            declared = [
                (prior_phase, set(json.loads(encoded)))
                for prior_phase, encoded in self._db.execute("SELECT phase, slots_json FROM stages")
            ]
            if any(set(slots) & prior_slots for _, prior_slots in declared):
                raise ValueError("position already declared in another stage")
            if len(slots) + sum(len(prior_slots) for prior_phase, prior_slots in declared
                                if prior_phase == phase) > self.phases[phase]:
                raise BudgetExceeded("campaign phase position limit")
            self._db.execute("INSERT INTO stages VALUES (?, ?, ?, ?)",
                             (stage_id, phase, fingerprint, json.dumps(slots)))
        return True

    def reserved_or_known_cost(self):
        return sum((amount(value) for (value,) in self._db.execute(
            "SELECT COALESCE(known_cost, cap) FROM reservations")), Decimal(0))

    def reserve(self, stage_id, slot, cap):
        reservation = amount(cap)
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            stage = self._db.execute("SELECT slots_json FROM stages WHERE stage_id=?",
                                     (stage_id,)).fetchone()
            if stage is None or slot not in json.loads(stage[0]):
                raise ValueError("slot absent from frozen campaign stage")
            existing = self._db.execute("SELECT stage_id, cap FROM reservations WHERE slot=?",
                                        (slot,)).fetchone()
            if existing:
                if existing != (stage_id, str(reservation)):
                    raise ValueError("position reservation changed")
                return False
            if self.reserved_or_known_cost() + reservation > self.max_cost:
                raise BudgetExceeded("campaign cost limit")
            if self._db.execute("SELECT count(*) FROM reservations").fetchone()[0] >= self.max_positions:
                raise BudgetExceeded("campaign position limit")
            self._db.execute("INSERT INTO reservations VALUES (?, ?, ?, NULL, 'reserved')",
                             (slot, stage_id, str(reservation)))
        return True

    def finish(self, stage_id, slot, *, cost):
        known = str(amount(cost)) if cost is not None else None
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            existing = self._db.execute("SELECT stage_id, state FROM reservations WHERE slot=?",
                                        (slot,)).fetchone()
            if existing is None or existing[0] != stage_id:
                raise ValueError("position was not reserved in this stage")
            if existing[1] != "reserved":
                raise ValueError("position already finished")
            self._db.execute("UPDATE reservations SET known_cost=?, state='finished' WHERE slot=?",
                             (known, slot))

    def records(self):
        return {slot: {"stage_id": stage_id, "cap": cap,
                       "known_cost": known_cost, "state": state}
                for slot, stage_id, cap, known_cost, state in self._db.execute(
                    "SELECT slot, stage_id, cap, known_cost, state FROM reservations")}


def reserve_stage_slot(campaign: CampaignLedger, batch, stage_id, slot, cap):
    """Persist the parent reservation first; a child failure keeps its cap held."""
    campaign.reserve(stage_id, slot, cap)
    parent = campaign.records()[slot]
    child = batch.position(slot)
    if child is not None and child["result"] is not None:
        if parent["state"] == "reserved":
            campaign.finish(stage_id, slot, cost=child["known_cost"])
        return False
    if parent["state"] == "finished":
        return False
    return batch.reserve(slot, cap)
