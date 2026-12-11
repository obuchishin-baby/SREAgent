"""Download/verify the immutable public source selection without loading a model.

Cache includes answer metadata: never mount it as an agent observation root.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import urlopen

from prepare_workflow_materials import (
    REPOSITORY, REVISION, acquire_file, freeze_selection, validate_source_tree,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    selection_bytes = args.selection.read_bytes()
    selection = json.loads(selection_bytes)
    if (selection["repository"], selection["revision"]) != (REPOSITORY, REVISION):
        parser.error("source revision differs from the pinned acquisition code")
    digest = sha256(selection_bytes).hexdigest()
    catalog_path = args.cache / "source-files.json"
    if catalog_path.exists():
        catalog = json.loads(catalog_path.read_bytes())
        if catalog["selection_sha256"] != digest:
            parser.error("source catalog belongs to another selection")
        for candidate in selection["candidates"]:
            case = candidate["name"]
            tree = catalog["trees"][case]
            if validate_source_tree(case, tree) != catalog["files"][case]:
                parser.error("source file catalog differs from saved tree")
    else:
        if args.verify_only:
            parser.error("source file catalog missing")
        catalog = {"selection_sha256": digest, "repository": REPOSITORY,
                   "revision": REVISION, "trees": {}, "files": {}}
        for candidate in selection["candidates"]:
            case = candidate["name"]
            url = f"https://huggingface.co/api/datasets/{REPOSITORY}/tree/{REVISION}/cases/{case}"
            with urlopen(url, timeout=30) as response:
                tree = json.load(response)
            catalog["trees"][case] = tree
            catalog["files"][case] = validate_source_tree(case, tree)
        freeze_selection(catalog, catalog_path)
    entries = [entry for values in catalog["files"].values() for entry in values]

    def download(entry):
        status = acquire_file(args.cache, entry, verify_only=args.verify_only)
        return {"path": entry["path"], "status": status, "size": entry["size"]}

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(download, entries))
    audit = {"status": "verified", "selection_sha256": digest,
             "source_catalog_sha256": sha256(catalog_path.read_bytes()).hexdigest(),
             "cases": len(catalog["files"]), "files": len(results),
             "bytes": sum(row["size"] for row in results), "model_requests": 0,
             "results": results}
    (args.cache / "acquisition-audit.json").write_text(
        json.dumps(audit, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in audit.items() if key != "results"}), flush=True)


if __name__ == "__main__":
    main()
