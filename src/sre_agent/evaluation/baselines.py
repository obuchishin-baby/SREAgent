import json
from datetime import datetime

from sre_agent.agent.report import ReportPublisher
from sre_agent.agent.strategies import FixedStrategy
from sre_agent.domain.models import Candidate
from sre_agent.storage.evidence import EvidenceLedger
from sre_agent.tools.registry import ToolRegistry

from .labels import canonical_signal


def local_rules(context, reader, target_service):
    if reader.public_multimodal or target_service not in context.allowed_services:
        raise ValueError("local rules require an authorized local database snapshot")
    ledger = EvidenceLedger()
    tools = ToolRegistry(context, reader, ledger=ledger)
    results = tuple(tools.dispatch(check.name, check.arguments) for check in FixedStrategy(target_service).checks(context))
    evidence = tuple(dict.fromkeys(ref for result in results for ref in result.evidence_ids))
    candidates = tuple(Candidate(
        root_cause_entity=target_service, indicator="pool_in_use", mechanism=mechanism,
        granularity="mechanism", status="supported", supporting_evidence_ids=evidence,
    ) for mechanism in ("missing_index", "unreturned_connections"))
    return ReportPublisher(ledger).publish_findings(context, candidates, results, "fixed_local_rules")


def baro_ranks(result, services):
    ranks = result.get("ranks")
    if not isinstance(ranks, list) or not all(isinstance(rank, str) for rank in ranks):
        raise ValueError("BARO returned invalid ranks")
    normalized = []
    for rank in ranks:
        service, separator, signal = rank.strip().lower().partition("_")
        if service in services and separator and signal and signal != "latency-50":
            normalized.append(f"{service}_{canonical_signal(signal)}")
    return tuple(dict.fromkeys(normalized))


def public_baro(root, case, method):
    from pandas import DataFrame

    services = set(case["allowed_services"])
    rows = {}
    with (root / case["case_id"] / "metrics.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            record = json.loads(line)
            if (service := record["entity"]) not in services:
                continue
            signal = record["content"]["signal"]
            if signal == "latency-50":
                continue
            moment = datetime.fromisoformat(record["event_time"]).timestamp()
            row = rows.setdefault(moment, {"time": moment})
            row[f"{service}_{signal}"] = record["content"]["value"]
    start, end = (datetime.fromisoformat(case["window"][k]) for k in ("start", "end"))
    anchor = (start + (end - start) / 2).timestamp()
    return baro_ranks(method(DataFrame([rows[t] for t in sorted(rows)]), inject_time=anchor, dataset="re2-ob"), services)
