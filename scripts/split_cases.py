import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from download_public import ROOT, validate_catalog


FILES = {"metrics.parquet", "logs.parquet", "traces.parquet", "inject_time.txt"}


def order(value):
    return hashlib.sha256(f"re2-ob-m1-v1:{value}".encode()).hexdigest()


def freeze_split(catalog, source, development):
    files = defaultdict(set)
    for entry in catalog:
        name, filename = entry["path"].split("/")
        files[name].add(filename)
    if len(files) != source["cases"] or len(catalog) != source["files"]:
        raise ValueError("catalog counts do not match the pinned manifest")
    if any(names != FILES for names in files.values()):
        raise ValueError("each case must contain all four catalog entries")
    reserved = {upstream: case_id for case_id, upstream in development["cases"].items()}
    if len(reserved) != len(development["cases"]) or not reserved.keys() <= files.keys():
        raise ValueError("invalid development reservation")
    groups = defaultdict(list)
    for name in sorted(files):
        groups[name.rsplit("_", 1)[0]].append(name)
    dev_groups = {name.rsplit("_", 1)[0] for name in reserved}
    if source["reserved_development_group"] not in dev_groups:
        raise ValueError("G0 reserved group is absent from development")
    eligible = sorted(groups.keys() - dev_groups)
    services = sorted({group.split("_")[1] for group in eligible})
    faults = sorted({group.split("_")[2] for group in eligible})
    if len(eligible) != 25 or len(services) != 5 or len(faults) != 5:
        raise ValueError("unexpected RE2-OB test strata")
    extras = {f"re2ob_{service}_{fault}" for service, fault in zip(services, faults, strict=True)}
    selected = sorted(
        (name for group in eligible for name in sorted(groups[group], key=order)[:1 + int(group in extras)]),
        key=order,
    )

    def describe(name):
        group, _ = name.rsplit("_", 1)
        _, service, fault = group.split("_")
        return {"upstream_case": name, "group": group, "service": service, "fault": fault}

    test = [describe(name) | {"case_id": f"public-test-{index:03}"} for index, name in enumerate(selected, 1)]
    excluded = [
        describe(name) | {"reason": "reserved_development_group" if name.rsplit("_", 1)[0] in dev_groups
                          else "additional_repeat_outside_fixed_sample"}
        for name in sorted(files.keys() - reserved.keys() - set(selected))
    ]
    return {
        "dataset": source["dataset"], "source_revision": source["revision"],
        "catalog_sha256": source["catalog_sha256"], "split_version": "re2-ob-m1-v1",
        "sampling": {
            "group": "service and injected fault configuration; repeat suffix stays in the same group",
            "inclusion": "one case per eligible group plus one extra per diagonal service/fault stratum",
            "order": "SHA-256 of re2-ob-m1-v1:<upstream_case>; ascending for replicate selection and anonymous IDs",
            "after_freeze": "retain failures in the denominator; any data exclusions require a new version",
        },
        "counts": {"catalog_cases": len(files), "development_cases": len(reserved), "test_cases": len(test),
                   "test_groups": len(eligible), "excluded_cases": len(excluded)},
        "test_by_service": dict(sorted(Counter(item["service"] for item in test).items())),
        "test_by_fault": dict(sorted(Counter(item["fault"] for item in test).items())),
        "development": [describe(name) | {"case_id": case_id} for name, case_id in sorted(reserved.items())],
        "test": test, "excluded": excluded,
    }


def main():
    parser = argparse.ArgumentParser(description="Freeze the offline RE2-OB test split from the pinned catalog.")
    parser.add_argument("--catalog", type=Path, default=ROOT / "artifacts/m1/rcaeval-raw/catalog.json")
    parser.add_argument("--output", type=Path, default=ROOT / "evaluation/public/split.json")
    args = parser.parse_args()
    source = json.loads((ROOT / "data/public/manifest.json").read_text(encoding="utf-8"))
    development = json.loads((ROOT / "data/public/development.json").read_text(encoding="utf-8"))
    catalog = validate_catalog(args.catalog.read_bytes(), source["catalog_sha256"])
    split = freeze_split(catalog, source, development)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(split, stream, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
