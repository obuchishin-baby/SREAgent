from decimal import Decimal

import pytest

from sre_agent.evaluation.batch_budget import BatchLedger, BudgetExceeded
from sre_agent.evaluation.campaign_budget import CampaignLedger, reserve_stage_slot


CAMPAIGN = {
    "max_positions": 3,
    "max_total_cost_usd": "0.03",
    "phase_positions": {"G2": 2, "G3": 1},
}


def stage(*slots):
    return {"slots": list(slots), "max_runs": len(slots),
            "max_total_cost_usd": str(Decimal("0.01") * len(slots)), "version": "frozen-v1"}


def test_parent_reservation_survives_interruption_and_unknown_usage(tmp_path):
    path = tmp_path / "campaign.sqlite"
    with CampaignLedger(path, CAMPAIGN) as campaign:
        campaign.register_stage("g2-v1", "G2", stage("a", "b"))
        assert campaign.reserve("g2-v1", "a", "0.01")
        assert campaign.reserve("g2-v1", "b", "0.01")
        campaign.finish("g2-v1", "b", cost=None)

    with CampaignLedger(path, CAMPAIGN) as campaign:
        assert not campaign.reserve("g2-v1", "a", "0.01")
        assert not campaign.reserve("g2-v1", "b", "0.01")
        assert campaign.reserved_or_known_cost() == Decimal("0.02")
        assert campaign.records()["a"]["state"] == "reserved"
        assert campaign.records()["b"]["state"] == "finished"
        campaign.register_stage("g3-v1", "G3", stage("c"))
        assert campaign.reserve("g3-v1", "c", "0.01")
        assert campaign.reserved_or_known_cost() == Decimal("0.03")
        with pytest.raises(ValueError, match="campaign changed"):
            CampaignLedger(path, CAMPAIGN | {"max_total_cost_usd": "0.04"})


def test_stage_fingerprint_and_phase_slots_remain_frozen_across_revisions(tmp_path):
    with CampaignLedger(tmp_path / "campaign.sqlite", CAMPAIGN) as campaign:
        original = stage("a")
        assert campaign.register_stage("g2-v1", "G2", original)
        assert not campaign.register_stage("g2-v1", "G2", original)
        with pytest.raises(ValueError, match="stage manifest changed"):
            campaign.register_stage("g2-v1", "G2", original | {"version": "changed"})
        with pytest.raises(ValueError, match="already declared"):
            campaign.register_stage("g2-v2", "G2", stage("a"))
        campaign.register_stage("g2-v2", "G2", stage("b"))
        with pytest.raises(BudgetExceeded, match="phase position"):
            campaign.register_stage("g2-v3", "G2", stage("c"))
        campaign.register_stage("g3-v1", "G3", stage("c"))


def test_known_cost_releases_only_money_and_overrun_stops_new_positions(tmp_path):
    campaign_spec = CAMPAIGN | {"max_total_cost_usd": "0.025"}
    with CampaignLedger(tmp_path / "campaign.sqlite", campaign_spec) as campaign:
        campaign.register_stage("g2-v1", "G2", stage("a", "b"))
        campaign.register_stage("g3-v1", "G3", stage("c"))
        campaign.reserve("g2-v1", "a", "0.01")
        campaign.reserve("g2-v1", "b", "0.01")
        with pytest.raises(BudgetExceeded, match="campaign cost"):
            campaign.reserve("g3-v1", "c", "0.01")
        campaign.finish("g2-v1", "a", cost="0.002")
        assert campaign.reserve("g3-v1", "c", "0.01")
        assert campaign.reserved_or_known_cost() == Decimal("0.022")
        with pytest.raises(ValueError, match="already finished"):
            campaign.finish("g2-v1", "a", cost="0.003")
    with CampaignLedger(tmp_path / "overrun.sqlite", CAMPAIGN) as campaign:
        campaign.register_stage("g2-v1", "G2", stage("a", "b"))
        campaign.reserve("g2-v1", "a", "0.01")
        campaign.finish("g2-v1", "a", cost="0.04")
        with pytest.raises(BudgetExceeded, match="campaign cost"):
            campaign.reserve("g2-v1", "b", "0.01")


def test_parent_reserves_before_child_and_keeps_cap_if_child_rejects(tmp_path):
    manifest = stage("a") | {"max_total_cost_usd": "0.005"}
    with CampaignLedger(tmp_path / "campaign.sqlite", CAMPAIGN) as campaign:
        campaign.register_stage("g2-v1", "G2", manifest)
        with BatchLedger(tmp_path / "batch.sqlite", manifest) as batch:
            with pytest.raises(BudgetExceeded, match="batch cost"):
                reserve_stage_slot(campaign, batch, "g2-v1", "a", "0.01")
        assert campaign.records()["a"]["state"] == "reserved"
        assert campaign.reserved_or_known_cost() == Decimal("0.01")


def test_restart_reconciles_finished_child_without_dispatching_again(tmp_path):
    manifest = stage("a")
    campaign_path, batch_path = tmp_path / "campaign.sqlite", tmp_path / "batch.sqlite"
    with CampaignLedger(campaign_path, CAMPAIGN) as campaign:
        campaign.register_stage("g2-v1", "G2", manifest)
        with BatchLedger(batch_path, manifest) as batch:
            assert reserve_stage_slot(campaign, batch, "g2-v1", "a", "0.01")
            batch.finish("a", {"status": "completed"}, cost="0.002")
    with CampaignLedger(campaign_path, CAMPAIGN) as campaign:
        with BatchLedger(batch_path, manifest) as batch:
            assert not reserve_stage_slot(campaign, batch, "g2-v1", "a", "0.01")
        assert campaign.records()["a"]["state"] == "finished"
        assert campaign.reserved_or_known_cost() == Decimal("0.002")


@pytest.mark.parametrize("kind", ["local", "external"])
def test_existing_evaluation_entry_points_use_parent_campaign_before_dispatch(tmp_path, monkeypatch, kind):
    from sre_agent.evaluation import lab_pair, ops_batch

    module = lab_pair if kind == "local" else ops_batch
    case = "local-lab-102" if kind == "local" else "external-201"
    method = "B2" if kind == "local" else "B2-coverage"
    slot = f"{case}:{method}:1"
    manifest = {"cases": [case], "methods": [method], "slots": [slot],
                "max_runs": 1, "max_total_cost_usd": "0.108",
                "budget": {"generation_requests": 1},
                "price": {"input_per_million": "0.3", "output_per_million": "1.2"}}
    if kind == "external":
        manifest["alerts"] = {case: "ts-ui-dashboard"}
    calls = []

    def fake_run(*args, **kwargs):
        calls.append(case)
        if kind == "local":
            return {"status": "completed", "model_attempts": [], "events": []}
        return {"status": "completed", "model_attempts": [], "events": [],
                "unknown_usage_attempts": 0, "input_tokens": 0, "output_tokens": 0}

    monkeypatch.setattr(module, "diagnose_case" if kind == "local" else "_run_case", fake_run)
    folder = tmp_path / kind
    folder.mkdir()
    campaign_spec = {"max_positions": 1, "max_total_cost_usd": "0.108",
                     "phase_positions": {"G2": 1}}
    with CampaignLedger(tmp_path / "campaign.sqlite", campaign_spec) as campaign:
        for _ in range(2):
            module.run_batch(manifest, None, folder, object(), campaign=campaign,
                             campaign_stage_id="g2-v1", campaign_phase="G2")
        assert calls == [case]
        assert campaign.records()[slot]["state"] == "finished"
        assert campaign.reserved_or_known_cost() == Decimal(0)
