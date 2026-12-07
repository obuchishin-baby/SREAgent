import argparse
import getpass
import hashlib
import json
import os
import sys
from pathlib import Path
from subprocess import run


ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description="Verify both evaluation containers, then run and score the fixed batch.")
    bundle = ROOT / "artifacts/m1/public-test-v1"
    parser.add_argument("--localization-pilot", action="store_true", help="One matched B2/B2-ranked case.")
    parser.add_argument("--localization-pilot-v2", action="store_true", help="Revised single-case pilot.")
    parser.add_argument("--localization-holdout", action="store_true", help="Five paired held-out groups, three repeats.")
    parser.add_argument("--evidence-followup", action="store_true", help="One matched B2-ranked/B2-followup comparison.")
    parser.add_argument("--observations", type=Path, default=bundle / "observations")
    parser.add_argument("--answers", type=Path, default=bundle / "answers")
    parser.add_argument("--results", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--revision-v2", action="store_true", help="Use the revised bundled evaluation protocol and its own results directory.")
    parser.add_argument("--knowledge", type=Path, default=ROOT / "knowledge")
    parser.add_argument("--baro", action="store_true", help="Run/resume and score the isolated M1 BARO baseline (no model calls).")
    parser.add_argument("--baro-python", help=argparse.SUPPRESS)
    parser.add_argument("--ablation", action="store_true", help="Run the frozen M2 repeated subset.")
    parser.add_argument("--plan", action="store_true", help="Print the ordered commands without executing them.")
    parser.add_argument("--live", action="store_true", help="Authorize the frozen billable model batch.")
    args = parser.parse_args()
    pilots = (args.localization_pilot, args.localization_pilot_v2, args.localization_holdout, args.evidence_followup)
    if sum(pilots) > 1:
        parser.error("select one localization pilot revision")
    localization = any(pilots)
    if localization:
        if args.manifest or args.ablation or args.revision_v2 or args.baro:
            parser.error("--localization-pilot selects its own manifest and methods")
        if args.evidence_followup:
            manifest_name, name = "evidence_followup.json", "b2-evidence-followup-v1-live"
        elif args.localization_holdout:
            manifest_name, name = "localization_holdout.json", "b2-localization-holdout-live"
        else:
            revision = "_v2" if args.localization_pilot_v2 else ""
            manifest_name = f"localization_pilot{revision}.json"
            name = f"b2-localization-pilot{('-v2' if revision else '')}-live"
        args.manifest = ROOT / "evaluation/public" / manifest_name
        args.results = args.results or ROOT / "artifacts/m2" / name
        desktop = ROOT / "artifacts/m1/public-test-desktop-1203"
        if args.observations == bundle / "observations" and os.access(desktop / "observations/manifest.json", os.R_OK):
            args.observations = desktop / "observations"
        if args.answers == bundle / "answers" and os.access(desktop / "answers/labels.json", os.R_OK):
            args.answers = desktop / "answers"
    if args.baro_python:
        parser.error("a host interpreter is not an isolated baseline; build the BARO image and use --baro")
    if args.ablation and args.baro:
        parser.error("BARO belongs to the full M1 matrix")
    if args.revision_v2 and args.manifest is not None:
        parser.error("--revision-v2 selects a bundled manifest; omit --manifest")
    stem = "ablation_manifest" if args.ablation else "run_manifest"
    name = f"{stem}{'_v2' if args.revision_v2 else ''}.json"
    bundled = args.manifest is None
    if bundled:
        args.manifest = ROOT / "evaluation/public" / name
    if not args.manifest.is_file():
        parser.error("the frozen run manifest must exist before probing")
    manifest_path = f"/app/frozen/{name}" if bundled else "/app/public-run.json"
    manifest_options = ["--manifest", manifest_path, "--manifest-sha256", hashlib.sha256(args.manifest.read_bytes()).hexdigest()]
    if args.results is None:
        name = "m2/public-ablation-results" if args.ablation else "m1/public-test-results"
        if args.revision_v2:
            name += "-v2"
        args.results = ROOT / "artifacts" / name
    args.results = args.results.resolve()
    compose = ["docker", "compose", "-f", str(ROOT / "compose.evaluation.yaml"), "run", "--rm", "-T"]
    knowledge = ["--volume", f"{args.knowledge.resolve()}:/app/knowledge:ro"] if args.ablation else []
    manifest_mount = [] if bundled else ["--volume", f"{args.manifest.resolve()}:{manifest_path}:ro"]
    probes = [compose + ["scorer"], compose + knowledge + manifest_mount + [
        "runner", "python", "-m", "sre_agent.evaluation.isolation", *manifest_options, "runner",
    ]]
    if (args.ablation or args.revision_v2) and args.live:
        probes.append([sys.executable, "-m", "sre_agent.evaluation.b1_preflight",
                       "--observations", str(ROOT / "artifacts/m1/public-dev-observations"),
                       "--manifest", str(args.manifest.resolve())])
    vector = ["--env", "SRE_VECTOR_DATABASE_URL"] if args.ablation else []
    batch = compose + [
        "--name", "sre-public-evaluation-runner", *knowledge, *vector,
        *manifest_mount,
        "runner", "python", "-m", "sre_agent.evaluation.public_batch", *manifest_options, "--live",
    ]
    methods = []
    if args.live:
        methods = ["B1", "B2", "B3-keyword", "B3-hybrid"] if args.ablation else ["B1", "B2"]
    baro = None
    if args.baro:
        methods.append("BARO")
        baro = compose + ["--name", "sre-public-baro", *manifest_mount, "baro", *manifest_options]
    selection_mount = manifest_mount if args.ablation else []
    repeats = ["--case-manifest", manifest_path, "--repeats", "3"] if args.ablation else []
    if localization:
        methods = ["B2", "B2-ranked"] if args.live else []
        if args.evidence_followup and args.live:
            methods = ["B2-ranked", "B2-followup"]
        selection_mount = manifest_mount
        repeats = ["--case-manifest", manifest_path, "--repeats", "3" if args.localization_holdout else "1"]
    scores = [
        compose + selection_mount + ["scorer", "python", "-m", "sre_agent.evaluation.scoring",
                   "--labels", "/eval/answers/labels.json", "--results", f"/eval/results/{method}.jsonl", *repeats]
        for method in methods
    ]
    if localization:
        # Use the existing dependency image with only the current package mounted read-only.
        for command in [*probes, batch, *scores]:
            command[len(compose):len(compose)] = ["--volume", f"{ROOT / 'src/sre_agent'}:/app/src/sre_agent:ro"]
    if args.plan:
        print(json.dumps(probes + ([baro] if baro else []) + ([batch] if args.live else []) + scores))
        return 0
    args.results.mkdir(parents=True, exist_ok=True)
    env = os.environ | {
        "SRE_EVAL_OBSERVATIONS": str(args.observations.resolve(strict=True)),
        "SRE_EVAL_ANSWERS": str(args.answers.resolve(strict=True)),
        "SRE_EVAL_RESULTS": str(args.results),
    }
    probes_env = {key: value for key, value in env.items()
                  if key not in {"SRE_MODEL_API_KEY", "SRE_VECTOR_DATABASE_URL"}}
    for command in probes:
        result = run(command, env=probes_env, timeout=180)
        if result.returncode:
            return result.returncode
    if not args.live and not args.baro:
        return 0
    if localization and args.live:
        env.update(SRE_MODEL_PROVIDER="deepseek", SRE_MODEL="deepseek-flash")
        if not env.get("SRE_MODEL_API_KEY") and sys.stdin.isatty():
            env["SRE_MODEL_API_KEY"] = getpass.getpass("DeepSeek API key (hidden): ").strip()
    if args.live and not env.get("SRE_MODEL_API_KEY"):
        parser.error("set SRE_MODEL_API_KEY for the model container")
    if args.live and args.ablation and not env.get("SRE_VECTOR_DATABASE_URL"):
        parser.error("set SRE_VECTOR_DATABASE_URL for the hybrid method")
    if baro:
        baseline = run(baro, env=probes_env, timeout=600)
        if baseline.returncode:
            return baseline.returncode
    exit_code = run(batch, env=env).returncode if args.live else 0
    score_directory = args.results.with_name(f"{args.results.name}-scores")
    score_directory.mkdir(exist_ok=True)
    for method, command in zip(methods, scores, strict=True):
        score = run(command, env=probes_env, stdout=-1, timeout=120)
        if score.returncode:
            exit_code = exit_code or score.returncode
        else:
            (score_directory / f"{method}.json").write_bytes(score.stdout)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
