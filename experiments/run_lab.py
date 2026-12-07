import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue
from threading import Lock
from time import perf_counter
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


LOOKUP = "SELECT sum(length(payload)) FROM lab_orders WHERE lookup_key = %s"
LOOKUP_KEY = 42
REQUESTS = 12
CAPACITY = 2
WAIT_SECONDS = .35


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def isolated_database(admin_dsn):
    options = conninfo_to_dict(admin_dsn)
    allowed_hosts = {"127.0.0.1", "::1", "localhost"}
    if options.get("host") not in allowed_hosts or options.get("hostaddr", options["host"]) not in allowed_hosts:
        raise ValueError("the experiment requires a loopback PostgreSQL control connection")
    name = f"sre_fault_lab_{uuid4().hex}"
    identifier = sql.Identifier(name)
    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
        if admin.execute("SELECT inet_server_addr()::text").fetchone()[0] not in {"127.0.0.1/32", "::1/128"}:
            raise ValueError("the connected PostgreSQL server is not on loopback")
        admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        try:
            yield name, make_conninfo(admin_dsn, dbname=name)
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(identifier))


class LookupApp:
    def __init__(self, connections):
        self._pool = Queue()
        for slot, db in enumerate(connections, 1):
            self._pool.put((slot, db))
        self._lock = Lock()
        self._active = {}
        self._events = []
        self._peak = 0

    def _event(self, event, request_id=None, **fields):
        self._events.append({"event": event, "request_id": request_id, "time": now(),
                             "checked_out": len(self._active), "capacity": CAPACITY} | fields)

    def request(self, request_id, *, release_on_exit):
        waiting_since = perf_counter()
        try:
            slot, conn = self._pool.get(timeout=WAIT_SECONDS)
        except Empty:
            with self._lock:
                self._event("pool_timeout", request_id, wait_ms=(perf_counter() - waiting_since) * 1000)
            return
        pid = conn.info.backend_pid
        acquired = perf_counter()
        with self._lock:
            self._active[slot] = (conn, request_id)
            self._peak = max(self._peak, len(self._active))
            self._event("checkout", request_id, connection_id=slot, backend_pid=pid,
                        wait_ms=(acquired - waiting_since) * 1000)
        try:
            started = perf_counter()
            value, = conn.execute(LOOKUP, (LOOKUP_KEY,)).fetchone()
            query_ms = (perf_counter() - started) * 1000
            with self._lock:
                self._event("query_finished", request_id, connection_id=slot, backend_pid=pid,
                            query_ms=query_ms, result=value)
        finally:
            with self._lock:
                self._event("request_end", request_id, connection_id=slot, backend_pid=pid,
                            held_ms=(perf_counter() - acquired) * 1000)
                if release_on_exit:
                    self._return(slot)

    def _return(self, slot):
        conn, request_id = self._active.pop(slot)
        self._event("return", request_id, connection_id=slot, backend_pid=conn.info.backend_pid)
        self._pool.put((slot, conn))

    def repair(self):
        with self._lock:
            before = len(self._events)
            for slot in list(self._active):
                self._return(slot)
            return self._events[before:]

    def phase(self, label, *, release_on_exit=True):
        self._events = []
        self._peak = 0
        start = now()
        with ThreadPoolExecutor(max_workers=4) as workers:
            futures = [workers.submit(self.request, f"{label}-{i + 1}", release_on_exit=release_on_exit)
                       for i in range(REQUESTS)]
            for future in futures:
                future.result()
        for slot, (connection, request_id) in self._active.items():
            self._event("lease_observed", request_id, connection_id=slot,
                        backend_pid=connection.info.backend_pid, lifecycle_events_complete=True)
        return {"phase": label, "start": start, "end": now(), "events": self._events.copy(),
                "pool_after": {"checked_out": len(self._active), "capacity": CAPACITY, "peak": self._peak}}


def create_index(db):
    db.execute("CREATE INDEX lab_orders_lookup ON lab_orders (lookup_key)")
    db.execute("ANALYZE lab_orders")


def run_experiment(admin_dsn, rows):
    with isolated_database(admin_dsn) as (name, dsn):
        with (psycopg.connect(dsn, autocommit=True) as db,
              psycopg.connect(dsn, autocommit=True) as first,
              psycopg.connect(dsn, autocommit=True) as second):
            db.execute("CREATE TABLE lab_orders (lookup_key int, payload text)")
            db.execute("INSERT INTO lab_orders SELECT g %% 12000, repeat(md5(g::text), 15) "
                       "FROM generate_series(1, %s) AS series(g)", (rows,))
            create_index(db)
            app = LookupApp((first, second))
            lifecycle = [app.phase("healthy"), app.phase("leaking", release_on_exit=False)]
            repair = app.repair()
            lifecycle.append(app.phase("return_restored"))
            index = []
            for phase in ("indexed", "unindexed", "index_restored"):
                if phase == "unindexed":
                    db.execute("DROP INDEX lab_orders_lookup")
                elif phase == "index_restored":
                    create_index(db)
                plan = db.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + LOOKUP, (LOOKUP_KEY,)).fetchone()[0]
                index_present = db.execute("SELECT to_regclass('lab_orders_lookup') IS NOT NULL").fetchone()[0]
                plan_time = now()
                index.append(app.phase(phase) | {"plan": plan, "index_present": index_present,
                                                 "plan_observed_at": plan_time})
            return {"database": name, "postgresql": db.info.server_version, "rows": rows,
                    "load": {"requests_per_phase": REQUESTS, "workers": 4, "pool_capacity": CAPACITY,
                             "pool_wait_seconds": WAIT_SECONDS}, "lifecycle": lifecycle, "repair": repair, "index": index}


def main():
    parser = argparse.ArgumentParser(description="Run the two real failure mechanisms in a fresh local PostgreSQL database.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rows", type=int, default=250000)
    args = parser.parse_args()
    if not 30000 <= args.rows <= 1000000:
        parser.error("rows must be between 30000 and 1000000")
    dsn = os.getenv("SRE_LAB_ADMIN_URL")
    if not dsn:
        parser.error("set SRE_LAB_ADMIN_URL to the isolated local PostgreSQL control connection")
    if args.output.exists():
        parser.error("experiment output already exists")
    result = run_experiment(dsn, args.rows)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
