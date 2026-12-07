import hashlib
import sqlite3
from time import monotonic

from sre_agent.domain.models import SourceRecord


class TraceIndex:
    """A temporary, bounded index derived exclusively from snapshot observations."""

    def __init__(self, path, *, clock=monotonic, timeout=60, max_records=1_000_000, max_bytes=256*1024*1024):
        self.connection = sqlite3.connect(":memory:")
        self.connection.execute("PRAGMA max_page_count=131072")
        self.records = 0
        self.digest = hashlib.sha256()
        self.started = clock()
        self.deadline = self.started + timeout
        self.clock = clock
        consumed = 0
        try:
            self.connection.execute("CREATE TABLE spans (entity TEXT, instant REAL, trace TEXT, span TEXT, parent TEXT, payload TEXT)")
            with path.open("rb") as stream:
                for line in stream:
                    self.check_deadline()
                    consumed += len(line)
                    if self.records >= max_records or consumed > max_bytes:
                        raise ValueError("trace preparation resource limit")
                    self.digest.update(line)
                    record = SourceRecord.model_validate_json(line)
                    if record.event_time is not None:
                        self.connection.execute("INSERT INTO spans VALUES (?, ?, ?, ?, ?, ?)", (
                            record.entity, record.event_time.timestamp(), record.content.get("trace_id"),
                            record.content.get("span_id"), record.content.get("parent_span_id"), record.model_dump_json()))
                    self.records += 1
            self.connection.execute("CREATE INDEX service_time ON spans(entity, instant)")
            self.connection.execute("CREATE INDEX trace_span ON spans(trace, span)")
            self.connection.execute("CREATE INDEX trace_parent ON spans(trace, parent)")
            self.connection.commit()
            self.check_deadline()
        except Exception:
            self.close()
            raise

    def check_deadline(self):
        if self.clock() >= self.deadline:
            raise TimeoutError("trace preparation timed out")

    def matches(self, path):
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                self.check_deadline()
                digest.update(block)
        return digest.hexdigest() == self.digest.hexdigest()

    def scan(self, service, window, deadline, clock):
        for (payload,) in self.connection.execute(
            "SELECT payload FROM spans WHERE entity=? AND instant>=? AND instant<? ORDER BY instant, rowid",
            (service, window.start.timestamp(), window.end.timestamp()),
        ):
            if clock() >= deadline:
                raise TimeoutError("indexed trace query timed out")
            yield SourceRecord.model_validate_json(payload)

    def related(self, service, window, allowed, deadline, clock):
        placeholders = ",".join("?" for _ in allowed)
        # Fetch every duplicate of each selected identifier so ambiguity remains
        # visible, while unrelated descendants stay out of the decoded records.
        query = f"""WITH callers AS (
                SELECT trace, span FROM spans WHERE entity=? AND instant>=? AND instant<?),
            selected AS (SELECT trace, span FROM callers UNION
                SELECT child.trace, child.span FROM spans child JOIN callers parent
                ON child.trace=parent.trace AND child.parent=parent.span)
            SELECT payload FROM spans WHERE entity IN ({placeholders})
                AND instant>=? AND instant<? AND (trace,span) IN selected ORDER BY rowid"""
        parameters = (service, window.start.timestamp(), window.end.timestamp(), *sorted(allowed),
                      window.start.timestamp(), window.end.timestamp())
        self.connection.set_progress_handler(lambda: int(clock() >= deadline), 1000)
        try:
            for (payload,) in self.connection.execute(query, parameters):
                if clock() >= deadline:
                    raise TimeoutError("indexed dependency query timed out")
                yield SourceRecord.model_validate_json(payload)
        except sqlite3.OperationalError as error:
            raise TimeoutError("indexed dependency query interrupted") from error
        finally:
            self.connection.set_progress_handler(None, 0)

    def close(self):
        self.connection.close()
