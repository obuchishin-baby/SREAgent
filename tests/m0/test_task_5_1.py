import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2] / "knowledge"


def test_six_reviewed_runbooks_have_pinned_sources_and_stable_sections():
    release = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    assert release["version"] == "m0-v1"
    documents = release["documents"]
    assert {doc["document_id"] for doc in documents} == {
        "pool", "index", "lifecycle", "coverage", "timeouts", "evidence",
    }
    assert len(documents) == 6
    for doc in documents:
        assert doc["review_status"] == "reviewed"
        assert doc["reviewer"] and doc["source"].startswith("https://")
        assert doc["version"] and doc["services"] and doc["kind"] == "generic_runbook"
        body = (ROOT / doc["path"]).read_bytes()
        assert hashlib.sha256(body.replace(b"\r\n", b"\n")).hexdigest() == doc["sha256"]
        assert body.count(b"\n## ") >= 2
