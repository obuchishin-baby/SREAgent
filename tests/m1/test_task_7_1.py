import hashlib
import io
import json
import runpy
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def test_official_manifest_pins_source_and_catalog():
    path = ROOT / "data/public/manifest.json"
    assert path.is_file(), "public source manifest is missing"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["revision"] == "8b6c06a7a15bcecdbf70b611a13b789c5925dc17"
    assert manifest["license"] == "MIT"
    assert len(manifest["catalog_sha256"]) == 64
    assert manifest["dataset"] == "RE2-OB"
    assert manifest["reserved_development_group"] == "re2ob_checkoutservice_cpu"
    assert manifest["compressed_bytes"] > 0


def catalog_entry(payload):
    return {"path": "re2ob_checkoutservice_cpu_1/metrics.parquet", "size": len(payload),
            "hash_type": "sha256", "hash": hashlib.sha256(payload).hexdigest()}


class Body(io.BytesIO):
    def __init__(self, payload, status=200, headers=None):
        super().__init__(payload)
        self.status = status
        self.headers = headers or {}


@pytest.fixture
def downloader():
    path = ROOT / "scripts/download_public.py"
    assert path.is_file(), "public download entrypoint is missing"
    return runpy.run_path(str(path))


def test_resumes_a_partial_download_but_never_skips_verification(downloader, tmp_path):
    payload = b"abcdefgh"
    entry = catalog_entry(payload)
    final = tmp_path / entry["path"]
    final.parent.mkdir()
    partial = final.with_suffix(".parquet.part")
    partial.write_bytes(payload[:3])
    requests = []

    def request(url, *, timeout):
        requests.append(url.get_header("Range"))
        return Body(payload[3:], 206, {"Content-Range": "bytes 3-7/8"})

    download = downloader["download_file"]
    assert download(tmp_path, "https://example.invalid/file", entry, opener=request) == "downloaded"
    assert requests == ["bytes=3-"]
    assert final.read_bytes() == payload and not partial.exists()
    assert download(tmp_path, "https://example.invalid/file", entry, opener=request) == "verified"
    final.write_bytes(b"abcdefgh"[::-1])
    with pytest.raises(ValueError, match="checksum"):
        download(tmp_path, "https://example.invalid/file", entry, opener=request)


def test_interrupted_or_corrupt_data_never_becomes_a_final_file(downloader, tmp_path):
    payload = b"abcdefgh"
    entry = catalog_entry(payload)
    final = tmp_path / entry["path"]
    download = downloader["download_file"]
    with pytest.raises(ValueError, match="incomplete"):
        download(tmp_path, "https://example.invalid/file", entry, opener=lambda *_args, **_kw: Body(b"abc"))
    assert not final.exists()
    with pytest.raises(ValueError, match="checksum"):
        download(tmp_path, "https://example.invalid/file", entry, opener=lambda *_args, **_kw: Body(b"12345678"))
    assert not final.exists()


def test_catalog_detects_tampering_and_supports_git_blob_hash(downloader, tmp_path):
    entry = catalog_entry(b"abc")
    data = json.dumps([entry], sort_keys=True, separators=(",", ":")).encode()
    assert downloader["validate_catalog"](data, hashlib.sha256(data).hexdigest()) == [entry]
    with pytest.raises(ValueError, match="catalog checksum"):
        downloader["validate_catalog"](data + b" ", hashlib.sha256(data).hexdigest())
    timestamp = b"1692646911"
    blob = tmp_path / "inject_time.txt"
    blob.write_bytes(timestamp)
    digest = hashlib.sha1(b"blob 10\x00" + timestamp).hexdigest()
    assert downloader["matches_file"](blob, {"size": 10, "hash_type": "git_sha1", "hash": digest})
