import importlib.util
import subprocess
import sys
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_package_is_importable_from_src_layout():
    package = importlib.util.find_spec("sre_agent")
    assert package is not None, "sre_agent is not discoverable"
    assert Path(package.origin).parent == ROOT / "src" / "sre_agent"


def test_lock_contains_project_and_core_dependencies():
    lock = ROOT / "uv.lock"
    assert lock.is_file(), "dependency lock is missing"
    packages = tomllib.loads(lock.read_text(encoding="utf-8"))["package"]
    by_name = {package["name"]: package for package in packages}
    assert {"sre-on-call-agent", "fastapi", "pydantic", "psycopg", "psycopg-binary", "pytest"} <= by_name.keys()
    assert by_name["sre-on-call-agent"]["source"] == {"editable": "."}


def test_external_test_markers_are_registered_and_opt_in(tmp_path):
    probe = tmp_path / "test_markers.py"
    probe.write_text(
        "import pytest\n"
        "def test_local(): pass\n"
        "@pytest.mark.integration\ndef test_database(): pass\n"
        "@pytest.mark.live\ndef test_model(): pass\n",
        encoding="utf-8",
    )
    config = ROOT / "pyproject.toml"
    assert config.is_file(), "pytest configuration is missing"
    command = [sys.executable, "-m", "pytest", "-c", str(config), "--collect-only", "-q", str(probe)]
    for selection, expected in [
        ([], "test_local"),
        (["-m", "integration"], "test_database"),
        (["-m", "live"], "test_model"),
    ]:
        result = subprocess.run(command + selection, cwd=ROOT, capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
        assert [line.rsplit("::", 1)[1] for line in result.stdout.splitlines() if "::" in line] == [expected]
