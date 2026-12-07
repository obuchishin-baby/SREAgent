from importlib.util import find_spec

from sre_agent.domain.models import RunStatus


def test_worker_can_be_run_with_one_claim():
    assert find_spec("sre_agent.worker") is not None, "worker entrypoint is missing"
    from sre_agent.worker import process_next

    class Store:
        def __init__(self):
            self.final = None

        def expire(self):
            return 0

        def claim(self, lease_seconds=240):
            return {"run_id": "run-1", "execution_id": "owner", "request": {}, "config": {}}

        def finish(self, run_id, execution_id, **values):
            self.final = run_id, execution_id, values
            return True

    store = Store()

    def crash(store, row):
        raise RuntimeError("private traceback")

    assert process_next(store, execute=crash)
    run_id, execution_id, values = store.final
    assert (run_id, execution_id) == ("run-1", "owner")
    assert values["status"] == RunStatus.FAILED
    assert values["stop_reason"] == "worker_error"
    assert "private traceback" not in str(values)
