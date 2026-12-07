import json
import os
import subprocess
import tarfile
from pathlib import Path
from tempfile import TemporaryFile


ROOT = Path(__file__).resolve().parents[1]


def write_context(root, stream):
    files = [root / name for name in (
        "Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock", "scripts/build_dev_snapshots.py",
        "data/dev/manifest.json", "knowledge/manifest.json", "knowledge/versions/m0-v1.json",
        "evaluation/public/run_manifest.json", "evaluation/public/ablation_manifest.json",
        "evaluation/public/run_manifest_v2.json", "evaluation/public/ablation_manifest_v2.json",
    )]
    for directory, pattern in (("src/sre_agent", "**/*.py"), ("migrations", "*.sql")):
        files.extend(sorted((root / directory).glob(pattern)))
    release = json.loads((root / "knowledge/versions/m0-v1.json").read_bytes())
    for document in release["documents"]:
        relative = Path(document["path"])
        if relative.parent != Path("runbooks") or relative.suffix != ".md":
            raise ValueError(f"unexpected M0 runbook path: {relative}")
        files.append(root / "knowledge" / relative)
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for path in files:
            if path.resolve(strict=True) != path or not path.is_file():
                raise ValueError(f"expected a regular build input: {path.relative_to(root)}")
            archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)


def main():
    with TemporaryFile() as context:
        write_context(ROOT, context)
        context.seek(0)
        image = os.environ.get("SRE_PYTHON_IMAGE") or "python:3.12-slim"
        return subprocess.run(["docker", "build", "--tag", "sre-on-call-agent:m0", "--build-arg",
                               f"PYTHON_IMAGE={image}", "-"], stdin=context).returncode


if __name__ == "__main__":
    raise SystemExit(main())
