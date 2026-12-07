import argparse
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from sre_agent.domain.models import TimeWindow
from sre_agent.evaluation.blind import audit_knowledge, audit_observations
from sre_agent.evaluation.labels import PROTOCOL, CaseLabel, label_case
from sre_agent.tools.public_data import SOURCES, export_case, stamp

from download_public import ROOT, download_file, validate_catalog
from split_cases import freeze_split


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def export_bundle(raw, output, split_path, *, report=print):
    if output.exists():
        raise ValueError("blind bundle destination already exists")
    source = json.loads((ROOT / "data/public/manifest.json").read_text(encoding="utf-8"))
    development = json.loads((ROOT / "data/public/development.json").read_text(encoding="utf-8"))
    split_bytes = split_path.read_bytes()
    split = json.loads(split_bytes)
    catalog = validate_catalog((raw / "catalog.json").read_bytes(), source["catalog_sha256"])
    if split != freeze_split(catalog, source, development):
        raise ValueError("split differs from the reproducible frozen selection")
    selected = {case["upstream_case"] for case in split["test"]}
    for entry in catalog:
        if entry["path"].split("/")[0] in selected:
            download_file(raw, "", entry, verify_only=True)

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".blind-", dir=output.parent) as workspace:
        bundle = Path(workspace) / "bundle"
        observations, answers = bundle / "observations", bundle / "answers"
        answers.mkdir(parents=True)
        labels, provenance = [], {}
        for case in split["test"]:
            anonymous = case["case_id"]
            folder = raw / case["upstream_case"]
            center = stamp(int((folder / "inject_time.txt").read_text(encoding="utf-8").strip()))
            margin = timedelta(seconds=60)
            window = TimeWindow(start=center - margin, end=center + margin)
            counts = export_case(folder, observations, anonymous, window, development["allowed_services"])
            with (observations / anonymous / "metrics.jsonl").open(encoding="utf-8") as stream:
                columns = {json.loads(line)["original_location"].split("&column=")[1] for line in stream}
            labels.append(label_case(case, columns))
            provenance[anonymous] = {"upstream_case": case["upstream_case"],
                                     "upstream_fault": case["fault"], "files": SOURCES}
            report(f"{anonymous}: {counts}")

        hashes = audit_observations(observations, [label.case_id for label in labels])
        knowledge = audit_knowledge(ROOT / "knowledge", release="m0-v1")
        write_json(answers / "labels.json", {"protocol": PROTOCOL, "labels": [
            label.model_dump(mode="json") for label in labels
        ]})
        write_json(answers / "provenance.json", {"source_revision": source["revision"], "cases": provenance})
        write_json(bundle / "audit.json", {
            "source_revision": source["revision"], "split_sha256": hashlib.sha256(split_bytes).hexdigest(),
            "case_count": len(labels), "observation_files": hashes, "reviewed_knowledge_files": knowledge,
            "indicator_scored_cases": sum(label.indicator is not None for label in labels),
            "window": "120 seconds centered on the upstream detection time; publicly visible bounds only",
        })
        bundle.rename(output)


def main():
    parser = argparse.ArgumentParser(description="Export the frozen RE2-OB test bundle without model calls.")
    parser.add_argument("--raw", type=Path, default=ROOT / "artifacts/m1/rcaeval-raw")
    parser.add_argument("--split", type=Path, default=ROOT / "evaluation/public/split.json")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts/m1/public-test-v1")
    args = parser.parse_args()
    export_bundle(args.raw, args.output, args.split)


if __name__ == "__main__":
    main()
