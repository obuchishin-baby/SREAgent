from psycopg import Error

from sre_agent.tools.runbooks import RunbookSearch

from .bm25 import rank


RRF_K = 60
RANK_LIMIT = 20


class HybridRunbookSearch(RunbookSearch):
    def __init__(self, root, index, **options):
        super().__init__(root, **options)
        self._index = index

    def _rank(self, chunks, query, pin, deadline, check_deadline):
        keyword = rank(chunks, query.query, check_deadline)
        if not chunks:
            return [], {"mode": "hybrid", "vector_status": "ok"}
        usage = {"embedding_calls": 1, "embedding_cost_usd": 0}
        try:
            vectors = self._index.search(pin, chunks, query.query, deadline=deadline)
        except (OSError, Error, ValueError) as error:
            status = "timeout" if isinstance(error, TimeoutError) or getattr(error, "sqlstate", None) == "57014" else "error"
            return keyword, usage | {"mode": "keyword_fallback", "vector_status": status}
        scores = {}
        candidates = {chunk.ref.knowledge_ref: chunk for chunk in chunks}
        for items in ([chunk for chunk, _ in keyword[:RANK_LIMIT]], vectors[:RANK_LIMIT]):
            for position, chunk in enumerate(items, start=1):
                ref = chunk.ref.knowledge_ref
                if ref in candidates:
                    scores[ref] = scores.get(ref, 0.) + 1 / (RRF_K + position)
        order = sorted(scores, key=lambda ref: (-scores[ref], ref))
        return [(candidates[ref], scores[ref]) for ref in order], usage | {"mode": "hybrid", "vector_status": "ok"}
