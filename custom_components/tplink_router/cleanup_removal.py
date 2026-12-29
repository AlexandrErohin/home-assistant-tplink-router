"""Shared, read-only preflight for future registry mutation."""
from dataclasses import dataclass

from .client_cleanup import CleanupEngine, Decision
from .cleanup_observation import CleanupEvidence
from .mac_identity import canonical_mac


@dataclass(frozen=True)
class RemovalPlan:
    entry_id: str
    mac: str
    device_id: str
    entity_ids: tuple[str, ...]


def prepare_removal(
    decision: Decision, engine: CleanupEngine, before: CleanupEvidence, fresh: CleanupEvidence,
    *, entry_id: str,
) -> RemovalPlan | None:
    """Reject simulation, stale identity and incomplete or changed safety evidence.

    The caller must take both snapshots in its serialized cleanup transaction.
    A plan is not permission to mutate; persistence and HA lifecycle checks remain
    the responsibility of the executor. R2 cannot produce plans yet.
    """
    if not entry_id or before.entry_id != entry_id or fresh.entry_id != entry_id:
        return None
    if decision.rule != "R1" or not engine.is_current_live_candidate(decision):
        return None
    for evidence in (before, fresh):
        obs = evidence.observation
        if obs.reliable is not True or obs.protection_complete is not True or obs.protected is None:
            return None
        if decision.mac not in obs.known or decision.mac not in obs.offline:
            return None
        if decision.mac in obs.online or decision.mac in obs.protected or decision.mac in obs.uncertain:
            return None
    old = [client for client in before.clients if canonical_mac(client.mac) == decision.mac]
    new = [client for client in fresh.clients if canonical_mac(client.mac) == decision.mac]
    if len(old) != 1 or len(new) != 1 or old[0] != new[0] or new[0].protection_reason() is not None:
        return None
    client = new[0]
    return RemovalPlan(entry_id, decision.mac, client.device_id, tuple(sorted(client.entity_ids)))
