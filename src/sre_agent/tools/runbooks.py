from pathlib import Path
from time import monotonic
from typing import Annotated, Literal, Self

from pydantic import Field, NonNegativeInt, PositiveInt, StringConstraints, model_validator

from sre_agent.domain.models import Contract, KnowledgeRef, RunContext, Text, ToolResult, ToolStatus
from sre_agent.knowledge.bm25 import rank
from sre_agent.knowledge.chunks import Applicability, Chunk, ReleaseUnavailable, load_chunks


class RunbookQuery(Contract):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    service: Text
    version: Text | None = Field(default=None, description="Target service software version, if known.")


class RunbookHit(Contract):
    ref: KnowledgeRef
    title: Text
    text: str
    source: Text
    path: Text
    line: PositiveInt
    applicability: Applicability
    rank: PositiveInt
    score: float


class RunbookSearchResult(ToolResult):
    records: tuple[()] = ()
    evidence_ids: tuple[()] = ()
    source: Literal["search_runbooks"] = "search_runbooks"
    mode: Literal["keyword", "hybrid", "keyword_fallback"] = "keyword"
    vector_status: Literal["ok", "error", "timeout"] | None = None
    embedding_calls: NonNegativeInt = 0
    embedding_cost_usd: float | None = None
    query: RunbookQuery
    knowledge_version: Text | None
    hits: tuple[RunbookHit, ...] = ()
    returned_count: NonNegativeInt = 0

    @model_validator(mode="after")
    def validate_count(self) -> Self:
        if self.returned_count != len(self.hits):
            raise ValueError("returned_count must match hits")
        return self

    @property
    def knowledge_refs(self) -> tuple[KnowledgeRef, ...]:
        return tuple(hit.ref for hit in self.hits)


class RunbookSearch:
    def __init__(self, root: Path, *, max_hits: int = 5, max_text_bytes: int = 8192):
        if max_hits <= 0 or max_text_bytes < 4:
            raise ValueError("runbook retrieval requires a positive hit limit and at least four text bytes")
        self._root = root
        self._max_hits = max_hits
        self._max_text_bytes = max_text_bytes

    def search(self, context: RunContext, query: RunbookQuery) -> RunbookSearchResult:
        pin = context.knowledge_version
        if query.service not in context.allowed_services:
            return RunbookSearchResult(
                query=query, knowledge_version=pin, status=ToolStatus.REJECTED,
                error="service outside authorized scope",
            )
        if pin is None:
            return RunbookSearchResult(
                query=query, knowledge_version=pin, status=ToolStatus.UNAVAILABLE,
                error="no knowledge version pinned",
            )

        deadline = monotonic() + context.budget.tool_timeout_seconds

        def check_deadline() -> None:
            if monotonic() >= deadline:
                raise TimeoutError

        version = query.version
        if version is None and query.service == context.request.alert_service:
            version = context.software_version
        if version is not None and version.casefold() in {"unknown", "unspecified", "n/a"}:
            version = None
        metadata = {}
        try:
            chunks = tuple(load_chunks(self._root, pin, query.service, version, check_deadline))
            matches, metadata = self._rank(chunks, query, pin, deadline, check_deadline)
            hits, truncated = self._limit_hits(matches, context.budget.tool_record_limit)
            check_deadline()
        except ReleaseUnavailable:
            status, error = ToolStatus.UNAVAILABLE, "pinned knowledge release unavailable"
        except TimeoutError:
            status, error = ToolStatus.TIMEOUT, "runbook search timed out"
        except (OSError, RuntimeError, ValueError):
            status, error = ToolStatus.ERROR, "could not read or validate pinned knowledge release"
        else:
            return RunbookSearchResult(
                query=query, knowledge_version=pin, status=ToolStatus.OK if hits else ToolStatus.EMPTY,
                hits=hits, returned_count=len(hits), truncated=truncated, **metadata,
            )
        return RunbookSearchResult(query=query, knowledge_version=pin, status=status, error=error, **metadata)

    def _rank(self, chunks, query, pin, deadline, check_deadline):
        return rank(chunks, query.query, check_deadline), {}

    def _limit_hits(
        self, matches: list[tuple[Chunk, float]], record_limit: int,
    ) -> tuple[tuple[RunbookHit, ...], bool]:
        remaining = self._max_text_bytes
        limit = min(self._max_hits, record_limit)
        hits = []
        truncated = len(matches) > limit
        for position, (chunk, score) in enumerate(matches[:limit], start=1):
            encoded = chunk.text.encode("utf-8")
            text = encoded[:remaining].decode("utf-8", errors="ignore")
            if len(encoded) > remaining:
                truncated = True
            if not text:
                break
            hits.append(RunbookHit(
                ref=chunk.ref, title=chunk.title, text=text, source=chunk.source, path=chunk.path,
                line=chunk.line, applicability=chunk.applicability, rank=position, score=score,
            ))
            remaining -= len(text.encode("utf-8"))
        return tuple(hits), truncated
