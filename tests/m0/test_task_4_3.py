import asyncio
import json
import importlib.util

import pytest


BODY = {
    "alert_service": "checkout", "alert": "pool exhausted",
    "window_start": "2026-12-01T04:00:00Z", "window_end": "2026-12-01T04:10:00Z",
}


def test_api_package_is_discoverable():
    assert importlib.util.find_spec("sre_agent.api") is not None, "investigation API is missing"


def request(app, method, path, body=None, key=None, query=""):
    headers = [(b"content-type", b"application/json")]
    if key is not None:
        headers.append((b"idempotency-key", key.encode()))
    messages = []

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(app({
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1", "scheme": "http", "method": method,
        "path": path, "root_path": "", "headers": headers, "query_string": query.encode(),
        "server": ("localhost", 8000), "client": ("127.0.0.1", 4000),
    }, receive, send))
    return messages[0]["status"], json.loads(b"".join(
        message.get("body", b"") for message in messages[1:]
    ))


@pytest.fixture
def api():
    from sre_agent.api.app import create_app

    class Store:
        def __init__(self):
            self.rows = {}
            self.submissions = 0

        def submit(self, request, config, idempotency_key=None):
            from sre_agent.storage.runs import IdempotencyConflict

            self.submissions += 1
            existing = self.rows.get("run-1")
            data = request.model_dump(mode="json")
            if existing is not None:
                if existing["request"] != data:
                    raise IdempotencyConflict("key conflict")
                return existing
            self.rows["run-1"] = {"run_id": "run-1", "status": "queued", "request": data, "config": config}
            return self.rows["run-1"]

        def get(self, run_id):
            return self.rows.get(run_id)

        def events(self, run_id, after=0, limit=50):
            return [{"seq": seq, "event": {"kind": "phase"}} for seq in range(1, 4) if seq > after][:limit]

        def evidence(self, run_id):
            return [{"evidence_id": "ev-1"}]

    store = Store()
    config = lambda: {"allowed_services": ["checkout", "database"], "dataset_snapshot_id": "dev-001"}
    return create_app(store=store, config_provider=config), store


def test_submission_is_async_validates_scope_and_detects_conflict(api):
    app, store = api
    for invalid in (
        BODY | {"allowed_services": ["private"]},
        BODY | {"alert_service": "private"},
        BODY | {"window_start": "2026-12-01T04:00:00"},
    ):
        assert request(app, "POST", "/investigations", invalid)[0] == 422
    assert store.submissions == 0
    status, reply = request(app, "POST", "/investigations", BODY, key="once")
    assert status == 202 and reply["status"] == "queued"
    assert store.rows[reply["run_id"]]["config"]["dataset_snapshot_id"] == "dev-001"
    assert request(app, "POST", "/investigations", BODY | {"alert": "other"}, key="once")[0] == 409


def test_status_and_replay_are_read_only_with_stable_cursor(api):
    app, store = api
    assert request(app, "GET", "/investigations/missing")[0] == 404
    assert request(app, "GET", "/investigations/missing/trace")[0] == 404
    request(app, "POST", "/investigations", BODY)
    row = store.rows["run-1"]
    row.update(status="completed", report={"status": "insufficient_evidence"})
    assert request(app, "GET", "/investigations/run-1")[1]["report"]["status"] == "insufficient_evidence"
    row.update(status="failed", report=None)
    assert request(app, "GET", "/investigations/run-1")[1]["status"] == "failed"
    status, page = request(app, "GET", "/investigations/run-1/trace", query="after=1&limit=1")
    assert status == 200
    assert [item["seq"] for item in page["events"]] == [2]
    assert page["next_cursor"] == 2
    assert request(app, "GET", "/investigations/run-1/evidence")[1]["evidence"][0]["evidence_id"] == "ev-1"
    assert store.submissions == 1
