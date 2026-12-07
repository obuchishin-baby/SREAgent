from dataclasses import dataclass

from sre_agent.domain.models import RunContext
from sre_agent.domain.ports import ToolAction


@dataclass(frozen=True)
class FixedStrategy:
    target_service: str
    public: bool = False

    def checks(self, context: RunContext) -> tuple[ToolAction, ...]:
        shared = {
            "service": self.target_service,
            "window_start": context.request.window_start.isoformat(),
            "window_end": context.request.window_end.isoformat(),
        }
        if self.public:
            return (
                ToolAction(name="get_topology", arguments=shared),
                ToolAction(name="query_metrics", arguments={**shared, "signal": "latency-90"}),
                *(ToolAction(name=name, arguments={**shared, "service": service})
                  for service in sorted(context.allowed_services) for name in ("search_logs", "query_traces")),
            )
        return (
            ToolAction(name="query_metrics", arguments={**shared, "signal": "pool_in_use"}),
            ToolAction(name="query_metrics", arguments={**shared, "signal": "query_latency_ms"}),
            ToolAction(name="get_db_diagnostics", arguments=shared),
            ToolAction(name="search_logs", arguments=shared),
        )


@dataclass(frozen=True)
class DynamicStrategy:
    initial_check: ToolAction | None = None
    followup: bool = False
    dependencies: bool = False
    coverage: bool = False
