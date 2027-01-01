"""Fresh poll/registry evidence, capture lifecycle and cleanup qualification."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import TypeVar

from .client_cleanup import CleanupEngine, Observation, canonical_mac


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

    def mark_empty(self, source: str) -> None:
        """Record a successful empty list when this client has no such API."""
        self._reads[source] = ProtectionRead(())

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


class CleanupPollState:
    """Event-loop owned state; each executor attempt gets its own capture.

    Beginning a poll expires the previous snapshot, but does not break offline
    continuity. An error, pause, control request or unload does both. A late
    executor result cannot publish after invalidation or a newer attempt.
    """

    def __init__(self) -> None:
        self.continuity = 0
        self._active: PollCapture | None = None
        self._published: PollEvidence | None = None

    def invalidate(self) -> None:
        self.continuity += 1
        self._active = None
        self._published = None

    def begin(self) -> PollCapture:
        if self._active is not None:
            self.invalidate()
        self._published = None
        self._active = PollCapture()
        return self._active

    def finish(self, capture: PollCapture) -> bool:
        if capture is not self._active:
            return False
        self._active = None
        evidence = capture.evidence(session_ok=True, qualified=True)
        if not evidence.status_reliable:
            self.invalidate()
            return False
        self._published = evidence
        return True

    def evidence(
        self, *, qualified: bool = False, online_coverage_qualified: bool = False,
        qualified_protections: frozenset[str] = frozenset(),
    ) -> PollEvidence:
        """A structurally valid capture alone is not qualified deletion evidence."""
        if qualified is not True or self._published is None:
            return PollEvidence()
        source = self._published
        return replace(
            source,
            online_coverage_qualified=online_coverage_qualified is True,
            mesh=source.mesh if "mesh" in qualified_protections else ProtectionRead(),
            reservations=source.reservations if "reservations" in qualified_protections else ProtectionRead(),
            blocked=source.blocked if "blocked" in qualified_protections else ProtectionRead(),
        )


PROTECTION_SOURCES = (
    ("mesh", "get_mesh_nodes"),
    ("reservations", "get_ipv4_reservations"),
    ("blocked", "get_blocked_devices"),
)


def read_protection_source(capture, router, source, method, *, strict=False, logger=None):
    """Treat a missing API as an empty list; a failed supported read stays unknown.

    Cleanup must not require Access Control or DHCP reservations on clients that
    never implemented those methods. A transient error on a method that exists
    still fails closed so a reserved or blocked MAC is not deleted blindly.
    """
    getter = getattr(router, method, None)
    if not callable(getter):
        capture.mark_empty(source)
        return ()
    try:
        return capture.read(source, getter)
    except NotImplementedError:
        capture.mark_empty(source)
        return ()
    except Exception:
        if strict:
            raise
        if logger is not None:
            logger.debug("TP-Link cleanup protection read failed: %s", source, exc_info=True)
        return None


def fill_skipped_cleanup_protections(
    router, capture, logger, *, mesh_polled, reservations_polled, blocked_polled,
    support_dhcp_reservations=True,
):
    """Capture protection evidence for sources the ordinary poll did not ask.

    Coordinator payloads stay on the None-means-stop contract. Cleanup still
    needs a fresh protection snapshot, so a skipped source is probed only for
    this capture and is not written back onto the coordinator.
    """
    skipped = (
        ("mesh", "get_mesh_nodes", mesh_polled, True),
        ("reservations", "get_ipv4_reservations", reservations_polled, support_dhcp_reservations),
        ("blocked", "get_blocked_devices", blocked_polled, True),
    )
    for source, method, polled, enabled in skipped:
        if polled:
            continue
        if not enabled:
            # The user turned reservations off, so this source stays unknown.
            continue
        read_protection_source(capture, router, source, method, logger=logger)


def capture_removal_evidence(router, request):
    """Read protections first, then activity, without using any cached payloads.

    The coordinator owns serialization. A failed read or logout cannot produce
    deletion evidence. Semantic source completeness is a separate qualification.
    """
    capture = PollCapture()

    def collect():
        for source, method in PROTECTION_SOURCES:
            read_protection_source(capture, router, source, method, strict=True)
        capture.complete(router.get_status())

    request(router, collect, capture.reset)
    return capture.evidence(session_ok=True, qualified=True)


def summarize_capture(source):
    """Report structurally valid raw data without claiming semantic qualification."""
    if source.status_reliable is not True:
        return {"status": "unavailable"}
    return {
        "status": "unqualified",
        "reported_online": len(source.online),
        "reported_inactive": len(source.offline),
        "reported_local_mac_inactive": sum(int(mac[:2], 16) & 3 == 2 for mac in source.offline),
        "mesh_records": None if source.mesh.macs is None else len(source.mesh.macs),
        "reservation_records": None if source.reservations.macs is None else len(source.reservations.macs),
        "blocked_records": None if source.blocked.macs is None else len(source.blocked.macs),
    }


def setup_router_mac(coordinator, devices, entry_id):
    """Bind the setup identity to the registered router, not ConfigEntry.unique_id."""
    try:
        identifiers = coordinator.device_info_kwargs["identifiers"]
        matches = [value for kind, value in identifiers if kind == "tplink_router"]
        if len(matches) != 1:
            return None
        mac = canonical_mac(matches[0])
        if mac != canonical_mac(coordinator.status.lan_macaddr):
            return None
        if mac == "00:00:00:00:00:00" or int(mac[:2], 16) & 1:
            return None
        registered = devices.async_get_devices(identifiers=identifiers, config_entry_id=entry_id)
        if len(registered) != 1 or registered[0].config_entry_id != entry_id:
            return None
        if {canonical_mac(value) for kind, value in registered[0].connections if kind == "mac"} != {mac}:
            return None
        return mac
    except (AttributeError, TypeError, ValueError, KeyError):
        return None


def summarize_registry_comparison(source, registry, entry_id):
    """Compare MAC identities, not tracker states; missing is NOT confirmed offline."""
    unavailable = {"status": "unavailable"}
    if not source.status_reliable or registry.complete is not True or registry.entry_id != entry_id:
        return unavailable
    try:
        router = canonical_mac(source.router_mac)
        if canonical_mac(registry.router_mac) != router:
            return unavailable
        online = {canonical_mac(mac) for mac in source.online}
        inactive = {canonical_mac(mac) for mac in source.offline}
        if online & inactive or len(online) + len(inactive) != len(source.online) + len(source.offline):
            return unavailable
        known = {}
        devices = set()
        for client in registry.clients:
            mac = canonical_mac(client.mac)
            if mac in known or client.device_id in devices or not client.device_id:
                return unavailable
            if mac == "00:00:00:00:00:00" or int(mac[:2], 16) & 1:
                return unavailable
            known[mac] = client
            devices.add(client.device_id)
        if router not in known:
            return unavailable
        protected = {router}
        unknown_sources = 0
        for read in (source.mesh, source.reservations, source.blocked):
            if read.macs is None:
                unknown_sources += 1
            else:
                protected.update(canonical_mac(mac) for mac in read.macs)
        clients = {mac for mac, client in known.items() if mac != router and client.restored_mesh is not True
                   and any(entity.startswith("device_tracker.") for entity in client.entity_ids)}
        local = {mac for mac in clients if int(mac[:2], 16) & 3 == 2}
        missing = local - online - inactive
        vetoed = {mac for mac in missing if mac in protected or known[mac].protection_reason() not in
                  (None, "registry_safety_unknown")}
    except (AttributeError, TypeError, ValueError):
        return unavailable
    return {
        "status": "unqualified",
        "known_client_devices": len(clients),
        "known_local_mac_clients": len(local),
        "known_local_mac_online": len(local & online),
        "known_local_mac_inactive": len(local & inactive),
        "known_local_mac_missing": len(missing),
        "missing_local_mac_protected": len(vetoed),
        "missing_local_mac_without_observed_veto": len(missing - vetoed),
        "unknown_protection_sources": unknown_sources,
    }


class FieldSimulation:
    """Independent, memory-only what-if calculation; never grants deletion authority."""

    def __init__(self, options, max_gap_seconds):
        self._engine = CleanupEngine(
            replace(options, simulation=True, rule2=False), max_gap_seconds=max_gap_seconds,
        )

    def invalidate(self):
        self._engine.invalidate()

    def observe(self, source, registry, entry_id, now):
        comparison = summarize_registry_comparison(source, registry, entry_id)
        if comparison["status"] != "unqualified" or comparison["unknown_protection_sources"]:
            self.invalidate()
            return {"status": "unavailable"}
        # Only simulate absent-as-offline and absence of an observed customization/reference veto.
        # Unknown ownership, client type or mesh identity remain unknown. No production state is modified.
        clients = tuple(replace(client, customized=False if client.customized is None else client.customized,
                                referenced=False if client.referenced is None else client.referenced)
                        for client in registry.clients
                        if any(e.startswith("device_tracker.") for e in client.entity_ids))
        evidence = build_observation(replace(source, online_coverage_qualified=True),
                                     replace(registry, clients=clients), entry_id=entry_id)
        observation = evidence.observation
        if observation.reliable and not source.online:
            observation = replace(observation, coverage_complete=False)
        evaluation = self._engine.observe(observation, now=now)
        if evaluation.status != "ok":
            return {"status": "unavailable"}
        if observation.coverage_complete is not True:
            elapsed = self._engine.snapshot()["offline_seconds"]
            return {
                "status": "indicative",
                "candidates": 0,
                "waiting": sum(seconds > 0 for seconds in elapsed.values()),
                "longest_seconds": int(max(elapsed.values(), default=0)),
            }
        return {
            "status": "indicative",
            "candidates": sum(d.candidate for d in evaluation.decisions),
            "waiting": sum(d.reason == "threshold_not_exceeded" for d in evaluation.decisions),
            "longest_seconds": int(max((d.offline_seconds for d in evaluation.decisions if
                                        d.candidate or d.reason == "threshold_not_exceeded"), default=0)),
        }


RAW_PROTECTIONS = frozenset({"mesh", "reservations", "blocked"})


def rollout_evidence(source, registry, entry_id, *, positive_only=False):
    """Use only structurally valid, fresh observations; never waive unknown registry checks.

    Absence-as-offline is an explicitly accepted operational assumption, not a
    proven exhaustive online list. Positive-only mode maintains prior exclusions
    independently of that acceptance, without authorizing any cleanup decision.
    """
    invalid = CleanupEvidence(Observation())
    comparison = summarize_registry_comparison(source, registry, entry_id)
    if (comparison["status"] != "unqualified"
            or (not positive_only and comparison["unknown_protection_sources"])):
        return invalid
    clients = tuple(replace(client, client_only=False)
                    if not any(entity.startswith("device_tracker.") for entity in client.entity_ids)
                    else client for client in registry.clients)
    evidence = build_observation(replace(source, online_coverage_qualified=not positive_only),
                                 replace(registry, clients=clients), entry_id=entry_id)
    if (not evidence.observation.reliable
            or (not positive_only and not evidence.observation.protection_complete)):
        return invalid
    if not source.online:
        # Firmware that lists only active clients can report nobody online.
        # Keep the poll continuous, but do not treat absence as confirmed offline.
        evidence = replace(
            evidence,
            observation=replace(evidence.observation, coverage_complete=False),
        )
    if positive_only:
        evidence = replace(evidence, observation=replace(evidence.observation, known=(), offline=(), uncertain=()))
    return evidence
