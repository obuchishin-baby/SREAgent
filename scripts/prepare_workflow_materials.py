"""Prepare source-only candidates; no model calls or acceptance-label claims.

The selection and source-file catalog are immutable. Review them separately from
the model-visible observation export. A downloaded candidate is not a reviewed
acceptance group and must never be copied directly into a ready protocol.
"""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.request import urlopen

try:
    from scripts.download_public import matches_file
except ModuleNotFoundError:
    from download_public import matches_file


REPOSITORY = "anon-ops/ops-lite"
REVISION = "581eba39d0bfd2d397eded6cd7cbe3303255521a"
SOURCE = f"https://huggingface.co/datasets/{REPOSITORY}/resolve/{REVISION}"
SEED = "investigation-workflow-materials-v1"
SOURCE_PATH = re.compile(
    r"cases/[A-Za-z0-9_-]+/(?:(?:normal|abnormal)_(?:traces|logs|metrics|"
    r"metrics_histogram|metrics_sum)\.parquet|(?:env|injection|label|causal_graph)\.json)")
TEXT_SUFFIXES = {".json", ".jsonl", ".md", ".py", ".yaml", ".yml", ".toml", ".txt"}


def group_key(row):
    """Conservatively group repeated recordings by system/required roots/types."""
    return json.dumps([row["system"], sorted(set(row["root_services"])),
                       sorted(set(row["chaos_types"]))], separators=(",", ":"))


def scan_history(catalog, roots):
    names = {row["name"].encode() for row in catalog}
    prefixes = sorted({name.split(b"-", 1)[0] for name in names})
    pattern = re.compile(rb"(?<![A-Za-z0-9_-])(?:" + b"|".join(re.escape(p) for p in prefixes)
                         + rb")-[A-Za-z0-9_-]+")
    overlap = max(map(len, names)) + 2
    found, files = defaultdict(list), []
    skipped = []
    for alias, root in sorted(roots.items()):
        root = Path(root).resolve()
        if not root.is_dir():
            raise ValueError(f"missing history root: {alias}")
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                skipped.append(f"{alias}/{relative.as_posix()}")
                continue
            if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
                continue
            ref = f"{alias}/{relative.as_posix()}"
            hits = set(pattern.findall(relative.as_posix().encode())) & names
            digest, size, tail = sha256(), 0, b""
            with path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
                    size += len(chunk)
                    text = tail + chunk
                    # Hold the trailing token until the next block establishes its boundary.
                    hits.update(m.group() for m in pattern.finditer(text)
                                if m.end() < len(text) and m.group() in names)
                    tail = text[-overlap:]
                hits.update(set(pattern.findall(tail)) & names)
            files.append({"path": ref, "bytes": size, "sha256": digest.hexdigest()})
            for name in sorted(hits):
                found[name.decode()].append(ref)
    return {"cases": dict(sorted(found.items())), "files": files, "skipped": skipped,
            "scope": "named text trees and filenames; archives, databases and other workspaces not inspected"}


def select_candidates(catalog, history, *, seed=SEED):
    by_name = {row["name"]: row for row in catalog}
    if len(by_name) != len(catalog):
        raise ValueError("duplicate source case names")
    excluded = {group_key(by_name[name]) for name in history["cases"] if name in by_name}
    groups = set(excluded)
    queues = defaultdict(list)
    for row in sorted(catalog, key=lambda r: sha256(f"{seed}:{r['name']}".encode()).hexdigest()):
        key = group_key(row)
        if row["n_required_faults"] != 1 or not row["root_services"] or key in groups:
            continue
        groups.add(key)
        queues[row["system"]].append(row)
    selected, shortfall = [], {}
    systems = sorted(queues)
    for split, count in (("development", 6), ("acceptance_candidate", 8)):
        taken = 0
        while taken < count:
            progress = False
            for system in systems:
                if taken == count:
                    break
                if not queues[system]:
                    continue
                row = queues[system].pop(0)
                selected.append({**row, "group_id": "ops-" + sha256(group_key(row).encode()).hexdigest()[:16],
                    "anonymous_case_id": f"external-{300 + len(selected)}", "split": split,
                    "category": None, "review_status": "pending",
                    "historical_contact": "no_match_in_scanned_history"})
                taken += 1
                progress = True
            if not progress:
                break
        shortfall[split] = count - taken
    return {"version": "workflow-materials-v1", "repository": REPOSITORY, "revision": REVISION,
            "seed": seed, "grouping": "system + sorted required root services + sorted required chaos types",
            "selection": "single required root; SHA256(seed:source-name); round robin systems; no replacements",
            "status": "source_candidates_only", "ready_for_evaluation": False,
            "excluded_groups": sorted(excluded), "candidates": selected, "shortfall": shortfall,
            "pending": ["telemetry_and_capability_review", "four_category_coverage",
                        "independent_support_and_counterevidence_review", "frozen_execution_protocol"]}


def freeze_selection(value, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def acquire_file(root, entry, *, opener=urlopen, verify_only=False):
    relative = entry["path"]
    if not SOURCE_PATH.fullmatch(relative):
        raise ValueError("invalid source path")
    root = Path(root).resolve()
    final = root / relative
    partial = final.with_suffix(final.suffix + ".part")
    if any(path.is_symlink() or not path.resolve().is_relative_to(root) for path in (final, partial)):
        raise ValueError("source path escapes cache")
    if final.exists():
        if not matches_file(final, entry):
            raise ValueError(f"source checksum mismatch: {relative}")
        return "verified"
    if verify_only:
        raise ValueError(f"missing source: {relative}")
    final.parent.mkdir(parents=True, exist_ok=True)
    with opener(f"{SOURCE}/{relative}", timeout=45) as response, partial.open("wb") as stream:
        size = 0
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > entry["size"]:
                raise ValueError(f"source size exceeded: {relative}")
            stream.write(chunk)
    if not matches_file(partial, entry):
        raise ValueError(f"source checksum mismatch: {relative}")
    partial.replace(final)
    return "downloaded"


def validate_source_tree(case, tree):
    filenames = {f"{phase}_{family}.parquet" for phase in ("normal", "abnormal")
                 for family in ("traces", "logs", "metrics", "metrics_histogram", "metrics_sum")}
    filenames.update(f"{name}.json" for name in ("env", "injection", "label", "causal_graph"))
    expected = {f"cases/{case}/{name}" for name in filenames}
    paths = [row["path"] for row in tree if row["type"] == "file"]
    if set(paths) != expected or len(paths) != len(expected):
        raise ValueError("incomplete or unexpected source tree")
    result = []
    for row in sorted(tree, key=lambda r: r["path"]):
        if row["type"] != "file":
            continue
        lfs = row.get("lfs")
        result.append({"path": row["path"], "size": row["size"],
                       "hash_type": "sha256" if lfs else "git_sha1",
                       "hash": lfs["oid"] if lfs else row["oid"],
                       "role": "telemetry" if row["path"].endswith(".parquet")
                               else "withheld_source_metadata"})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--history-root", action="append", default=[], metavar="ALIAS=PATH")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raw = args.catalog.read_bytes()
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    roots = {}
    for argument in args.history_root:
        alias, separator, path = argument.partition("=")
        if not separator or not alias or not path or alias in roots:
            parser.error("history roots require distinct nonempty ALIAS=PATH values")
        roots[alias] = path
    if not roots:
        parser.error("at least one explicit historical source tree is required")
    history = scan_history(rows, roots)
    selection = select_candidates(rows, history)
    selection["catalog_sha256"] = sha256(raw).hexdigest()
    selection["history"] = history
    freeze_selection(selection, args.output)
    print(json.dumps({"selection": str(args.output), "history_files": len(history["files"]),
                      "previously_seen_cases": len(history["cases"]),
                      "selected": len(selection["candidates"]), "shortfall": selection["shortfall"]}))


if __name__ == "__main__":
    main()
