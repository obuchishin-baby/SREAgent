from sre_agent.domain.models import SourceRecord, Text
from sre_agent.tools.policy import SnapshotQuery


class TraceQuery(SnapshotQuery):
    trace_id: Text | None = None
    span_id: Text | None = None


def redact_parent(record: SourceRecord, allowed_services: frozenset[str]) -> SourceRecord:
    peer = record.content.get("parent_service")
    if not isinstance(peer, str) or peer in allowed_services:
        return record
    content = {key: value for key, value in record.content.items()
               if key not in {"parent_service", "parent_span_id"}}
    return record.model_copy(update={"content": content | {"parent_redacted": True}})
