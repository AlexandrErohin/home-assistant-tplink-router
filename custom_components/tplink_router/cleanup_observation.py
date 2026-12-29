"""Translate fresh polling and registry evidence without granting removal authority."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import TypeVar

from .client_cleanup import Observation
from .mac_identity import canonical_mac


@dataclass(frozen=True)
class ProtectionRead:
    """None is unknown; an empty tuple is a successful, qualified empty read."""

    macs: tuple[str, ...] | None = None

    @classmethod
    def from_rows(cls, rows: Iterable[object] | None) -> ProtectionRead:
        if not isinstance(rows, (list, tuple)):
            return cls()
        try:
            return cls(tuple(sorted({_identity(row.macaddr) for row in rows})))
        except (AttributeError, TypeError, ValueError):
            return cls()


def _identity(raw: str) -> str:
    mac = canonical_mac(raw)
    if mac == "00:00:00:00:00:00" or int(mac[:2], 16) & 1:
        raise ValueError("Not a unicast client identity")
    return mac


@dataclass(frozen=True)
class PollEvidence:
    """Only data from this completed poll, never optional cached values."""

    router_mac: str | None = None
    online: tuple[str, ...] = ()
    offline: tuple[str, ...] = ()
    status_reliable: bool = False
    mesh: ProtectionRead = ProtectionRead()
    reservations: ProtectionRead = ProtectionRead()
    blocked: ProtectionRead = ProtectionRead()
    online_coverage_qualified: bool = False

    @classmethod
    def from_status(
        cls, status: object, *, qualified: bool,
        mesh: ProtectionRead = ProtectionRead(), reservations: ProtectionRead = ProtectionRead(),
        blocked: ProtectionRead = ProtectionRead(), online_coverage_qualified: bool = False,
    ) -> PollEvidence:
        """Missing rows require separately qualified coverage of online clients."""
        if qualified is not True:
            return cls()
        try:
            router = _identity(status.lan_macaddr)
            if not isinstance(status.devices, (list, tuple)):
                return cls()
            states = {}
            for row in status.devices:
                mac = _identity(row.macaddr)
                if type(row.active) is not bool or mac in states:
                    return cls()
                states[mac] = row.active
        except (AttributeError, TypeError, ValueError):
            return cls()
        return cls(
            router, tuple(sorted(mac for mac, active in states.items() if active)),
            tuple(sorted(mac for mac, active in states.items() if not active)),
            True, mesh, reservations, blocked, online_coverage_qualified is True,
        )


_T = TypeVar("_T")


class PollCapture:
    """Capture the original optional reads without changing their fallback behavior."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._reads = {name: ProtectionRead() for name in ("mesh", "reservations", "blocked")}
        self._completed: PollEvidence | None = None

    def read(self, source: str, getter: Callable[[], _T]) -> _T:
        self._reads[source] = ProtectionRead()
        rows = getter()
        self._reads[source] = ProtectionRead.from_rows(rows)
        return rows

    def complete(self, status: object) -> None:
        self._completed = PollEvidence.from_status(status, qualified=True, **self._reads)

    def evidence(
        self, *, session_ok: bool, qualified: bool, online_coverage_qualified: bool = False,
    ) -> PollEvidence:
        if session_ok is not True or qualified is not True or self._completed is None:
            return PollEvidence()
        return replace(self._completed, online_coverage_qualified=online_coverage_qualified is True)


@dataclass(frozen=True)
class RegistryClient:
    """Entry-scoped registry facts; None means the check was not established."""

    mac: str
    device_id: str
    owned_by_entry: bool | None = None
    client_only: bool | None = None
    restored_mesh: bool | None = None
    customized: bool | None = None
    referenced: bool | None = None
    entity_ids: tuple[str, ...] = ()

    def protection_reason(self) -> str | None:
        checks = (
            (self.owned_by_entry, False, "shared_or_foreign_device"),
            (self.client_only, False, "non_client_entities"),
            (self.restored_mesh, True, "restored_mesh"),
            (self.customized, True, "customized"),
            (self.referenced, True, "referenced"),
        )
        for value, veto, reason in checks:
            if value is veto:
                return reason
        if any(type(value) is not bool for value, _, _ in checks):
            return "registry_safety_unknown"
        if not self.entity_ids or len(set(self.entity_ids)) != len(self.entity_ids):
            return "registry_safety_unknown"
        if any(not isinstance(entity, str) or not entity for entity in self.entity_ids):
            return "registry_safety_unknown"
        return None


@dataclass(frozen=True)
class RegistryEvidence:
    entry_id: str
    clients: tuple[RegistryClient, ...] = ()
    complete: bool = False
    router_mac: str | None = None


@dataclass(frozen=True)
class CleanupEvidence:
    observation: Observation
    reasons: tuple[tuple[str, str], ...] = ()
    clients: tuple[RegistryClient, ...] = ()
    entry_id: str = ""


def build_observation(poll: PollEvidence, registry: RegistryEvidence, *, entry_id: str) -> CleanupEvidence:
    """Keep confirmed protections separate from missing evidence and ordinary online status."""
    invalid = CleanupEvidence(Observation())
    if not entry_id or registry.entry_id != entry_id or registry.complete is not True:
        return invalid
    if poll.status_reliable is not True:
        return invalid
    try:
        router = _identity(poll.router_mac)
        if _identity(registry.router_mac) != router:
            return invalid
        online = tuple(_identity(mac) for mac in poll.online)
        offline = tuple(_identity(mac) for mac in poll.offline)
        if len(set(online + offline)) != len(online + offline):
            return invalid
        known = {}
        devices = set()
        entities = set()
        for client in registry.clients:
            mac = _identity(client.mac)
            if not isinstance(client.device_id, str) or not client.device_id:
                return invalid
            if mac in known or client.device_id in devices or entities.intersection(client.entity_ids):
                return invalid
            known[mac] = client
            devices.add(client.device_id)
            entities.update(client.entity_ids)
        if poll.online_coverage_qualified is True:
            offline = tuple(sorted(set(offline) | (set(known) - set(online))))
        reasons = {router: "router"}
        complete = True
        for source, read in (("mesh", poll.mesh), ("reservation", poll.reservations), ("blocked", poll.blocked)):
            if read.macs is None:
                complete = False
            else:
                for mac in read.macs:
                    reasons.setdefault(_identity(mac), source)
        uncertain = set()
        for mac, client in known.items():
            reason = client.protection_reason()
            if reason == "registry_safety_unknown":
                uncertain.add(mac)
            elif reason is not None:
                reasons.setdefault(mac, reason)
        observation = Observation(
            known=tuple(sorted(known)), online=online, offline=offline,
            protected=tuple(sorted(reasons)), reliable=True, protection_complete=complete,
            uncertain=tuple(sorted(uncertain)),
        )
    except (AttributeError, TypeError, ValueError):
        return invalid
    return CleanupEvidence(observation, tuple(sorted(reasons.items())), tuple(known.values()), entry_id)
