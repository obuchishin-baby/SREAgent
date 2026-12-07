from pathlib import Path
from subprocess import run
from sys import executable


ROOT = Path(__file__).resolve().parents[2]


def test_formal_entry_without_live_only_runs_the_two_mount_probes(tmp_path):
    command = [executable, str(ROOT / "scripts/evaluate_public.py"), "--plan",
               "--observations", str(tmp_path / "obs"), "--answers", str(tmp_path / "ans"),
               "--results", str(tmp_path / "result")]
    result = run(command, cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    import json
    steps = json.loads(result.stdout)
    assert [step[-1] for step in steps] == ["scorer", "runner"]
    assert not any(arg.endswith(":/app/public-run.json:ro") for arg in steps[0])
    assert "--volume" not in steps[1]
    assert steps[1][steps[1].index("--manifest") + 1] == "/app/frozen/run_manifest.json"
    assert len(steps[1][steps[1].index("--manifest-sha256") + 1]) == 64
    live = run(command + ["--live"], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert live.returncode == 0, live.stderr
    steps = json.loads(live.stdout)
    assert steps[:2][-1][-1] == "runner" and steps[2][-1] == "--live"
    assert steps[3][-1].endswith("/B1.jsonl") and steps[4][-1].endswith("/B2.jsonl")


def test_custom_manifest_is_still_bound_read_only_for_probe_and_live(tmp_path):
    import json

    manifest = tmp_path / "custom.json"
    manifest.write_text("{}")
    result = run([executable, str(ROOT / "scripts/evaluate_public.py"), "--manifest", str(manifest), "--plan", "--live"],
                 cwd=ROOT, check=True, capture_output=True, text=True, timeout=15)
    scorer, probe, batch, *_ = json.loads(result.stdout)
    mount = f"{manifest}:/app/public-run.json:ro"
    assert mount in probe and mount in batch and mount not in scorer


def test_ablation_plan_mounts_pinned_knowledge_only_in_runner_and_scores_three_repeats():
    result = run([executable, str(ROOT / "scripts/evaluate_public.py"), "--plan", "--ablation", "--live"],
                 cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    import json
    commands = json.loads(result.stdout)
    assert len(commands) == 8
    assert any(arg.endswith(":/app/knowledge:ro") for arg in commands[1])
    assert not any(arg.endswith(":/app/knowledge:ro") for arg in commands[0])
    assert "sre_agent.evaluation.b1_preflight" in commands[2]
    assert "SRE_VECTOR_DATABASE_URL" in commands[3]
    assert all(command[-2:] == ["--repeats", "3"] for command in commands[4:])


def test_failed_dev_dispatch_gate_stops_m2_before_billable_batch(monkeypatch, tmp_path):
    import runpy
    import sys
    from types import SimpleNamespace

    entry = runpy.run_path(str(ROOT / "scripts/evaluate_public.py"))["main"]
    calls = []

    def simulate(command, **options):
        calls.append(command)
        assert "--live" not in command
        assert "SRE_MODEL_API_KEY" not in options["env"] and "SRE_VECTOR_DATABASE_URL" not in options["env"]
        return SimpleNamespace(returncode=int("sre_agent.evaluation.b1_preflight" in command))

    monkeypatch.setitem(entry.__globals__, "run", simulate)
    monkeypatch.setenv("SRE_MODEL_API_KEY", "unused")
    monkeypatch.setenv("SRE_VECTOR_DATABASE_URL", "unused")
    monkeypatch.setattr(sys, "argv", ["evaluate_public", "--ablation", "--live", "--observations", str(tmp_path),
                                     "--answers", str(tmp_path), "--results", str(tmp_path / "results")])
    assert entry() == 1
    assert "sre_agent.evaluation.b1_preflight" in calls[-1]


def test_baro_plan_without_live_is_isolated_and_only_scores_the_baseline():
    import json

    command = [executable, str(ROOT / "scripts/evaluate_public.py"), "--plan", "--baro"]
    plan = json.loads(run(command, cwd=ROOT, check=True, capture_output=True, text=True, timeout=15).stdout)
    assert len(plan) == 4 and all(step[:2] == ["docker", "compose"] for step in plan)
    assert "baro" in plan[2] and "--manifest-sha256" in plan[2]
    assert all("--live" not in step and "--env" not in step for step in plan)
    assert "scorer" in plan[3] and plan[3][-1] == "/eval/results/BARO.jsonl"
    live = json.loads(run(command + ["--live"], check=True, capture_output=True, text=True, timeout=15).stdout)
    assert live[:3] == plan[:3] and live[3][-1] == "--live" and live[-1] == plan[-1]


def test_baro_rejects_host_interpreters_and_m2_selection():
    command = [executable, str(ROOT / "scripts/evaluate_public.py"), "--plan"]
    for args, message in ((["--baro-python", executable], "host interpreter"), (["--baro", "--ablation"], "M1 matrix")):
        result = run(command + args, cwd=ROOT, capture_output=True, text=True, timeout=15)
        assert result.returncode != 0 and message in result.stderr


def test_revision_uses_bundled_v2_manifest_and_checks_b1_before_live():
    import json

    result = run([executable, str(ROOT / "scripts/evaluate_public.py"), "--revision-v2", "--plan", "--live"],
                 cwd=ROOT, check=True, capture_output=True, text=True, timeout=15)
    _, runner, development, batch, *_ = json.loads(result.stdout)
    assert "/app/frozen/run_manifest_v2.json" in runner and "/app/frozen/run_manifest_v2.json" in batch
    assert "--volume" not in runner and "sre_agent.evaluation.b1_preflight" in development
