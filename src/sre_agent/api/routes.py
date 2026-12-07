from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Query

from sre_agent.domain.models import RunInput


def investigation_routes(get_store: Callable, config_provider: Callable) -> APIRouter:
    router = APIRouter(prefix="/investigations", tags=["investigations"])

    def run_or_404(store, run_id):
        row = store.get(run_id)
        if row is None:
            raise HTTPException(404, "investigation not found")
        return row

    @router.post("", status_code=202)
    def submit(
        request: RunInput,
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=200)] = None,
    ):
        from sre_agent.storage.runs import IdempotencyConflict

        store = get_store()
        try:
            config = config_provider()
        except (OSError, ValueError, KeyError):
            raise HTTPException(503, "investigation configuration unavailable") from None
        if request.alert_service not in config["allowed_services"]:
            raise HTTPException(422, "alert service is not authorized")
        try:
            row = store.submit(request, config, idempotency_key)
        except IdempotencyConflict:
            raise HTTPException(409, "idempotency key conflicts with an existing request") from None
        return {"run_id": row["run_id"], "status": row["status"]}

    @router.get("/{run_id}")
    def status(run_id: str):
        return run_or_404(get_store(), run_id)

    @router.get("/{run_id}/trace")
    def trace(run_id: str, after: Annotated[int, Query(ge=0)] = 0,
              limit: Annotated[int, Query(ge=1, le=100)] = 50):
        store = get_store()
        run_or_404(store, run_id)
        items = store.events(run_id, after=after, limit=limit)
        return {"events": items, "next_cursor": items[-1]["seq"] if len(items) == limit else None}

    @router.get("/{run_id}/evidence")
    def evidence(run_id: str):
        store = get_store()
        run_or_404(store, run_id)
        return {"evidence": store.evidence(run_id)}

    return router
