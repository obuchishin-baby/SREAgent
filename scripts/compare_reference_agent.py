"""Single-case RCAEval reference-agent pilot on the frozen M2 blind observations."""

import argparse
import csv
import getpass
import hashlib
import http.client
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
REVISION = "3c3e25f3f50a511beb777117b63ead4acb8fdf5a"
CASE = "public-test-002"  # First case in the fixed M2 subset.
OUTPUT = ROOT / "artifacts/m2/reference-agent-pilot"


def select_observations():
    for bundle in ("public-test-desktop-1203", "public-test-v1"):
        observations = ROOT / "artifacts/m1" / bundle / "observations"
        try:
            with (observations / "manifest.json").open("rb"):
                return observations
        except (PermissionError, FileNotFoundError):
            continue
    raise SystemExit("Cannot read the observation manifest in either frozen public-test bundle.")


def records(observations, kind, case, start, end):
    with (observations / CASE / f"{kind}.jsonl").open(encoding="utf-8") as source:
        for line in source:
            row = json.loads(line)
            timestamp = datetime.fromisoformat(row["event_time"]).timestamp()
            if row["entity"] in case["allowed_services"] and start <= timestamp < end:
                yield timestamp, row["entity"], row["content"]


def prepare(directory, observations):
    frozen = json.loads((ROOT / "evaluation/public/ablation_manifest_v2.json").read_bytes())
    for name in ["manifest.json", *(f"{CASE}/{kind}.jsonl" for kind in ("metrics", "logs", "traces"))]:
        with (observations / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != frozen["observation_files"][name]:
                raise ValueError(f"Frozen observation digest mismatch: {name}")
    manifest = json.loads((observations / "manifest.json").read_bytes())
    case = next(row for row in manifest["cases"] if row["case_id"] == CASE)
    start, end = (int(datetime.fromisoformat(case["window"][side]).timestamp())
                  for side in ("start", "end"))
    assert end - start == 120
    metrics = {}
    names = set()
    for timestamp, service, content in records(observations, "metrics", case, start, end):
        name = service + "_" + content["signal"]
        metrics.setdefault(timestamp, {})[name] = content["value"]
        names.add(name)
    with (directory / "metrics.csv").open("w", newline="", encoding="utf-8") as target:
        writer = csv.DictWriter(target, fieldnames=["time", *sorted(names)])
        writer.writeheader()
        for timestamp, values in sorted(metrics.items()):
            writer.writerow({"time": int(timestamp), **values})
    with (directory / "logs.csv").open("w", newline="", encoding="utf-8") as target:
        writer = csv.writer(target)
        writer.writerow(["timestamp", "service", "message"])
        for timestamp, service, content in records(observations, "logs", case, start, end):
            writer.writerow([timestamp, service, content["message"]])
    with (directory / "traces.csv").open("w", newline="", encoding="utf-8") as target:
        writer = csv.writer(target)
        writer.writerow(["timestamp", "serviceName", "spanID", "parentSpanID", "duration", "statusCode"])
        for timestamp, service, content in records(observations, "traces", case, start, end):
            writer.writerow([timestamp, service, content["span_id"], content.get("parent_span_id"),
                             content.get("duration"), content.get("status_code")])
    task = {
        "case_id": CASE, "dataset": "re2-ob", "system": "Online Boutique",
        "inject_time": start + 60, "standard_window": {"start": start, "end": end},
        "files": {kind: f"{kind}.csv" for kind in ("metrics", "logs", "traces")},
        "candidate_services": case["allowed_services"],
        "candidate_indicators": sorted({n.replace("_latency-90", "_latency")
                                        for n in names if not n.endswith("_latency-50")}),
    }
    (directory / "task.json").write_text(json.dumps(task), encoding="utf-8")


def run(live):
    upstream = Path(os.environ["TEMP"]) / "sre-rcaeval-agent-3c3e25f"
    rev = (upstream / ".git/refs/heads/main").read_text().strip()
    if rev != REVISION:
        raise SystemExit("Reference-agent revision does not match the pilot.")
    sys.path[:0] = [str(upstream), str(ROOT / "artifacts/m1/baro-deps"),
                    str(ROOT / "artifacts/m2/reference-agent-deps")]
    from RCAEval.agent.react import run_case
    from RCAEval.agent.toolkit import CaseToolkit

    OUTPUT.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory() as temp:
        case_dir = Path(temp)
        observations = select_observations()
        prepare(case_dir, observations)
        if not live:
            kit = CaseToolkit(case_dir)
            checks = {"describe_case": {}, "rank_anomalies": {"modality": "metrics", "top_k": 3},
                      "search_logs": {"limit": 1}, "trace_summary": {"top_k": 1}}
            results = {name: kit.call(name, args) for name, args in checks.items()}
            if any("error" in result for result in results.values()):
                raise RuntimeError(results)
            if not (results["rank_anomalies"]["ranked"] and results["search_logs"]["matches"]
                    and results["trace_summary"]["rows"]):
                raise RuntimeError("Expected non-empty results from all three telemetry tools.")
            output = {"case_id": CASE, "revision": rev, "model_requests": 0, "tools": results}
            path = OUTPUT / "preflight.json"
        else:
            path = OUTPUT / "prediction.json"
            if path.exists():
                raise SystemExit(f"Existing prediction: {path}")
            key = getpass.getpass("DeepSeek API key (hidden): ").strip()
            if not key:
                raise SystemExit("No key entered.")

            def complete(**body):
                body.update(thinking={"type": "disabled"}, max_tokens=1000)
                connection = http.client.HTTPSConnection("api.deepseek.com", timeout=60)
                try:
                    connection.request("POST", "/chat/completions", json.dumps(body),
                                       {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
                    response = connection.getresponse()
                    if response.status != 200:
                        raise RuntimeError(f"DeepSeek returned HTTP {response.status}")
                    return json.loads(response.read(), object_hook=lambda obj: SimpleNamespace(**obj))
                finally:
                    connection.close()

            prediction, trajectory = run_case(case_dir, "deepseek-flash", max_steps=7,
                                               completion=complete, cost=lambda response: None)
            output = {"revision": rev, "prediction": prediction, "trajectory": trajectory}
        path.write_text(json.dumps(output, indent=2), encoding="utf-8")
        print(path)
        if live:
            print(json.dumps(prediction, indent=2))
            # Score only after saving the prediction. Labels never enter the tool directory.
            labels = json.loads((observations.parent / "answers/labels.json").read_bytes())["labels"]
            label = next(item for item in labels if item["case_id"] == CASE)
            ranks = prediction["ranks"]
            services = list(dict.fromkeys(name.partition("_")[0] for name in ranks))
            indicators = list(dict.fromkeys(name for name in ranks if "_" in name))
            for field, ordered in [("service", services), ("indicator", indicators)]:
                expected = label[field]
                rank = ordered.index(expected) + 1 if expected in ordered else None
                print(f"{field}: {expected}, rank: {rank}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Prompt for a key and run one case, at most 8 requests.")
    run(parser.parse_args().live)
