import fnmatch
import io
import json
import runpy
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[2]
API_COMMAND = [
    "uvicorn", "sre_agent.api.app:app", "--host", "0.0.0.0", "--port", "8000",
]
MODEL_SETTINGS = {"SRE_MODEL", "SRE_MODEL_PROVIDER", "SRE_MODEL_BASE_URL", "SRE_MODEL_API_KEY"}


def compose():
    # Compose is written in YAML's JSON-compatible form so pytest needs no YAML dependency.
    return json.loads((ROOT / "compose.yaml").read_text(encoding="utf-8"))


def env_example():
    return dict(
        line.split("=", 1)
        for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


def test_api_and_worker_use_one_local_image_with_distinct_entrypoints():
    services = compose()["services"]
    api, worker = services["api"], services["worker"]
    assert api["image"] == worker["image"]
    assert api["build"]["context"] == "."
    assert api["build"]["dockerfile"] == "Dockerfile"
    assert worker["pull_policy"] == "never"
    assert api["command"] == API_COMMAND
    assert worker["command"] == ["python", "-m", "sre_agent.worker"]


def test_only_api_publishes_a_loopback_port():
    services = compose()["services"]
    assert {name: service["ports"] for name, service in services.items() if service.get("ports")} == {
        "api": ["127.0.0.1:8000:8000"],
    }
    assert all(service.get("network_mode") != "host" for service in services.values())


def test_tar_build_context_contains_only_runtime_inputs_and_pinned_knowledge():
    write_context = runpy.run_path(str(ROOT / "scripts/build_runtime_image.py"))["write_context"]
    stream = io.BytesIO()
    write_context(ROOT, stream)
    stream.seek(0)
    frozen = json.loads((ROOT / "evaluation/public/run_manifest.json").read_bytes())
    expected = {"Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock", "scripts/build_dev_snapshots.py",
                "data/dev/manifest.json", "evaluation/public/run_manifest.json", "evaluation/public/ablation_manifest.json",
                "evaluation/public/run_manifest_v2.json", "evaluation/public/ablation_manifest_v2.json",
                *(f"knowledge/{name}" for name in frozen["reviewed_knowledge_files"])}
    for directory, pattern in (("src/sre_agent", "**/*.py"), ("migrations", "*.sql")):
        expected.update(path.relative_to(ROOT).as_posix() for path in (ROOT / directory).glob(pattern))
    with tarfile.open(fileobj=stream, mode="r:gz") as archive:
        assert set(archive.getnames()) == expected
        assert all(member.isfile() for member in archive.getmembers())
        assert archive.extractfile("uv.lock").read() == (ROOT / "uv.lock").read_bytes()


def test_both_processes_wait_for_persistent_postgres():
    config = compose()
    services = config["services"]
    db = services["db"]
    assert db["image"].startswith("postgres:16")
    assert db["volumes"] == ["postgres_data:/var/lib/postgresql/data"]
    assert "postgres_data" in config["volumes"]
    assert "pg_isready" in " ".join(db["healthcheck"]["test"])
    example = env_example()
    dsn = example["SRE_DATABASE_URL"]
    url = urlsplit(dsn)
    assert (url.scheme, url.hostname, url.port) == ("postgresql", "db", 5432)
    assert (url.username, url.password, url.path) == (
        db["environment"]["POSTGRES_USER"], example["POSTGRES_PASSWORD"],
        "/" + db["environment"]["POSTGRES_DB"],
    )
    assert db["environment"]["POSTGRES_PASSWORD"] == "${POSTGRES_PASSWORD:-" + url.password + "}"
    for name in ("api", "worker"):
        assert services[name]["depends_on"]["db"]["condition"] == "service_healthy"
        assert services[name]["environment"]["SRE_DATABASE_URL"] == "${SRE_DATABASE_URL:-" + dsn + "}"


def test_scripted_mode_needs_no_model_credentials():
    example = env_example()
    assert example["SRE_MODEL_MODE"] == "scripted"
    for model_setting in MODEL_SETTINGS:
        assert example[model_setting] == ""
    assert example["SRE_KNOWLEDGE_ROOT"] == ""
    for name in ("api", "worker"):
        env = compose()["services"][name]["environment"]
        assert env["SRE_MODEL_MODE"] == "${SRE_MODEL_MODE:-scripted}"
        optional = (MODEL_SETTINGS | {"SRE_KNOWLEDGE_ROOT"}) - {"SRE_MODEL_API_KEY"}
        for optional_setting in optional:
            assert env[optional_setting] is None
        if name == "worker":
            assert env["SRE_MODEL_API_KEY"] is None
        else:
            assert "SRE_MODEL_API_KEY" not in env


def test_read_only_image_snapshots_match_generator_output(tmp_path):
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    generator = next(
        line for line in dockerfile.splitlines()
        if line.startswith("RUN python scripts/build_dev_snapshots.py ")
    )
    _, _, script, flag, output = shlex.split(generator)
    assert flag == "--output"
    assert f"COPY --from=snapshots {output}/observations/ /app/observations/" in dockerfile
    generated = tmp_path / "new-snapshots"
    subprocess.run([sys.executable, script, flag, str(generated)], cwd=ROOT, check=True)
    manifest = json.loads((generated / "observations" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["split"] == "dev"
    assert sum(case["baseline"] for case in manifest["cases"]) == 3
    config = compose()
    assert env_example()["SRE_OBSERVATIONS_ROOT"] == "/app/observations"
    assert set(config["volumes"]) == {"postgres_data"}
    for name in ("api", "worker"):
        service = config["services"][name]
        assert service["environment"]["SRE_OBSERVATIONS_ROOT"] == "${SRE_OBSERVATIONS_ROOT:-/app/observations}"
        assert service["read_only"] and not service.get("volumes")


def test_image_stages_only_declared_inputs_and_installs_locked_runtime():
    lines = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
    assert "ARG PYTHON_IMAGE=python:3.12-slim" in lines
    assert [line.split()[1] for line in lines if line.startswith("FROM ")] == ["${PYTHON_IMAGE}"] * 3
    assert compose()["services"]["api"]["build"]["args"]["PYTHON_IMAGE"] == "${SRE_PYTHON_IMAGE:-python:3.12-slim}"
    assert "WORKDIR /app" in lines
    assert "COPY migrations/*.sql /app/migrations/" in lines
    assert "RUN uv sync --locked --no-dev --no-install-project" in lines
    assert "COPY src/sre_agent/ /app/src/sre_agent/" in lines
    assert "PYTHONPATH=/app/src" in "\n".join(lines)
    assert json.loads(next(line[4:] for line in lines if line.startswith("CMD "))) == API_COMMAND
    inputs = {
        source
        for line in lines
        if line.startswith("COPY ") and not line.startswith("COPY --from=")
        for source in shlex.split(line)[1:-1]
    }
    assert inputs == {
        "pyproject.toml", "uv.lock", "src/sre_agent/", "migrations/*.sql",
        "scripts/build_dev_snapshots.py", "data/dev/manifest.json", "knowledge/",
        "evaluation/public/run_manifest.json", "evaluation/public/ablation_manifest.json",
        "evaluation/public/run_manifest_v2.json", "evaluation/public/ablation_manifest_v2.json",
    }
    patterns = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "!knowledge/**" in patterns
    for private_input in ("artifacts", ".git", ".env", ".env.local", ".aws", ".venv", "server.pem"):
        assert any(fnmatch.fnmatchcase(private_input, pattern) for pattern in patterns)
