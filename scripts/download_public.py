import argparse
import hashlib
import hmac
import json
import re
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
ENTRY_PATH = re.compile(r"re2ob_[a-z0-9-]+_[a-z0-9-]+_\d+/(?:metrics\.parquet|logs\.parquet|traces\.parquet|inject_time\.txt)")


def fetch_catalog(manifest):
    endpoint = f"https://huggingface.co/api/datasets/{manifest['publisher']}/tree/{manifest['revision']}"
    url = endpoint + "?recursive=true"
    records = []
    visited = set()
    while url:
        if not url.startswith(endpoint + "?") or url in visited:
            raise ValueError("unexpected catalog pagination URL")
        visited.add(url)
        with urlopen(url, timeout=30) as response:
            page = json.load(response)
            link = response.headers.get("Link", "")
        for item in page:
            if item["type"] == "file" and item["path"].startswith("re2ob_"):
                lfs = item.get("lfs")
                records.append({
                    "path": item["path"], "size": item["size"],
                    "hash_type": "sha256" if lfs else "git_sha1",
                    "hash": lfs["oid"] if lfs else item["oid"],
                })
        url = next((match.group(1) for part in link.split(",")
                    if (match := re.fullmatch(r'\s*<([^>]+)>;\s*rel="next"\s*', part))), None)
    return json.dumps(sorted(records, key=lambda item: item["path"]), sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def validate_catalog(raw, expected_digest):
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), expected_digest):
        raise ValueError("public catalog checksum mismatch")
    records = json.loads(raw)
    paths = [record["path"] for record in records]
    if not paths or len(paths) != len(set(paths)) or not all(ENTRY_PATH.fullmatch(path) for path in paths):
        raise ValueError("invalid public catalog paths")
    return records


def matches_file(path, entry):
    if not path.is_file() or path.stat().st_size != entry["size"]:
        return False
    if entry["hash_type"] == "git_sha1":
        digest = hashlib.sha1()
        digest.update(f"blob {entry['size']}\0".encode("ascii"))
    elif entry["hash_type"] == "sha256":
        digest = hashlib.sha256()
    else:
        raise ValueError("unknown file hash type")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, lambda: digest)
    return hmac.compare_digest(digest.hexdigest(), entry["hash"])


def download_file(root, url, entry, *, opener=urlopen, verify_only=False):
    relative = entry["path"]
    if not ENTRY_PATH.fullmatch(relative):
        raise ValueError("invalid public file path")
    final = root / relative
    partial = final.with_suffix(final.suffix + ".part")
    base = root.resolve()
    if any(not path.resolve().is_relative_to(base) or path.is_symlink() for path in (final, partial)):
        raise ValueError("download path is outside the raw cache or is a symlink")
    if final.exists():
        if matches_file(final, entry):
            return "verified"
        raise ValueError(f"checksum mismatch for existing file: {relative}")
    if verify_only:
        raise ValueError(f"file missing: {relative}")
    final.parent.mkdir(parents=True, exist_ok=True)
    size = entry["size"]
    if matches_file(partial, entry):
        partial.replace(final)
        return "downloaded"
    offset = partial.stat().st_size if partial.exists() else 0
    if offset >= size:
        offset = 0
    headers = {"Range": f"bytes={offset}-"} if offset else {}
    with opener(Request(url, headers=headers), timeout=30) as response:
        if response.status == 206:
            if not offset or response.headers.get("Content-Range") != f"bytes {offset}-{size - 1}/{size}":
                raise ValueError(f"unexpected byte range: {relative}")
        elif response.status == 200:
            offset = 0
        else:
            raise ValueError(f"unexpected HTTP status: {response.status}")
        written = offset
        with partial.open("ab" if offset else "wb") as stream:
            while chunk := response.read(1024 * 1024):
                written += len(chunk)
                if written > size:
                    raise ValueError(f"size exceeded: {relative}")
                stream.write(chunk)
    if written != size:
        raise ValueError(f"incomplete download: {relative}")
    if not matches_file(partial, entry):
        raise ValueError(f"checksum mismatch: {relative}")
    partial.replace(final)
    return "downloaded"


def main():
    parser = argparse.ArgumentParser(description="Cache and verify pinned RCAEval RE2-OB files for offline preparation.")
    parser.add_argument("--case", action="append", default=[], help="Repeat to select additional upstream cases.")
    parser.add_argument("--all", action="store_true", help="Explicitly select the full raw dataset.")
    parser.add_argument("--verify-only", action="store_true", help="Do not use the network.")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "m1" / "rcaeval-raw")
    options = parser.parse_args()
    if options.all and options.case:
        parser.error("use either --all or --case")
    manifest = json.loads((ROOT / "data" / "public" / "manifest.json").read_text(encoding="utf-8"))
    cache = options.output / "catalog.json"
    try:
        raw = cache.read_bytes() if cache.exists() or options.verify_only else fetch_catalog(manifest)
        records = validate_catalog(raw, manifest["catalog_sha256"])
        available = {entry["path"].split("/")[0] for entry in records}
        if len(available) != manifest["cases"] or len(records) != manifest["files"]:
            raise ValueError("catalog counts do not match the pinned manifest")
        selected = available if options.all else set(options.case)
        if not selected <= available:
            raise ValueError("at least one requested case is absent from the pinned catalog")
        if not cache.exists():
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(raw)
        for entry in records:
            if entry["path"].split("/")[0] not in selected:
                continue
            url = f"{manifest['source']}/resolve/{manifest['revision']}/{quote(entry['path'])}"
            status = download_file(options.output, url, entry, verify_only=options.verify_only)
            print(f"{status}: {entry['path']}")
    except (OSError, ValueError) as error:
        parser.exit(1, f"RCAEval: {error}\n")
    print(f"Verified catalog: {len(available)} cases, {len(records)} files; selected {len(selected)} cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
