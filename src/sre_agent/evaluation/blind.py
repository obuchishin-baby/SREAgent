import hashlib
import json
import re
from pathlib import Path

from sre_agent.domain.models import TimeWindow
from sre_agent.knowledge.chunks import contained_path, load_manifest
from sre_agent.tools.public_data import ANSWER_FIELD, ANSWER_VALUE, SOURCES, TEST_SOURCE


CASE_ID = re.compile(r"public-test-\d{3}")
KNOWLEDGE_CASE = re.compile(r"(?i)\b(?:public-test-\d+|re2-ob-\d{4})\b")
RECORD_FIELDS = {"source_record_id", "entity", "event_time", "content", "original_location"}
CONTENT_FIELDS = {
    "metrics": {"signal", "value"},
    "logs": {"message", "message_truncated"},
    "traces": {"trace_id", "span_id", "duration", "status_code", "parent_span_id", "parent_service", "parent_redacted"},
}


def answer_marker(value):
    return ANSWER_VALUE.search(value) or ANSWER_FIELD.search(value)


def has_answer_marker(value):
    if isinstance(value, str):
        return bool(answer_marker(value))
    if isinstance(value, dict):
        return any(has_answer_marker(item) for item in value.values())
    if isinstance(value, list):
        return any(has_answer_marker(item) for item in value)
    return False


def checked_file(path: Path):
    if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
        raise ValueError("expected a regular, unlinked evaluation file")
    return path


def checked_directory(path: Path):
    if not path.is_dir() or path.is_symlink() or path.is_junction():
        raise ValueError("expected a regular evaluation directory")
    return path


def audit_observations(root: Path, case_ids=None):
    checked_directory(root)
    manifest_path = checked_file(root / "manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if set(manifest) != {"source", "split", "cases"} or (manifest["source"], manifest["split"]) != (TEST_SOURCE, "test"):
        raise ValueError("invalid blind manifest")
    cases = {}
    for case in manifest["cases"]:
        if set(case) != {"case_id", "window", "allowed_services", "modalities"}:
            raise ValueError("unexpected blind manifest field")
        case_id = case["case_id"]
        if not CASE_ID.fullmatch(case_id) or case_id in cases:
            raise ValueError("invalid or duplicate anonymous case ID")
        TimeWindow.model_validate(case["window"])
        services = case["allowed_services"]
        if not services or any(not re.fullmatch(r"[a-z0-9-]+", name) for name in services):
            raise ValueError("invalid service allowlist")
        cases[case_id] = case
    if case_ids is not None and set(cases) != set(case_ids):
        raise ValueError("blind cases differ from the frozen selection")
    if {item.name for item in root.iterdir()} != {"manifest.json", *cases}:
        raise ValueError("unexpected observation path")
    hashes = {"manifest.json": hashlib.sha256(manifest_path.read_bytes()).hexdigest()}
    for case_id, case in sorted(cases.items()):
        folder = checked_directory(root / case_id)
        modalities = case["modalities"]
        if (set(modalities) != {*SOURCES, "diagnostics", "topology"}
                or modalities["diagnostics"] != "unavailable" or modalities["topology"] != "unavailable"
                or set(modalities.values()) - {"available", "unavailable"}):
            raise ValueError("invalid RE2-OB modality declaration")
        files = {f"{modality}.jsonl": modality for modality in SOURCES if modalities[modality] == "available"}
        if {item.name for item in folder.iterdir()} != set(files):
            raise ValueError("unexpected observation path")
        for name, modality in sorted(files.items()):
            digest = hashlib.sha256()
            with checked_file(folder / name).open("rb") as stream:
                for line in stream:
                    digest.update(line)
                    row = json.loads(line)
                    if (set(row) != RECORD_FIELDS or not set(row["content"]) <= CONTENT_FIELDS[modality]
                            or row["entity"] not in case["allowed_services"]):
                        raise ValueError("unexpected observation field")
                    location = rf"{re.escape(SOURCES[modality])}#row=\d+(?:&column=[a-zA-Z0-9_-]+)?"
                    if not re.fullmatch(location, row["original_location"]):
                        raise ValueError("invalid observation provenance")
                    if has_answer_marker(row):
                        raise ValueError("answer marker in observations")
            hashes[f"{case_id}/{name}"] = digest.hexdigest()
    return hashes


def audit_knowledge(root: Path, *, release=None):
    checked_directory(root)
    root = root.resolve()
    paths = root.rglob("*")
    if release is not None:
        manifest = load_manifest(root, release)
        paths = (contained_path(root, path) for path in
                 {"manifest.json", f"versions/{release}.json", *(doc.path for doc in manifest.documents)})
    hashes = {}
    for path in sorted(paths):
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            checked_directory(path)
            continue
        raw = checked_file(path).read_bytes()
        corpus = relative + "\n" + raw.decode("utf-8")
        if answer_marker(corpus) or KNOWLEDGE_CASE.search(corpus):
            raise ValueError("answer marker in knowledge")
        hashes[relative] = hashlib.sha256(raw).hexdigest()
    return hashes
