import os
from pathlib import Path
from typing import Literal

from pydantic import Field

from sre_agent.agent.model import PROMPT_VERSION
from sre_agent.domain.models import BudgetConfig, Contract, Text
from sre_agent.tools.snapshots import SnapshotReader


class RunSettings(Contract):
    dataset_snapshot_id: Text
    allowed_services: tuple[Text, ...]
    software_version: Text = "0.1.0"
    knowledge_version: Text | None = None
    knowledge_mode: Literal["off", "keyword", "hybrid"] = "off"
    model_mode: Literal["scripted", "deepseek"] = "scripted"
    model: Text = "scripted-m0"
    prompt_version: Text = PROMPT_VERSION
    strategy: Literal["B1", "B2"] = "B2"
    fixed_target_service: Text = "database"
    budget: BudgetConfig = Field(default_factory=BudgetConfig)


def observations_root() -> Path:
    return Path(os.getenv("SRE_OBSERVATIONS_ROOT", "artifacts/m0/dev-snapshots/observations"))


def database_url() -> str:
    url = os.getenv("SRE_DATABASE_URL", "").strip()
    if not url:
        raise ValueError("SRE_DATABASE_URL is not configured")
    return url


def trusted_settings() -> dict:
    snapshot_id = os.getenv("SRE_SNAPSHOT_ID", "dev-001")
    snapshot = SnapshotReader(observations_root()).cases[snapshot_id]
    mode = os.getenv("SRE_MODEL_MODE", "scripted")
    knowledge_mode = os.getenv("SRE_KNOWLEDGE_MODE", "off")
    default_release = "m2-v1" if knowledge_mode == "hybrid" else "m0-v1"
    knowledge_version = os.getenv("SRE_KNOWLEDGE_VERSION", default_release) if knowledge_mode != "off" else None
    return RunSettings(
        dataset_snapshot_id=snapshot_id,
        allowed_services=sorted(snapshot["allowed_services"]),
        model_mode=mode,
        model=os.getenv("SRE_MODEL", "") if mode == "deepseek" else "scripted-m0",
        strategy=os.getenv("SRE_STRATEGY", "B2"),
        knowledge_mode=knowledge_mode,
        knowledge_version=knowledge_version,
        fixed_target_service=os.getenv("SRE_FIXED_TARGET", "database"),
    ).model_dump(mode="json")
