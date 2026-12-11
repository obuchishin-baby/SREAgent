import argparse
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from time import monotonic

from sre_agent.agent.model import DeepSeekConfig,DeepSeekModel
from sre_agent.domain.models import BudgetConfig,SourceRecord
from sre_agent.tools.snapshots import SnapshotReader
from .batch_budget import BatchLedger,Price
from .campaign_budget import reserve_stage_slot
from .public_batch import _run_case,_write_results
from .ops_lite import score_saved_run


def hashes(root):
    files={}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError("symlink in frozen bundle")
        if path.is_file():
            files[path.relative_to(root).as_posix()]=hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def probe(role,manifest,root=Path("/eval")):
    expected={"observations","results"} if role=="runner" else {"answers","results"}
    if {p.name for p in root.iterdir()}!=expected:
        raise ValueError("unexpected evaluation mounts")
    for name in expected:
        readonly=bool(os.statvfs(root/name).f_flag & os.ST_RDONLY)
        if readonly!=(role=="scorer" or name=="observations"):
            raise ValueError("incorrect mount permissions")
    dataset="observations" if role=="runner" else "answers"
    if hashes(root/dataset)!=manifest[dataset+"_files"]:
        raise ValueError("frozen input mismatch")
    if role=="scorer" and "SRE_MODEL_API_KEY" in os.environ:
        raise ValueError("credential visible in scorer")
    return {"role":role,"frozen_inputs_match":True}


def run_batch(manifest,reader,directory,model,*,campaign=None,campaign_stage_id=None,campaign_phase=None):
    if (campaign is None)!=(campaign_stage_id is None) or (campaign is None and campaign_phase is not None) or (campaign is not None and campaign_phase is None):
        raise ValueError("campaign, stage ID and phase must be supplied together")
    budget=BudgetConfig.model_validate(manifest["budget"])
    price=Price(**manifest["price"])
    slots={f"{cid}:{method}:1":(cid,method,1) for cid in manifest["cases"] for method in manifest["methods"]}
    if list(slots)!=manifest["slots"]:
        raise ValueError("slots differ from manifest")
    reserve=price.upper_bound(budget.input_tokens,budget.output_tokens,budget.generation_requests)
    if campaign is not None:
        campaign.register_stage(campaign_stage_id,campaign_phase,manifest)
    with BatchLedger(directory/"batch.sqlite",manifest) as ledger:
        for slot,(cid,method,_) in slots.items():
            admitted=(ledger.reserve(slot,reserve) if campaign is None else
                      reserve_stage_slot(campaign,ledger,campaign_stage_id,slot,reserve))
            if not admitted:
                continue
            started=monotonic()
            try:
                settings=manifest|{"alert_service":manifest["alerts"][cid]}
                row=_run_case(settings,reader,model,budget,cid,slot,
                              {"strategy":method,"knowledge_mode":"off","knowledge_version":None,
                               "evidence_review":manifest.get("evidence_review",False)},None)
                cost=None if row["unknown_usage_attempts"] else price.upper_bound(row["input_tokens"],row["output_tokens"])
            except Exception as error:
                row={"status":"failed","failure":type(error).__name__}
                cost=None
            row.update(elapsed_seconds=monotonic()-started,cost_usd=None,
                       estimated_cost_upper_usd=float(cost) if cost is not None else None)
            ledger.finish(slot,row,cost=cost)
            if campaign is not None:
                campaign.finish(campaign_stage_id,slot,cost=cost)
        rows=ledger.records()
        _write_results(directory,slots,rows,manifest["methods"])
        return {"finished":len(rows),"expected":len(slots),
                "failed":sum(r["status"]=="failed" for r in rows.values()),
                "reserved_or_estimated_usd":str(ledger.reserved_or_known_cost())}


def score(manifest,root):
    output={}
    for method in manifest["methods"]:
        rows=[json.loads(line) for line in (root/"results"/f"{method}.jsonl").read_bytes().splitlines()]
        by_case={r["case_id"]:r for r in rows}
        if len(by_case)!=len(rows) or set(by_case)!=set(manifest["cases"]):
            raise ValueError("missing or duplicate run")
        scored=[]
        for cid in manifest["cases"]:
            answer=json.loads((root/"answers"/f"{cid}.json").read_bytes())
            traces=[SourceRecord.model_validate_json(line).model_dump(mode="json") for line in
                    (root/"answers/traces"/f"{cid}.jsonl").read_bytes().splitlines()]
            scored.append({"case_id":cid,**score_saved_run(answer,by_case[cid],traces,
                          publication=manifest.get("scoring_version") == "ops-publication-v2")})
        output[method]=scored
    return output


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("mode",choices=("probe-runner","probe-scorer","run","score"))
    args=parser.parse_args()
    frozen=Path("/app/ops-plan.json")
    if not os.statvfs(frozen).f_flag & os.ST_RDONLY:
        raise ValueError("manifest must be read-only")
    manifest=json.loads(frozen.read_bytes())
    root=Path("/eval")
    role="runner" if args.mode in ("probe-runner","run") else "scorer"
    boundary=probe(role,manifest,root)
    if args.mode.startswith("probe"):
        result=boundary
    elif args.mode=="run":
        config=replace(DeepSeekConfig.from_env(),propagation=True)
        result=run_batch(manifest,SnapshotReader(root/"observations"),root/"results",DeepSeekModel(config))
    else:
        result=score(manifest,root)
    print(json.dumps(result,indent=2))


if __name__=="__main__":
    main()
