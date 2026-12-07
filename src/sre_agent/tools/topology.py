from sre_agent.tools.policy import SnapshotQuery


class TopologyQuery(SnapshotQuery):
    """Read independently provided topology; never infer it from labels or missing spans."""
