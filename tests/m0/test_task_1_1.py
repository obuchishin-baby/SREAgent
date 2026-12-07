import io
import json
import os
import runpy
import subprocess
import sys
import urllib.request
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "probe_dependencies.py"


def run_probe(tmp_path, **settings):
    output = tmp_path / "probe.json"
    env = {key: value for key, value in os.environ.items() if not key.startswith("SRE_")}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--output", str(output)],
        env=env | settings,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert output.is_file(), result.stderr
    return result, json.loads(output.read_text(encoding="utf-8"))


def test_missing_configuration_is_recorded_for_each_dependency(tmp_path):
    result, report = run_probe(tmp_path)

    assert result.returncode == 1
    assert {
        name: probe["status"] for name, probe in report["probes"].items()
    } == {"model": "blocked", "postgresql": "blocked", "public_samples": "blocked"}


@pytest.mark.parametrize(("provider", "base_url", "model", "key", "endpoint"), [
    (None, None, "test-model", "test-key", "https://api.openai.com/v1/chat/completions"),
    ("deepseek", None, "deepseek-flash", "test-key", "https://api.deepseek.com/beta/chat/completions"),
    (None, "https://gateway.example/v1/", "gateway-model", "test-key",
     "https://gateway.example/v1/chat/completions"),
    ("compatible", "http://127.0.0.1:11434/v1", "local-model", None,
     "http://127.0.0.1:11434/v1/chat/completions"),
])
def test_model_uses_provider_wire_format(monkeypatch, provider, base_url, model, key, endpoint):
    def respond(opener, request, *, timeout):
        body = json.loads(request.data)
        assert request.full_url == endpoint
        assert timeout == 30
        assert request.get_header("Authorization") == (f"Bearer {key}" if key else None)
        assert body["model"] == model
        function = body["tools"][0]["function"]
        assert function["name"] == "probe_echo"
        if base_url:
            assert "strict" not in function
            assert "tool_choice" not in body
            assert body["max_tokens"] == 1500
            assert "parallel_tool_calls" not in body
            assert "thinking" not in body
        else:
            assert function["strict"] is True
            assert body["tool_choice"]["function"]["name"] == "probe_echo"
            if provider == "deepseek":
                assert body["thinking"] == {"type": "disabled"}
                assert body["max_tokens"] == 1500
                assert "parallel_tool_calls" not in body
            else:
                assert body["max_completion_tokens"] == 1500
        return io.BytesIO(json.dumps({
            "id": "test-response",
            "choices": [{"message": {"tool_calls": [{
                "type": "function",
                "function": {"name": "probe_echo", "arguments": '{"value":"g0"}'},
            }]}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }).encode())

    for name, value in {
        "SRE_MODEL_PROVIDER": provider, "SRE_MODEL_BASE_URL": base_url,
        "SRE_MODEL_API_KEY": key, "SRE_MODEL": model,
    }.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", respond)

    probe = runpy.run_path(str(SCRIPT)).get("probe_model")
    assert callable(probe), "structured model probe is missing"
    result = probe()
    assert result["status"] == "ok"
    assert result["response_id"] == "test-response"
    assert result["usage"]["total_tokens"] == 15
    assert "test-key" not in json.dumps(result)


@pytest.mark.parametrize(("provider", "base_url", "model"), [
    (None, None, "deepseek-flash"),
    ("deepseek", "https://api.openai.com/v1", "deepseek-flash"),
    ("unsupported", None, "test-model"),
    ("compatible", None, "test-model"),
    ("compatible", "http://gateway.example/v1", "test-model"),
    ("compatible", "https://user:secret@gateway.example/v1", "test-model"),
    ("compatible", "https://gateway.example/v1?secret=value", "test-model"),
])
def test_invalid_model_configuration_never_sends_key(monkeypatch, provider, base_url, model):
    def unexpected_request(*args, **kwargs):
        pytest.fail("Invalid configuration must not send a request")

    for name, value in {"SRE_MODEL_PROVIDER": provider, "SRE_MODEL_BASE_URL": base_url}.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("SRE_MODEL_API_KEY", "secret")
    monkeypatch.setenv("SRE_MODEL", model)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", unexpected_request)

    result = runpy.run_path(str(SCRIPT))["probe_model"]()
    assert result["status"] == "blocked"
    assert "secret" not in json.dumps(result)


def test_model_probe_does_not_follow_redirects(monkeypatch):
    monkeypatch.setenv("SRE_MODEL_PROVIDER", "openai")
    monkeypatch.delenv("SRE_MODEL_BASE_URL", raising=False)
    monkeypatch.setenv("SRE_MODEL_API_KEY", "secret")
    monkeypatch.setenv("SRE_MODEL", "test-model")

    def redirect(opener, request, *, timeout):
        handler = next(handler for handler in opener.handlers
                       if isinstance(handler, urllib.request.HTTPRedirectHandler))
        handler.redirect_request(request, None, 307, "Redirect", {}, "https://other.example")
        pytest.fail("The redirect handler must refuse to forward the request")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", redirect)
    assert runpy.run_path(str(SCRIPT))["probe_model"]() == {"status": "failed", "reason": "HTTP 307"}


def test_database_probe_executes_select_one(monkeypatch):
    def execute(query):
        assert query == "SELECT 1"
        return SimpleNamespace(fetchone=lambda: (1,))

    def connect(dsn, *, connect_timeout):
        assert dsn == "postgresql://example.invalid/g0"
        assert connect_timeout == 5
        return nullcontext(SimpleNamespace(execute=execute))

    monkeypatch.setenv("SRE_DATABASE_URL", "postgresql://example.invalid/g0")
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=connect))
    probe = runpy.run_path(str(SCRIPT)).get("probe_postgresql")
    assert callable(probe), "PostgreSQL probe is missing"
    assert probe() == {"status": "ok"}


def test_public_probe_reads_sample_fields_without_copying_labels(tmp_path):
    (tmp_path / "metrics.csv").write_text("time,latency\n0,12\n", encoding="utf-8")
    manifest = tmp_path / "samples.json"
    manifest.write_text(json.dumps({
        "source": "RCAEval RE2-OB", "version": "test-only",
        "samples": [{
            "case_id": "dev-001", "split": "dev",
            "modalities": {"metrics": "metrics.csv"},
            "labels": {"service": "do-not-copy"},
        }],
    }), encoding="utf-8")

    result, report = run_probe(tmp_path, SRE_PUBLIC_SAMPLE_MANIFEST=str(manifest))

    assert result.returncode == 1
    public = report["probes"]["public_samples"]
    assert public["status"] == "ok"
    assert public["samples"] == [{
        "case_id": "dev-001", "split": "dev",
        "modalities": {"metrics": ["time", "latency"]}, "label_fields": ["service"],
    }]
    assert "do-not-copy" not in json.dumps(report)


def test_unreadable_public_sample_does_not_fail_local_probes(tmp_path, monkeypatch):
    monkeypatch.setenv("SRE_PUBLIC_SAMPLE_MANIFEST", str(tmp_path / "missing.json"))
    output = tmp_path / "nested" / "probe.json"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--output", str(output)])
    main = runpy.run_path(str(SCRIPT))["main"]
    for name in ("probe_model", "probe_postgresql"):
        monkeypatch.setitem(main.__globals__, name, lambda: {"status": "ok"})

    assert main() == 0
    assert json.loads(output.read_text(encoding="utf-8"))["probes"]["public_samples"]["status"] == "failed"
