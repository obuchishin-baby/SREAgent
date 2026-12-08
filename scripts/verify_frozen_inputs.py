"""Verify and optionally restore the exact frozen evaluation inputs."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import zipfile


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "repro/frozen-evaluation-inputs"
CHUNK = 1024 * 1024


def checked_name(name: str) -> None:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or str(path) != name:
        raise ValueError(f"Unsafe archive path: {name}")


def digest_stream(stream, output: Path | None = None) -> tuple[int, str]:
    size = 0
    digest = hashlib.sha256()
    writer = None
    try:
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            writer = output.open("xb")
        while chunk := stream.read(CHUNK):
            size += len(chunk)
            digest.update(chunk)
            if writer is not None:
                writer.write(chunk)
    finally:
        if writer is not None:
            writer.close()
    return size, digest.hexdigest()


def check(actual: tuple[int, str], expected: dict, name: str) -> None:
    if actual != (expected["bytes"], expected["sha256"]):
        raise ValueError(f"Size or SHA-256 mismatch: {name}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--extract", type=Path, help="restore local/ and holdout/ under an empty directory")
    args = parser.parse_args()
    manifest = json.loads((PACKAGE / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["format_version"] == 1
    assert len(manifest["payloads"]["local"]) == 16
    assert len(manifest["payloads"]["holdout"]) == 22
    target = args.extract.resolve() if args.extract is not None else None
    if target is not None and target.exists() and any(target.iterdir()):
        raise ValueError("Extraction directory must be empty")

    for group in ("local", "holdout"):
        expected = manifest["payloads"][group]
        archive_members = set()
        if group == "holdout":
            for archive_name, archive_info in manifest["archives"].items():
                checked_name(archive_name)
                archive_path = PACKAGE / group / archive_name
                with archive_path.open("rb") as stream:
                    check(digest_stream(stream), archive_info, archive_name)
                with zipfile.ZipFile(archive_path) as archive:
                    names = archive.namelist()
                    if len(names) != len(set(names)) or sorted(names) != sorted(archive_info["members"]):
                        raise ValueError(f"Unexpected archive entries: {archive_name}")
                    for name in names:
                        checked_name(name)
                        if name not in expected or name in archive_members:
                            raise ValueError(f"Unexpected or duplicate payload: {name}")
                        archive_members.add(name)
                        with archive.open(name) as stream:
                            output = target / group / name if target is not None else None
                            check(digest_stream(stream, output), expected[name], name)
        loose = set(expected) - archive_members
        actual_loose = {
            path.relative_to(PACKAGE / group).as_posix()
            for path in (PACKAGE / group).rglob("*") if path.is_file() and path.suffix != ".zip"
        }
        if actual_loose != loose:
            raise ValueError(f"Loose payload mismatch for {group}")
        for name in sorted(loose):
            checked_name(name)
            with (PACKAGE / group / name).open("rb") as stream:
                output = target / group / name if target is not None else None
                check(digest_stream(stream, output), expected[name], name)
    print("PASS: 16 local and 22 holdout files match the frozen manifests.")
    if target is not None:
        print(f"Restored files under {target}")


if __name__ == "__main__":
    main()
