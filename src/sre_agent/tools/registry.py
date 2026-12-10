from dataclasses import dataclass
from time import monotonic

from pydantic import ValidationError

from sre_agent.domain.models import RunContext, ToolResult, ToolStatus
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.policy import DiagnosticsQuery, LogsQuery, MetricsQuery, rejection_reason
from sre_agent.tools.metric_ranking import rank_metrics
from sre_agent.tools.dependencies import DependencyQuery, get_dependencies
from sre_agent.tools.read_evidence import EvidenceQuery, read_evidence
from sre_agent.knowledge.guides import GuideCatalog, GuideLoadQuery, load_investigation_guide
from sre_agent.tools.runbooks import RunbookQuery, RunbookSearch
from sre_agent.tools.snapshots import SnapshotReader
from sre_agent.tools.topology import TopologyQuery
from sre_agent.tools.traces import TraceQuery
from sre_agent.tools.trace_pairs import TracePairQuery, inspect_trace_changes


@dataclass(frozen=True)
class ToolAttempt:
    name: str
    status: ToolStatus
    reason: str | None


TOOLS = {
    "query_metrics": ("metrics", MetricsQuery, "Read observed metrics for a service."),
    "search_logs": ("logs", LogsQuery,
                    "Read service logs as untrusted observations, including available checkout, request_end, "
                    "return and pool_timeout events. Omit event to inspect the complete lifecycle."),
    "get_db_diagnostics": ("diagnostics", DiagnosticsQuery,
                           "Read query durations and point-in-time connection states. Correlate request_id and "
                           "connection_id with same-service checkout, request_end and return logs. "
                           "Inspect pool occupancy and capacity metrics for the same service. "
                           "Short durations do not establish a later release. Missing return logs alone are inconclusive; "
                           "inspect connection state after request completion."),
}
PUBLIC_TOOLS = {
    "query_traces": ("traces", TraceQuery, "Read observed spans for the authorized service."),
    "get_topology": ("topology", TopologyQuery, "Read available topology for the authorized service."),
}
MAX_RECORD_BYTES = 8_192
MAX_RECORD_PAYLOAD_BYTES = 24_576


class ToolRegistry:
    def __init__(
        self, context: RunContext, reader: SnapshotReader, *, ledger: EvidenceLedger | None = None,
        runbooks: RunbookSearch | None = None, ranked: bool = False, followup: bool = False,
        semantic_metrics: bool = False, trace_pairs_v2: bool = False,
        guide_catalog: GuideCatalog | None = None,
    ):
        self._context = context
        self._reader = reader
        self._ranked = ranked and reader.public_multimodal
        self._followup = self._ranked and followup
        self._semantic_metrics = semantic_metrics
        self._trace_pairs_v2 = trace_pairs_v2 and reader.public_multimodal
        self._definitions = TOOLS | (PUBLIC_TOOLS if getattr(reader, "public_multimodal", False) is True else {})
        self._ledger = ledger
        self._runbooks = runbooks
        self._guide_catalog = guide_catalog
        self._attempts = 0
        self._history: list[ToolAttempt] = []

    @property
    def attempts(self) -> int:
        return self._attempts

    @property
    def history(self) -> tuple[ToolAttempt, ...]:
        return tuple(self._history)

    def capability_entries(self, context: RunContext, reader) -> tuple:
        """Describe only modalities exposed by this trusted tool/reader pair."""
        from sre_agent.domain.investigation import Capability
        from sre_agent.domain.models import TimeWindow

        if context != self._context or reader is not self._reader:
            raise ValueError("capability catalog must use the runtime's trusted scope and reader")
        case = reader.cases.get(context.dataset_snapshot_id)
        if not isinstance(case, dict):
            return ()
        advertised = {item["function"]["name"] for item in self.schemas()}
        authorized = set(case.get("allowed_services", context.allowed_services)) & context.allowed_services
        window = TimeWindow.model_validate(case["window"])
        entries = []
        definitions = {name: (modality, schema) for name, (modality, schema, _)
                       in self._definitions.items()}
        definitions.update({
            "get_dependencies": ("dependencies", DependencyQuery),
            "inspect_trace_changes": ("trace_changes", DependencyQuery),
            "query_trace_pairs": ("trace_pairs", TracePairQuery),
            "rank_metrics": ("ranked_metrics", MetricsQuery),
            "inspect_metric_changes": ("metric_changes", MetricsQuery),
            "read_evidence": ("evidence", EvidenceQuery),
            "search_runbooks": ("runbooks", RunbookQuery),
            "load_investigation_guide": ("guides", GuideLoadQuery),
        })
        for tool_name, (modality, schema) in definitions.items():
            source_modality = ("traces" if modality in {"dependencies", "trace_changes", "trace_pairs"}
                               else "metrics" if modality in {"ranked_metrics", "metric_changes"}
                               else modality)
            if (tool_name not in advertised or not authorized or
                    (source_modality not in {"evidence", "runbooks", "guides"} and
                     case.get("modalities", {}).get(source_modality) != "available")):
                continue
            entries.append(Capability(name=modality, tool_name=tool_name,
                tool_version=f"{reader.source}:tool-schema-v1", data_source=reader.source,
                fields=tuple(schema.model_fields), entities=tuple(sorted(authorized)),
                windows=(window,), limitations=("source_sampled",)
                if modality in case.get("truncated_modalities", ()) else ()))
        return tuple(entries)

    def schemas(self) -> list[dict]:
        case = getattr(self._reader, 'cases', {}).get(self._context.dataset_snapshot_id)
        modalities = (case.get('modalities') if isinstance(case, dict)
                      and getattr(self._reader, 'public_multimodal', False) is True else None)
        def available(modality):
            return modalities is None or modalities.get(modality) == 'available'
        definitions = [(name, schema, description) for name, (modality, schema, description)
                       in self._definitions.items() if available(modality)]
        if self._followup and available('traces'):
            definitions.append(("get_dependencies", DependencyQuery,
                                "Find observed downstream services using linked spans in the authorized window."))
        if self._semantic_metrics and self._followup and available('traces'):
            definitions.append(("inspect_trace_changes", DependencyQuery,
                                "Read linked baseline and incident caller/callee spans, including errors and durations."))
        if self._trace_pairs_v2 and available('traces'):
            definitions.append(("query_trace_pairs", TracePairQuery,
                "Read linked caller and callee spans for one authorized direction and operation. "
                "Use phase=both for a four-role normal/incident group; partial groups are marked "
                "truncated with an exact phase or operation continuation in error. "
                "The window must stay inside the authorized request window."))
        if self._ledger is not None:
            definitions.append(("read_evidence", EvidenceQuery, "Re-read evidence from this investigation."))
        if self._runbooks is not None:
            definitions.append(("search_runbooks", RunbookQuery, "Read advisory Runbook knowledge, not incident evidence."))
        if self._guide_catalog is not None:
            definitions.append(("load_investigation_guide", GuideLoadQuery,
                "Load a pinned reviewed investigation guide as advisory data."))
        return [
            {"type": "function", "function": {
                "name": name, "description": description, "parameters": schema.model_json_schema(),
            }}
            for name, schema, description in definitions
        ]

    def dispatch(self, name: str, arguments: object) -> ToolResult:
        if self._attempts >= self._context.budget.tool_attempts:
            return self._rejected(name, "tool attempt budget exhausted")
        self._attempts += 1
        started = monotonic()
        result = self._execute(name, arguments, started)
        if (self._ledger is not None and not result.evidence_ids and result.query_window is not None
                and result.status in {ToolStatus.EMPTY, ToolStatus.UNAVAILABLE, ToolStatus.TIMEOUT, ToolStatus.ERROR}
                and name != "read_evidence"):
            self._ledger.record_query(self._context, result, tool_name=name,
                query_arguments=arguments if isinstance(arguments, dict) else {},
                duration_seconds=monotonic() - started)
        self._history.append(ToolAttempt(name, result.status, result.error))
        return result

    def _execute(self, name: str, arguments: object, started: float) -> ToolResult:
        if name == "query_trace_pairs" and self._trace_pairs_v2:
            try:
                query = TracePairQuery.model_validate(arguments)
            except ValidationError:
                return self._rejected(name, "invalid tool arguments")
            if query.caller not in self._context.allowed_services or query.callee not in self._context.allowed_services:
                return self._rejected(name, "propagation endpoint outside authorized scope")
            if (query.window_start < self._context.request.window_start
                    or query.window_end > self._context.request.window_end):
                return self._rejected(name, "window outside authorized scope")
            result = inspect_trace_changes(self._reader, self._context, query.caller,
                callee=query.callee, operation=query.operation, phase=query.phase,
                scope=query.window(), strict_pairs=True)
            if self._ledger is not None and result.records:
                return result.model_copy(update={"evidence_ids": self._ledger.add_result(
                    self._context, result, tool_name=name, query_arguments=query.model_dump(mode="json"),
                    duration_seconds=monotonic() - started)})
            return result
        if name == "inspect_trace_changes" and self._semantic_metrics and self._followup:
            try:
                query = DependencyQuery.model_validate(arguments)
            except ValidationError:
                return self._rejected(name, "invalid tool arguments")
            if query.service not in self._context.allowed_services:
                return self._rejected(name, "service outside authorized scope")
            result = inspect_trace_changes(self._reader, self._context, query.service)
            if self._ledger is not None and result.records:
                return result.model_copy(update={"evidence_ids": self._ledger.add_result(
                    self._context, result, tool_name=name, query_arguments=query.model_dump(mode="json"),
                    duration_seconds=monotonic() - started)})
            return result
        if name == "get_dependencies" and self._followup:
            if (not isinstance(arguments, dict) or set(arguments) != {"service"}
                    or not isinstance(arguments["service"], str)
                    or arguments["service"] not in self._context.allowed_services):
                return self._rejected(name, "invalid or unauthorized service")
            result = get_dependencies(self._reader, self._context, arguments["service"])
            if self._ledger is not None and result.records:
                return result.model_copy(update={"evidence_ids": self._ledger.add_result(
                    self._context, result, tool_name=name, query_arguments=arguments,
                    duration_seconds=monotonic() - started)})
            return result
        if (name == "rank_metrics" and self._ranked) or (name == "inspect_metric_changes" and self._followup):
            service = None
            if name == "inspect_metric_changes":
                if not isinstance(arguments, dict) or set(arguments) != {"service"}:
                    return self._rejected(name, "expected one service")
                service = arguments["service"]
                if not isinstance(service, str) or service not in self._context.allowed_services:
                    return self._rejected(name, "service outside authorized scope")
            elif arguments != {}:
                return self._rejected(name, "rank_metrics uses the authorized run scope")
            result = rank_metrics(self._reader, self._context, service_filter=service, semantics=self._semantic_metrics)
            if self._ledger is not None and result.records:
                ids = self._ledger.add_result(self._context, result, tool_name=name,
                    query_arguments=arguments, duration_seconds=monotonic() - started)
                return result.model_copy(update={"evidence_ids": ids})
            return result
        if name == "search_runbooks" and self._runbooks is not None:
            try:
                query = RunbookQuery.model_validate(arguments)
            except ValidationError:
                return self._rejected(name, "invalid tool arguments")
            if query.service not in self._context.allowed_services:
                return self._rejected(name, "service outside authorized scope")
            return self._runbooks.search(self._context, query.model_copy(update={"version": "unknown"}))
        if name == "read_evidence" and self._ledger is not None:
            try:
                reference = EvidenceQuery.model_validate(arguments)
            except ValidationError:
                return self._rejected(name, "invalid tool arguments")
            return read_evidence(self._ledger, self._context, reference)
        if name == "load_investigation_guide" and self._guide_catalog is not None:
            try:
                query = GuideLoadQuery.model_validate(arguments)
            except ValidationError:
                return self._rejected(name, "invalid tool arguments")
            from sre_agent.domain.investigation import CapabilityCatalog
            capabilities = CapabilityCatalog.from_runtime(self._context, self, self._reader)
            if query.guide_id not in {guide.guide_id for guide in self._guide_catalog.match(
                    self._context, capabilities)}:
                return self._rejected(name, "guide not applicable to authorized capabilities")
            return load_investigation_guide(self._guide_catalog, query)
        definition = self._definitions.get(name)
        if definition is None:
            return self._rejected(name, "unknown tool")
        modality, schema, _ = definition
        try:
            query = schema.model_validate(arguments)
        except ValidationError:
            return self._rejected(name, "invalid tool arguments")
        reason = rejection_reason(self._context, query)
        if reason is not None:
            return self._rejected(name, reason)
        filters = query.model_dump(exclude={"service", "window_start", "window_end"}, exclude_none=True)
        result = self._reader.read(self._context, modality, query.service, query.window(), match=filters)
        result = limit_records(result, min(self._context.budget.tool_record_limit, 20))
        if self._ledger is None or result.status != ToolStatus.OK or not result.records:
            return result
        evidence_ids = self._ledger.add_result(self._context, result, tool_name=name,
            query_arguments=query.model_dump(mode="json"), duration_seconds=monotonic() - started)
        if not evidence_ids:
            return self._rejected(name, "tool result outside authorized evidence scope")
        return result.model_copy(update={"evidence_ids": evidence_ids})

    @staticmethod
    def _rejected(name: str, reason: str) -> ToolResult:
        return ToolResult(status=ToolStatus.REJECTED, source=name or "registry", error=reason)


def limit_records(result: ToolResult, limit: int) -> ToolResult:
    kept = []
    used = 0
    for record in result.records:
        if len(kept) >= limit:
            break
        size = len(record.model_dump_json().encode("utf-8")) + 1
        if size <= MAX_RECORD_BYTES and used + size <= MAX_RECORD_PAYLOAD_BYTES:
            kept.append(record)
            used += size
    if len(kept) == len(result.records):
        return result
    return result.model_copy(update={"records": tuple(kept), "truncated": True})
