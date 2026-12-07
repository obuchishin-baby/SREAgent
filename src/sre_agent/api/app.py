from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from sre_agent.settings import database_url, trusted_settings

from .routes import investigation_routes


def create_app(*, store=None, config_provider=trusted_settings) -> FastAPI:
    active_store = store

    @asynccontextmanager
    async def lifespan(app):
        nonlocal active_store
        if active_store is None:
            from sre_agent.storage.runs import RunStore

            active_store = RunStore(database_url())
            active_store.migrate()
        yield

    def get_store():
        if active_store is None:
            raise HTTPException(503, "investigation storage unavailable")
        return active_store

    app = FastAPI(title="SRE On-Call Agent", version="0.1.0", lifespan=lifespan)
    app.include_router(investigation_routes(get_store, config_provider))
    return app


app = create_app()
