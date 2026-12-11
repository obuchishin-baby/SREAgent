import json
from collections.abc import Mapping
from pathlib import Path
from time import monotonic
import sqlite3

from pydantic import JsonValue

from sre_agent.domain.models import Coverage, RunContext, SourceRecord, TimeWindow, ToolResult, ToolStatus
from sre_agent.tools.public_data import SOURCE, TEST_SOURCE
from sre_agent.tools.traces import redact_parent
from sre_agent.tools.trace_index import TraceIndex
from sre_agent.tools.metric_series import metric_dimensions


MODALITIES = frozenset({"metrics", "logs", "diagnostics"})
PUBLIC_MODALITIES = frozenset({"traces", "topology"})
AVAILABILITY = {
    "unavailable": ToolStatus.UNAVAILABLE,
    "timeout": ToolStatus.TIMEOUT,
    "error": ToolStatus.ERROR,
}


def matches_filters(content, match, modality):
    for key, expected in match.items():
        if modality == "metrics" and key == "dimensions":
            labels = metric_dimensions(content)
            if any(labels.get(name) != value for name, value in expected.items()):
                return False
        elif key not in content or content[key] != expected:
            return False
    return True


class SnapshotReader:
    def __init__(self, root: Path, *, clock=monotonic):
        self.root = root.resolve()
        self.clock = clock
        manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
        self.source = manifest.get("source")
        self.public_multimodal = manifest.get("source") in {SOURCE, TEST_SOURCE, "ops-lite-telemetry-v1"}
        self.cases = {case["case_id"]: case for case in manifest["cases"]}
        self.trace_indexes = {}
        self.metric_cache = {}
        self.metric_offsets = {}
        if len(self.cases) != len(manifest["cases"]):
            raise ValueError("duplicate snapshot IDs")

    def clear_trace_indexes(self):
        for index in self.trace_indexes.values():
            index.close()
        self.trace_indexes.clear()
        self.metric_cache.clear()
        self.metric_offsets.clear()

    def prepare_traces(self, case_id, *, timeout=60, max_records=1_000_000, max_bytes=256*1024*1024):
        started = self.clock()
        path = self.root / case_id / "traces.jsonl"
        if case_id not in self.cases or not path.resolve().is_relative_to(self.root):
            return {"status": "rejected", "elapsed_seconds": self.clock() - started}
        existing = self.trace_indexes.pop(case_id, None)
        self.clear_trace_indexes()
        try:
            if existing is not None:
                existing.deadline = started + timeout
                if existing.matches(path):
                    self.trace_indexes[case_id] = existing
                    return {"status": "ok", "records": existing.records, "reused": True,
                            "sha256": existing.digest.hexdigest(), "version": "trace-index-v1",
                            "elapsed_seconds": self.clock() - started}
                existing.close()
                existing = None
            index = TraceIndex(path, clock=self.clock, timeout=max(0, timeout-(self.clock()-started)),
                               max_records=max_records, max_bytes=max_bytes)
            self.trace_indexes[case_id] = index
            return {"status": "ok", "records": index.records, "reused": False,
                    "sha256": index.digest.hexdigest(), "version": "trace-index-v1",
                    "elapsed_seconds": self.clock() - started}
        except (OSError, ValueError, TypeError, TimeoutError, sqlite3.Error) as error:
            if existing is not None:
                existing.close()
            return {"status": "timeout" if isinstance(error, TimeoutError) else "error",
                    "error": str(error), "elapsed_seconds": self.clock() - started}

    def read(
        self,
        context: RunContext,
        modality: str,
        service: str,
        window: TimeWindow,
        *,
        match: Mapping[str, JsonValue] | None = None,
    ) -> ToolResult:
        source = f"snapshot:{context.dataset_snapshot_id}:{modality}"

        def result(status: ToolStatus, error: str | None = None) -> ToolResult:
            return ToolResult(status=status, source=source, query_window=window, error=error)

        if service not in context.allowed_services:
            return result(ToolStatus.REJECTED, "service outside authorized scope")
        if window.start < context.request.window_start or window.end > context.request.window_end:
            return result(ToolStatus.REJECTED, "window outside authorized scope")
        case = self.cases.get(context.dataset_snapshot_id)
        if case is None or (modality not in MODALITIES
                            and not (self.public_multimodal and modality in PUBLIC_MODALITIES)):
            return result(ToolStatus.UNAVAILABLE, "snapshot or modality not available")
        availability = case["modalities"].get(modality, "unavailable")
        if availability != "available":
            return result(AVAILABILITY.get(availability, ToolStatus.ERROR), "source did not provide records")
        path = self.root / context.dataset_snapshot_id / f"{modality}.jsonl"
        if not path.resolve().is_relative_to(self.root):
            return result(ToolStatus.REJECTED, "snapshot path outside configured root")

        started = self.clock()
        try:
            coverage = TimeWindow.model_validate(case["window"])
            start, end = max(window.start, coverage.start), min(window.end, coverage.end)
            if start >= end:
                return result(ToolStatus.UNAVAILABLE, "snapshot does not cover the query window")
            covered = TimeWindow(start=start, end=end)
            records, observed = self._scan(
                path, service, covered, match or {}, context.budget.tool_record_limit,
                started + context.budget.tool_timeout_seconds, modality, context.allowed_services,
            )
        except TimeoutError:
            return result(ToolStatus.TIMEOUT, "snapshot read timed out")
        except (OSError, ValueError, TypeError, KeyError):
            return result(ToolStatus.ERROR, "snapshot is unreadable or malformed")
        source_sampled = modality in case.get("truncated_modalities", [])
        truncated = observed > len(records) or source_sampled
        return ToolResult(
            status=ToolStatus.OK if records else ToolStatus.EMPTY,
            source=source, query_window=window, records=records, truncated=truncated,
            coverage=Coverage(observed=observed, window=covered), source_sampled=source_sampled,
        )

    def _scan(self, path, service, covered, match, limit, deadline, modality, allowed_services):
        records = []
        observed = 0
        if modality == "metrics" and set(match) <= {"signal", "dimensions"}:
            stamp = path.stat()
            cached = next((offsets for key, offsets in self.metric_offsets.items()
                           if key[0] == path.parent.name and service in key[1]
                           and key[2].start <= covered.start and covered.end <= key[2].end
                           and key[-2:] == (stamp.st_size, stamp.st_mtime_ns)), None)
            if cached is not None:
                with path.open("rb") as stream:
                    for index, (instant, offset, signal, dimensions) in enumerate(cached.get(service, [])):
                        if index % 1024 == 0 and self.clock() >= deadline:
                            raise TimeoutError
                        if (not covered.start <= instant < covered.end
                                or not matches_filters({"signal": signal, "dimensions": dimensions}, match, "metrics")):
                            continue
                        observed += 1
                        if len(records) < limit:
                            stream.seek(offset)
                            records.append(SourceRecord.model_validate_json(stream.readline()))
                return tuple(records), observed
        if modality == "traces" and path.parent.name in self.trace_indexes:
            index = self.trace_indexes[path.parent.name]
            for record in index.scan(service, covered, deadline, self.clock):
                record = redact_parent(record, allowed_services)
                if any(record.content.get(key) != value for key, value in match.items()):
                    continue
                observed += 1
                if len(records) < limit:
                    records.append(record)
            return tuple(records), observed
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if self.clock() >= deadline:
                    raise TimeoutError
                record = SourceRecord.model_validate_json(line)
                if record.entity != service or not record.applies_to(covered):
                    continue
                if modality == "traces":
                    record = redact_parent(record, allowed_services)
                if not matches_filters(record.content, match, modality):
                    continue
                observed += 1
                if len(records) < limit:
                    records.append(record)
        if self.clock() >= deadline:
            raise TimeoutError
        return tuple(records), observed
