from collections.abc import Iterable, Mapping
from hashlib import sha256
import json
from uuid import uuid4

from sre_agent.domain.models import Evidence, QueryReceipt, RunContext, SourceRecord, TimeWindow, ToolResult, ToolStatus


class EvidenceLedger:
    def __init__(self):
        self._records: dict[tuple[str, str], Evidence] = {}
        self._source_ids: dict[tuple[str, str, str, str], list[str]] = {}
        self._source_key_by_ref: dict[tuple[str, str], tuple[str, str, str, str]] = {}
        self._receipts: dict[tuple[str, str], list[QueryReceipt]] = {}
        self._receipt_index: dict[str, QueryReceipt] = {}
        self._receipt_run: dict[str, str] = {}

    def add_result(self, context: RunContext, result: ToolResult, *, tool_name: str | None = None,
                   query_arguments: dict | None = None, duration_seconds: float | None = None) -> tuple[str, ...]:
        window = result.query_window
        if result.status != ToolStatus.OK or window is None:
            return ()
        if window.start < context.request.window_start or window.end > context.request.window_end:
            return ()
        if any(
            record.entity not in context.allowed_services or not record.applies_to(window)
            for record in result.records
        ):
            return ()

        identifiers = []
        for record in result.records:
            key = context.run_id, result.source, record.entity, record.source_record_id
            variants = self._source_ids.get(key, [])
            evidence_id = next((ref for ref in variants
                if self._records[(context.run_id, ref)].model_dump(include=set(SourceRecord.model_fields))
                == record.model_dump()), None)
            if evidence_id is None:
                evidence_id = f"ev-{uuid4().hex}"
                canonical = json.dumps(record.model_dump(mode="json"), ensure_ascii=False,
                                       sort_keys=True, separators=(",", ":"))
                evidence = Evidence(
                    **record.model_dump(), evidence_id=evidence_id, run_id=context.run_id,
                    source=result.source, content_digest=sha256(canonical.encode()).hexdigest(),
                    query_window=window, coverage=result.coverage,
                    truncated=result.truncated, source_sampled=result.source_sampled,
                )
                self._records[(context.run_id, evidence_id)] = evidence
                self._source_ids.setdefault(key, []).append(evidence_id)
                self._source_key_by_ref[(context.run_id, evidence_id)] = key
            identifiers.append(evidence_id)
        self._record_receipt(context, result, tuple(identifiers), tool_name, query_arguments, duration_seconds)
        return tuple(identifiers)

    def record_query(self, context: RunContext, result: ToolResult, *, tool_name: str,
                     query_arguments: dict, duration_seconds: float) -> None:
        window = result.query_window
        if (window is None or window.start < context.request.window_start
                or window.end > context.request.window_end):
            return
        self._record_receipt(context, result, (), tool_name, query_arguments, duration_seconds)

    def _record_receipt(self, context, result, identifiers, tool_name, query_arguments, duration_seconds):
        receipt = QueryReceipt(
            receipt_id=f"qr-{uuid4().hex}", tool_name=tool_name,
            query_arguments=query_arguments or {}, status=result.status,
            duration_seconds=duration_seconds, source=result.source, query_window=result.query_window,
            evidence_ids=tuple(identifiers), coverage=result.coverage, truncated=result.truncated,
            source_sampled=result.source_sampled,
        )
        self._receipt_index[receipt.receipt_id] = receipt
        self._receipt_run[receipt.receipt_id] = context.run_id
        for evidence_id in identifiers:
            self._receipts.setdefault((context.run_id, evidence_id), []).append(receipt)

    def receipts_for(self, context: RunContext, evidence_id: str) -> tuple[QueryReceipt, ...]:
        if self.read(context, evidence_id) is None:
            return ()
        return tuple(self._receipts.get((context.run_id, evidence_id), ()))

    def all_receipts(self, context: RunContext) -> tuple[QueryReceipt, ...]:
        return tuple(receipt for receipt in self._receipt_index.values()
                     if self._receipt_run[receipt.receipt_id] == context.run_id
                     and (not receipt.evidence_ids or all(self.read(context, ref) is not None
                                                          for ref in receipt.evidence_ids)))

    def all_evidence(self, context: RunContext) -> tuple[Evidence, ...]:
        return tuple(record for (run_id, _), record in self._records.items()
                     if run_id == context.run_id and self.read(context, record.evidence_id) is not None)

    @classmethod
    def restore(cls, context: RunContext, records: Iterable[Mapping], events: Iterable[Mapping]):
        ledger = cls()
        for row in records:
            evidence = Evidence.model_validate({key: value for key, value in row.items()
                                                if key in Evidence.model_fields})
            if evidence.run_id != context.run_id or evidence.entity not in context.allowed_services:
                continue
            if (evidence.query_window.start < context.request.window_start
                    or evidence.query_window.end > context.request.window_end):
                continue
            key = context.run_id, evidence.source, evidence.entity, evidence.source_record_id
            ledger._records[(context.run_id, evidence.evidence_id)] = evidence
            ledger._source_ids.setdefault(key, []).append(evidence.evidence_id)
            ledger._source_key_by_ref[(context.run_id, evidence.evidence_id)] = key
        for event in events:
            for payload in event.get("query_receipts", ()):
                receipt = QueryReceipt.model_validate({key: value for key, value in payload.items()
                                                       if key in QueryReceipt.model_fields})
                if receipt.receipt_id in ledger._receipt_index:
                    continue
                refs = tuple(ref for ref in receipt.evidence_ids
                             if (record := ledger.read(context, ref)) is not None
                             and record.source == receipt.source)
                if refs != receipt.evidence_ids:
                    continue
                if (receipt.query_window.start < context.request.window_start
                        or receipt.query_window.end > context.request.window_end):
                    continue
                ledger._receipt_index[receipt.receipt_id] = receipt
                ledger._receipt_run[receipt.receipt_id] = context.run_id
                for ref in refs:
                    ledger._receipts.setdefault((context.run_id, ref), []).append(receipt)
        for (_, ref), record in ledger._records.items():
            if ledger._receipts.get((context.run_id, ref)):
                continue
            receipt = QueryReceipt(schema_version=1, receipt_id=f"legacy-{ref}",
                                   source=record.source, query_window=record.query_window,
                                   evidence_ids=(ref,), coverage=record.coverage,
                                   truncated=record.truncated, source_sampled=record.source_sampled)
            ledger._receipt_index[receipt.receipt_id] = receipt
            ledger._receipt_run[receipt.receipt_id] = context.run_id
            ledger._receipts[(context.run_id, ref)] = [receipt]
        return ledger

    def conflicting_refs(self, context: RunContext, evidence_id: str) -> tuple[str, ...]:
        if self.read(context, evidence_id) is None:
            return ()
        key = self._source_key_by_ref[(context.run_id, evidence_id)]
        return tuple(ref for ref in self._source_ids[key] if self.read(context, ref) is not None)

    def has_complete_query(self, context: RunContext, evidence_id: str, scope: TimeWindow,
                           *, required_arguments: Mapping | None = None) -> bool:
        if scope.start < context.request.window_start or scope.end > context.request.window_end:
            return False
        if len(self.conflicting_refs(context, evidence_id)) > 1:
            return False
        for receipt in self.receipts_for(context, evidence_id):
            if (receipt.status != ToolStatus.OK or receipt.coverage is None
                    or receipt.coverage.window is None):
                continue
            if required_arguments is not None:
                filters = {key: value for key, value in receipt.query_arguments.items()
                           if key not in {"window_start", "window_end"} and value is not None}
                if any(key not in required_arguments or (
                    not isinstance(value, dict) and value != required_arguments[key]) or (
                    isinstance(value, dict) and (not isinstance(required_arguments[key], dict)
                    or any(required_arguments[key].get(part) != expected
                           for part, expected in value.items())))
                       for key, value in filters.items()):
                    continue
            covered = receipt.coverage.window
            if (not receipt.truncated and not receipt.source_sampled
                    and receipt.query_window.start <= scope.start
                    and scope.end <= receipt.query_window.end and covered.start <= scope.start
                    and scope.end <= covered.end and (receipt.coverage.expected is None
                    or receipt.coverage.observed >= receipt.coverage.expected)):
                return True
        return False

    def read(self, context: RunContext, evidence_id: str) -> Evidence | None:
        evidence = self._records.get((context.run_id, evidence_id))
        if evidence is None or evidence.entity not in context.allowed_services:
            return None
        if (evidence.query_window.start < context.request.window_start
                or evidence.query_window.end > context.request.window_end):
            return None
        return evidence.model_copy(deep=True)
