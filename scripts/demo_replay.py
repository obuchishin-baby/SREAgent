import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def capture(get, run_id):
    path = f"/investigations/{quote(run_id, safe='')}"
    status = get(path)
    if status["status"] not in {"completed", "failed"}:
        raise ValueError("investigation must finish before capturing a replay")
    events = []
    cursor = 0
    while cursor is not None:
        page = get(f"{path}/trace?after={cursor}&limit=50")
        events.extend(page["events"])
        following = page["next_cursor"]
        if following is not None and following <= cursor:
            raise ValueError("event cursor did not advance")
        cursor = following
    evidence = get(f"{path}/evidence")["evidence"]
    payloads = [item.get("event", item) for item in events]
    return {
        "run_id": run_id, "status": status["status"],
        "report_sha256": digest(status.get("report")), "events_sha256": digest(events),
        "evidence_sha256": digest(evidence), "events": len(events), "evidence_records": len(evidence),
        "tool_attempts": sum(event.get("kind") == "check" for event in payloads),
        "model_attempts": sum(event.get("kind") == "model_attempt" for event in payloads),
    }


def compare(before, after):
    if before != after:
        raise ValueError("persisted report, evidence, events, or attempt counts changed")
    return True


def main():
    parser = argparse.ArgumentParser(description="Capture or verify the persisted replay of a finished investigation.")
    parser.add_argument("run_id")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--verify", action="store_true")
    options = parser.parse_args()

    def get(path):
        with urlopen(options.base_url.rstrip("/") + path, timeout=10) as response:
            return json.load(response)

    state = capture(get, options.run_id)
    if options.verify:
        compare(json.loads(options.baseline.read_text(encoding="utf-8")), state)
    else:
        options.baseline.parent.mkdir(parents=True, exist_ok=True)
        options.baseline.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(state, indent=2))


if __name__ == "__main__":
    main()
