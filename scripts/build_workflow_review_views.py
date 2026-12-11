"""Build frozen capability-removal views for independent review, never run a model."""

import argparse
from copy import deepcopy
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import shutil


MODALITIES = {"metrics", "logs", "traces"}
CASE_ID = re.compile(r"external-[0-9]+")


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def build_views(source_root, destination, plan):
    source_root, destination = Path(source_root).resolve(), Path(destination).resolve()
    if destination.exists():
        raise FileExistsError("view output already exists")
    if destination.is_relative_to(source_root) or source_root.is_relative_to(destination):
        raise ValueError("source and output roots must be separate")
    views = plan["views"]
    if not views or len({v["group_id"] for v in views}) != len(views):
        raise ValueError("require one view per incident")
    if len({v["case_id"] for v in views}) != len(views):
        raise ValueError("duplicate anonymous case ID")
    paths = {"manifest.json"}
    for view in views:
        if (not CASE_ID.fullmatch(view["case_id"]) or not CASE_ID.fullmatch(view["source_case_id"])
                or not set(view["remove_modalities"]) <= MODALITIES):
            raise ValueError("invalid case ID or capability plan")
        paths.update(f"{view['source_case_id']}/{m}.jsonl" for m in MODALITIES)
    for name in sorted(paths):
        path = source_root / name
        if not path.resolve().is_relative_to(source_root) or path.is_symlink():
            raise ValueError("source path escapes bundle")
        if name not in plan["source_files"] or digest(path) != plan["source_files"][name]:
            raise ValueError(f"source hash mismatch: {name}")
    source_manifest = json.loads((source_root / "manifest.json").read_bytes())
    cases = {case["case_id"]: case for case in source_manifest["cases"]}
    if any(view["source_case_id"] not in cases for view in views):
        raise ValueError("source case missing from manifest")
    destination.mkdir(parents=True, exist_ok=False)
    observations = destination / "observations"
    observations.mkdir()
    manifest = {"source": source_manifest["source"], "cases": []}
    audit = {"version": "workflow-review-views-v1", "ready_for_evaluation": False,
             "status": "prepared_for_independent_review", "groups": len(views),
             "model_requests": 0, "views": [], "files": {},
             "plan_sha256": sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()}
    for view in views:
        folder = observations / view["case_id"]
        folder.mkdir()
        case = deepcopy(cases[view["source_case_id"]])
        case["case_id"] = view["case_id"]
        removed = {}
        for modality in sorted(MODALITIES):
            name = f"{modality}.jsonl"
            source = source_root / view["source_case_id"] / name
            target = folder / name
            if modality in view["remove_modalities"]:
                with source.open("rb") as stream:
                    removed[modality] = sum(1 for _ in stream)
                target.write_bytes(b"")
                case["modalities"][modality] = "unavailable"
            else:
                shutil.copyfile(source, target)
                if digest(target) != plan["source_files"][f"{view['source_case_id']}/{name}"]:
                    raise ValueError("copied observation hash mismatch")
            audit["files"][target.relative_to(observations).as_posix()] = digest(target)
        audit["views"].append(view | {"removed_records": removed})
        manifest["cases"].append(case)
    manifest_path = observations / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    audit["files"]["manifest.json"] = digest(manifest_path)
    answers = destination / "answers"
    answers.mkdir()
    (answers / "view-audit.json").write_text(json.dumps(audit, indent=2) + "\n",
                                             encoding="utf-8", newline="\n")
    return audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    audit = build_views(args.source, args.output, json.loads(args.plan.read_bytes()))
    print(json.dumps({key: audit[key] for key in ("version", "status", "groups", "model_requests")}))


if __name__ == "__main__":
    main()
