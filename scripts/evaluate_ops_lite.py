import argparse
import getpass
import json
import os
from pathlib import Path
import subprocess


ROOT=Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--plan",action="store_true")
    parser.add_argument("--live",action="store_true")
    parser.add_argument("--manifest", type=Path, default=ROOT/"evaluation/ops_lite/pilot.json")
    parser.add_argument("--bundle", type=Path, default=ROOT/"artifacts/m2/ops-lite-holdout-v1")
    parser.add_argument("--output", type=Path, default=ROOT/"artifacts/m2/ops-lite-paired-live")
    args=parser.parse_args()
    bundle=args.bundle.resolve()
    results=args.output.resolve()
    common=["docker","compose","-f",str(ROOT/"compose.evaluation.yaml"),"run","--rm","-T",
            "--volume",f"{ROOT/'src/sre_agent'}:/app/src/sre_agent:ro",
            "--volume",f"{args.manifest.resolve()}:/app/ops-plan.json:ro"]
    commands=[common+[role,"python","-m","sre_agent.evaluation.ops_batch",mode]
              for role,mode in (("runner","probe-runner"),("scorer","probe-scorer"),
                                ("runner","run"),("scorer","score"))]
    if args.plan:
        print(json.dumps(commands))
        return 0
    results.mkdir(exist_ok=True)
    env=os.environ|{"SRE_EVAL_OBSERVATIONS":str(bundle/"observations"),
                    "SRE_EVAL_ANSWERS":str(bundle/"answers"),"SRE_EVAL_RESULTS":str(results)}
    safe={k:v for k,v in env.items() if k!="SRE_MODEL_API_KEY"}
    for cmd in commands[:2]:
        subprocess.run(cmd,env=safe,check=True,timeout=180)
    if not args.live:
        return 0
    env.update(SRE_MODEL_PROVIDER="deepseek",SRE_MODEL="deepseek-flash")
    if not env.get("SRE_MODEL_API_KEY"):
        env["SRE_MODEL_API_KEY"]=getpass.getpass("DeepSeek API key (hidden): ").strip()
    if not env["SRE_MODEL_API_KEY"]:
        raise ValueError("model key required")
    run=subprocess.run(commands[2],env=env,timeout=1200)
    scored=subprocess.run(commands[3],env=safe,stdout=subprocess.PIPE,check=True,timeout=180)
    scores=results.with_name(results.name+"-scores")
    scores.mkdir(exist_ok=True)
    (scores/"scores.json").write_bytes(scored.stdout)
    return run.returncode


if __name__=="__main__":
    raise SystemExit(main())
