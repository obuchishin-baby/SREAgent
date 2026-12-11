"""Pinned, reviewed investigation guides; content is advisory data only."""

from hashlib import sha256
import json
from pathlib import Path
import re

from pydantic import ValidationError

from sre_agent.domain.investigation import (
    CapabilityCatalog, GuideBranch, GuideSpec, GuideStep,
)
from sre_agent.domain.models import Contract, RunContext, Text, ToolResult, ToolStatus


class GuideUnavailable(ValueError):
    pass


class GuideLoadQuery(Contract):
    guide_id: Text
    version: Text


class GuideLoadResult(ToolResult):
    source: str = "load_investigation_guide"
    guide: GuideSpec | None = None
    catalog_version: Text | None = None


class GuideCatalog:
    def __init__(self, root: Path, *, max_body_bytes: int = 16_384):
        if max_body_bytes <= 0:
            raise ValueError("guide body limit must be positive")
        self.root = Path(root).resolve()
        self.max_body_bytes = max_body_bytes
        try:
            manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
            self.version = manifest["version"]
            self._entries = {entry["guide_id"]: entry for entry in manifest["guides"]
                           if entry.get("review_status") == "reviewed"}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise GuideUnavailable("catalog_unavailable") from exc

    def _summary(self, entry) -> GuideSpec:
        return GuideSpec(guide_id=entry["guide_id"], version=entry["version"],
            description=entry["description"], source=entry["source"], sha256=entry["sha256"],
            applicable_services=tuple(entry.get("applicable_services", ())),
            required_capabilities=tuple(entry.get("required_capabilities", ())),
            optional_capabilities=tuple(entry.get("optional_capabilities", ())),
            branches=tuple(GuideBranch.model_validate(item) for item in entry.get("branches", ())),
            stop_conditions=tuple(entry.get("stop_conditions", ())))

    def match_reasons(self, scope: RunContext, capabilities: CapabilityCatalog) -> dict[str, str]:
        names = {capability.name for capability in capabilities.capabilities}
        reasons = {}
        for guide_id, entry in self._entries.items():
            if (entry.get("applicable_services")
                    and not scope.allowed_services.intersection(entry["applicable_services"])):
                reasons[guide_id] = "scope_not_applicable"
            elif (entry.get("software_prefixes")
                  and not any(scope.software_version.startswith(prefix)
                              for prefix in entry["software_prefixes"])):
                reasons[guide_id] = "version_not_applicable"
            elif not set(entry.get("required_capabilities", ())) <= names:
                reasons[guide_id] = "capability_unavailable"
        return reasons

    def match(self, scope: RunContext, capabilities: CapabilityCatalog) -> tuple[GuideSpec, ...]:
        rejected = self.match_reasons(scope, capabilities)
        return tuple(self._summary(entry) for guide_id, entry in sorted(self._entries.items())
                     if guide_id not in rejected)

    def load(self, guide_id: str, version: str) -> GuideSpec:
        entry = self._entries.get(guide_id)
        if entry is None:
            raise GuideUnavailable("guide_not_reviewed")
        if version != entry["version"]:
            raise GuideUnavailable("version_mismatch")
        path = (self.root / entry["path"]).resolve()
        if not path.is_relative_to(self.root) or path.suffix.lower() != ".md":
            raise GuideUnavailable("invalid_guide_path")
        try:
            body = path.read_bytes()
        except OSError as exc:
            raise GuideUnavailable("body_unavailable") from exc
        if len(body) > self.max_body_bytes:
            raise GuideUnavailable("body_too_large")
        if sha256(body).hexdigest() != entry["sha256"]:
            raise GuideUnavailable("digest_mismatch")
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise GuideUnavailable("body_not_utf8") from exc
        parsed = re.findall(r"^## step:([a-z0-9_-]+)\s*\n(.*?)(?=^## step:|\Z)",
                            text, flags=re.MULTILINE | re.DOTALL)
        metadata = entry.get("steps", ())
        if not parsed or [step_id for step_id, _ in parsed] != [item["step_id"] for item in metadata]:
            raise GuideUnavailable("invalid_steps")
        try:
            steps = tuple(GuideStep(step_id=step_id, instruction=instruction.strip(),
                required_capabilities=tuple(item.get("required_capabilities", ())),
                optional=item.get("optional", False), completion_rule=item.get("completion_rule", "advisory"))
                for (step_id, instruction), item in zip(parsed, metadata, strict=True))
            guide = self._summary(entry).model_copy(update={"steps": steps})
            if any(branch.next_step_id not in {step.step_id for step in steps}
                   for branch in guide.branches):
                raise GuideUnavailable("invalid_step_reference")
            return guide
        except (ValidationError, ValueError) as exc:
            if isinstance(exc, GuideUnavailable):
                raise
            raise GuideUnavailable("invalid_steps") from exc


def load_investigation_guide(catalog: GuideCatalog, query: GuideLoadQuery) -> GuideLoadResult:
    try:
        guide = catalog.load(query.guide_id, query.version)
    except GuideUnavailable as exc:
        return GuideLoadResult(status=ToolStatus.UNAVAILABLE, error=str(exc),
                               catalog_version=catalog.version)
    return GuideLoadResult(status=ToolStatus.OK, guide=guide,
                           catalog_version=catalog.version)
