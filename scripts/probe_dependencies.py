import argparse
import csv
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit


class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


def model_endpoint(model):
    base_url = os.getenv("SRE_MODEL_BASE_URL", "").strip()
    provider = os.getenv("SRE_MODEL_PROVIDER", "").strip().lower()
    provider = provider or ("compatible" if base_url else "openai")
    defaults = {"openai": "https://api.openai.com/v1", "deepseek": "https://api.deepseek.com/beta"}
    if provider not in (*defaults, "compatible"):
        raise ValueError("Set SRE_MODEL_PROVIDER to openai, deepseek, or compatible.")
    base_url = base_url or defaults.get(provider)
    if not base_url:
        raise ValueError("Set SRE_MODEL_BASE_URL for the compatible provider.")

    try:
        endpoint = urlsplit(base_url)
        host = (endpoint.hostname or "").rstrip(".")
        port = endpoint.port
    except ValueError:
        raise ValueError("Invalid SRE_MODEL_BASE_URL.") from None
    loopback = host in {"localhost", "127.0.0.1", "::1"}
    if (
        not host or port == 0 or endpoint.username is not None
        or any(character.isspace() or character in "\\?#" for character in base_url)
        or not (endpoint.scheme == "https" or (loopback and endpoint.scheme == "http"))
    ):
        raise ValueError("Use a trusted HTTPS API base URL (HTTP only for loopback), without credentials or query parameters.")
    if host == "api.openai.com" and (provider != "openai" or model.lower().startswith("deepseek")):
        raise ValueError("Use SRE_MODEL_PROVIDER=deepseek or the correct compatible API base URL.")
    if host == "api.deepseek.com" and provider != "deepseek":
        raise ValueError("Use SRE_MODEL_PROVIDER=deepseek for the official DeepSeek endpoint.")
    if host == "api.deepseek.com" and endpoint.path.rstrip("/") != "/beta":
        raise ValueError("The official DeepSeek strict tool probe requires the /beta base URL.")

    return provider, base_url.rstrip("/") + "/chat/completions", loopback


def probe_model():
    key = os.getenv("SRE_MODEL_API_KEY", "").strip()
    model = os.getenv("SRE_MODEL", "").strip()
    if not model:
        return {"status": "blocked", "reason": "Set SRE_MODEL."}
    try:
        provider, endpoint, loopback = model_endpoint(model)
    except ValueError as error:
        return {"status": "blocked", "reason": str(error)}
    if not key and not (provider == "compatible" and loopback):
        return {"status": "blocked", "reason": "Set SRE_MODEL_API_KEY."}

    function = {
        "name": "probe_echo",
        "description": "Return the supplied test value.",
        "parameters": {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
            "additionalProperties": False,
        },
    }
    body = {
        "model": model,
        "messages": [{"role": "user", "content": "Call probe_echo with value g0."}],
        "tools": [{"type": "function", "function": function}],
    }
    if provider != "compatible":
        function["strict"] = True
        body["tool_choice"] = {"type": "function", "function": {"name": function["name"]}}
    if provider == "openai":
        body.update(parallel_tool_calls=False, max_completion_tokens=1500)
    else:
        body["max_tokens"] = 1500
    if provider == "deepseek":
        body["thinking"] = {"type": "disabled"}

    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode(),
        headers=headers,
    )
    try:
        opener = urllib.request.build_opener(RejectRedirects())
        with opener.open(request, timeout=30) as response:
            payload = json.load(response)
        call, = payload["choices"][0]["message"]["tool_calls"]
        if (
            call["type"] != "function"
            or call["function"]["name"] != function["name"]
            or json.loads(call["function"]["arguments"]) != {"value": "g0"}
        ):
            return {"status": "failed", "reason": "Unexpected structured tool call."}
    except urllib.error.HTTPError as error:
        return {"status": "failed", "reason": f"HTTP {error.code}"}
    except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
        return {"status": "failed", "reason": type(error).__name__}
    return {
        "status": "ok",
        "provider": provider,
        "model": model,
        "response_id": payload.get("id"),
        "tool_call": {"name": function["name"], "arguments": {"value": "g0"}},
        "usage": payload.get("usage"),
    }


def probe_postgresql():
    dsn = os.getenv("SRE_DATABASE_URL")
    if not dsn:
        return {"status": "blocked", "reason": "Set SRE_DATABASE_URL."}
    try:
        import psycopg
    except ImportError:
        return {"status": "blocked", "reason": "Install psycopg[binary]."}
    try:
        with psycopg.connect(dsn, connect_timeout=5) as connection:
            if connection.execute("SELECT 1").fetchone() != (1,):
                return {"status": "failed", "reason": "Unexpected SELECT 1 result."}
    except (psycopg.Error, ValueError) as error:
        return {"status": "failed", "reason": type(error).__name__}
    return {"status": "ok"}


def inspect_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as sample_file:
        reader = csv.reader(sample_file, strict=True)
        fields, first_row = next(reader, []), next(reader, [])
    if not fields or not all(fields) or len(set(fields)) != len(fields) or len(first_row) != len(fields):
        raise ValueError("Expected a CSV header and at least one complete record.")
    return fields


def probe_public_samples():
    setting = os.getenv("SRE_PUBLIC_SAMPLE_MANIFEST")
    if not setting:
        return {"status": "blocked", "reason": "Set SRE_PUBLIC_SAMPLE_MANIFEST."}
    manifest = Path(setting)
    try:
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
        source, version, entries = data["source"], data["version"], data["samples"]
        if not all(isinstance(value, str) and value.strip() for value in (source, version)):
            raise ValueError("Expected dataset source and version.")
        if not isinstance(entries, list) or not 1 <= len(entries) <= 2:
            raise ValueError("Expected one or two development samples.")
        samples = []
        for entry in entries:
            case_id, modalities, labels = entry["case_id"], entry["modalities"], entry["labels"]
            if (
                entry["split"] != "dev"
                or not isinstance(case_id, str) or not case_id.strip()
                or any(sample["case_id"] == case_id for sample in samples)
                or not isinstance(modalities, dict) or not modalities
                or not isinstance(labels, dict)
            ):
                raise ValueError("Invalid development sample entry.")
            samples.append({
                "case_id": case_id,
                "split": "dev",
                "modalities": {
                    name: inspect_csv(manifest.parent / relative_path)
                    for name, relative_path in modalities.items()
                },
                "label_fields": sorted(labels),
            })
    except (OSError, ValueError, TypeError, KeyError, csv.Error) as error:
        return {"status": "failed", "reason": type(error).__name__}
    return {"status": "ok", "source": source, "version": version, "samples": samples}


def main():
    parser = argparse.ArgumentParser(description="Probe M0 dependencies independently.")
    parser.add_argument("--output", type=Path, default=Path("artifacts/m0/task-1.1.json"))
    output = parser.parse_args().output
    started = monotonic()
    probes = {
        "model": probe_model(),
        "postgresql": probe_postgresql(),
        "public_samples": probe_public_samples(),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps({"probes": probes, "elapsed_seconds": monotonic() - started}, indent=2) + "\n",
        encoding="utf-8",
    )
    return int(any(probes[name]["status"] != "ok" for name in ("model", "postgresql")))


if __name__ == "__main__":
    raise SystemExit(main())
