"""Decision-only client cleanup, MAC identity and per-entry persistence."""
from __future__ import annotations

from dataclasses import dataclass, replace
from math import isfinite
from typing import Iterable, Protocol
import re


_MAC_HEX_RE = re.compile(r"^[0-9A-Fa-f]{12}$")


def canonical_mac(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Invalid MAC address type")
    cleaned = value.strip().replace("-", "").replace(":", "").replace(".", "")
    if not _MAC_HEX_RE.fullmatch(cleaned):
        raise ValueError("Invalid MAC address")
    cleaned = cleaned.lower()
    return ":".join(cleaned[i:i + 2] for i in range(0, 12, 2))


DEFAULT_OFFLINE_SECONDS = 24 * 60 * 60


def _seconds(value: object) -> float:
    if type(value) not in (int, float) or not isfinite(value) or value < 0:
        raise ValueError("Invalid cleanup duration")
    return float(value)


def _macs(values: Iterable[str]) -> set[str]:
    if isinstance(values, (str, bytes, dict)):
        raise ValueError("Invalid MAC collection")
    result = set()
    for value in values:
        mac = canonical_mac(value)
        if mac in result:
            raise ValueError("Ambiguous MAC collection")
        result.add(mac)
    return result


def _local_unicast(mac: str) -> bool:
    return int(mac[:2], 16) & 3 == 2


@dataclass(frozen=True)
class CleanupOptions:
    rule1: bool = False
    rule2: bool = False
    simulation: bool = True
    offline_seconds: float = DEFAULT_OFFLINE_SECONDS
    rediscovery_allowed: bool = True

    def __post_init__(self) -> None:
        flags = (self.rule1, self.rule2, self.simulation, self.rediscovery_allowed)
        if any(type(value) is not bool for value in flags):
            raise ValueError("Invalid cleanup flags")
        if not _seconds(self.offline_seconds):
            raise ValueError("Offline threshold must be positive")


@dataclass(frozen=True)
class Observation:
    """Explicit, qualified evidence; missing clients are never inferred offline here.

    Known clients are verified registry identities for this entry. The adapter
    must deduplicate identical records or reject ambiguous identities, and supply
    fresh protection data (None means unknown), including registry protections.
    Protected means independently protected (router, mesh, reservation, blocked,
    registry safety), not merely online: online already vetoes deletion separately.
    """
    known: Iterable[str] = ()
    online: Iterable[str] = ()
    offline: Iterable[str] = ()
    protected: Iterable[str] | None = None
    reliable: bool = False
    protection_complete: bool = True
    uncertain: Iterable[str] = ()
    # False keeps poll continuity without treating absence as confirmed offline.
    coverage_complete: bool = True


@dataclass(frozen=True)
class Decision:
    mac: str
    reason: str
    offline_seconds: float
    simulation: bool
    rule: str = "R1"

    @property
    def candidate(self) -> bool:
        return self.reason == "threshold_exceeded"

    @property
    def live_candidate(self) -> bool:
        return self.candidate and not self.simulation


@dataclass(frozen=True)
class Evaluation:
    status: str
    rule2_status: str
    decisions: tuple[Decision, ...] = ()


@dataclass(frozen=True)
class CleanupDiagnostics:
    cleaned_clients: int
    excluded_clients: int
    excluded_online_clients: int | None


class CleanupEngine:
    """One instance per config entry; caller serializes poll/save/removal.

    Monotonic time is process-local. Any lost continuity restarts the interval,
    including reload/restart; confirmed exclusions persist independently of rules.
    Decisions are proposals, not registry removal authorizations.
    """

    def __init__(self, options: CleanupOptions, *, max_gap_seconds: float, state: dict | None = None):
        self.options = options
        self.max_gap_seconds = _seconds(max_gap_seconds)
        if not self.max_gap_seconds:
            raise ValueError("Maximum observation gap must be positive")
        self._elapsed: dict[str, float] = {}
        self._suppressed: set[str] = set()
        self._cleaned: set[str] = set()
        if state is not None:
            self._restore(state)
        if not options.rule1:
            self._elapsed.clear()
        self._last_at: float | None = None
        self._decisions: tuple[Decision, ...] = ()
        self._last_online: set[str] | None = None

    def _restore(self, state: dict) -> None:
        if not isinstance(state, dict) or set(state) not in (
            {"offline_seconds", "suppressed"}, {"offline_seconds", "suppressed", "cleaned"}
        ):
            raise ValueError("Invalid cleanup state")
        elapsed, suppressed = state["offline_seconds"], state["suppressed"]
        if not isinstance(elapsed, dict) or not isinstance(suppressed, list):
            raise ValueError("Invalid cleanup state")
        for raw, seconds in elapsed.items():
            mac = canonical_mac(raw)
            if mac != raw or not _local_unicast(mac):
                raise ValueError("Invalid persisted client identity")
            self._elapsed[mac] = _seconds(seconds)
        self._suppressed = _macs(suppressed)
        if any(canonical_mac(raw) != raw or not _local_unicast(raw) for raw in suppressed):
            raise ValueError("Invalid persisted suppression")

        # Legacy development state did not retain the history of rediscovered clients.
        cleaned = state.get("cleaned", suppressed)
        if not isinstance(cleaned, list):
            raise ValueError("Invalid persisted cleanup history")
        self._cleaned = _macs(cleaned)
        if any(canonical_mac(raw) != raw or not _local_unicast(raw) for raw in cleaned):
            raise ValueError("Invalid persisted cleanup history")
        if not self._suppressed <= self._cleaned:
            raise ValueError("Suppression without confirmed removal history")

    def snapshot(self) -> dict:
        return {
            "offline_seconds": dict(sorted(self._elapsed.items())),
            "suppressed": sorted(self._suppressed),
            "cleaned": sorted(self._cleaned),
        }

    def set_rediscovery_allowed(self, allowed: bool) -> None:
        """Apply the global setting; release clients only on the next reliable poll."""
        self.options = replace(self.options, rediscovery_allowed=allowed)

    @property
    def diagnostics(self) -> CleanupDiagnostics:
        online = None if self._last_online is None else len(self._suppressed & self._last_online)
        return CleanupDiagnostics(len(self._cleaned), len(self._suppressed), online)

    def invalidate(self) -> None:
        """Break offline continuity after a failed poll, pause or lifecycle change."""
        self._elapsed.clear()
        self._last_at = None
        self._decisions = ()
        self._last_online = None

    def observe(self, observation: Observation, *, now: float) -> Evaluation:
        self._decisions = ()
        r2 = "inventory_unqualified" if self.options.rule2 else "disabled"
        try:
            now = _seconds(now)
            known = _macs(observation.known)
            online = _macs(observation.online)
            offline = _macs(observation.offline)
            protected = None if observation.protected is None else _macs(observation.protected)
            uncertain = _macs(observation.uncertain)
            if type(observation.protection_complete) is not bool:
                raise ValueError("Invalid protection completeness")
            if type(observation.coverage_complete) is not bool:
                raise ValueError("Invalid coverage completeness")
            if observation.reliable is not True or online & offline:
                raise ValueError("Unreliable observation")
        except (TypeError, ValueError, OverflowError):
            self.invalidate()
            return Evaluation("unreliable_observation", r2)

        self._last_online = online
        if self.options.rediscovery_allowed:
            self._suppressed.difference_update(online)
        if protected is not None:
            self._suppressed.difference_update(protected)
        if observation.coverage_complete is not True:
            # An empty online list is incomplete coverage, not a lost poll.
            for mac in online:
                self._elapsed.pop(mac, None)
            if self._last_at is not None:
                delta = now - self._last_at
                if not 0 <= delta <= self.max_gap_seconds:
                    self._elapsed.clear()
            self._last_at = now
            return Evaluation("ok", r2)
        delta = 0.0 if self._last_at is None else now - self._last_at
        if self._last_at is None or not 0 <= delta <= self.max_gap_seconds:
            self._elapsed.clear()
            delta = 0.0
        self._last_at = now
        previous = self._elapsed
        self._elapsed = {}
        decisions = []
        for mac in sorted(known):
            seconds = 0.0
            if not self.options.rule1:
                reason = "disabled"
            elif not _local_unicast(mac):
                reason = "not_local_unicast"
            elif mac in online:
                reason = "online"
            elif mac not in offline:
                reason = "offline_unconfirmed"
            else:
                seconds = previous[mac] + delta if mac in previous else 0.0
                self._elapsed[mac] = seconds
                if protected is not None and mac in protected:
                    reason = "protected"
                elif protected is None or not observation.protection_complete or mac in uncertain:
                    reason = "protection_unknown"
                elif mac in self._suppressed:
                    reason = "already_removed"
                elif seconds <= self.options.offline_seconds:
                    reason = "threshold_not_exceeded"
                else:
                    reason = "threshold_exceeded"
            decisions.append(Decision(mac, reason, seconds, self.options.simulation))
        self._decisions = tuple(decisions)
        return Evaluation("ok", r2, self._decisions)

    def note_online(self, online: Iterable[str]) -> None:
        """Apply validated positive evidence without advancing other offline intervals.

        Keep unaffected decision identities valid for the serialized batch.
        """
        macs = _macs(online)
        for mac in macs:
            self._elapsed.pop(mac, None)
        self._decisions = tuple(item for item in self._decisions if item.mac not in macs)

    def is_current_live_candidate(self, decision: Decision) -> bool:
        return decision.live_candidate and any(item is decision for item in self._decisions)

    def record_removed(self, decision: Decision) -> None:
        """Record suppression only after the later registry layer confirms removal."""
        if not self.is_current_live_candidate(decision):
            raise ValueError("Not a current live cleanup candidate")
        self.record_confirmed_removal(decision.mac)

    def record_confirmed_removal(self, mac: str) -> None:
        """Replay a verified removal receipt; caller must prove registry absence."""
        if canonical_mac(mac) != mac or not _local_unicast(mac):
            raise ValueError("Invalid confirmed removal identity")
        self._suppressed.add(mac)
        self._cleaned.add(mac)
        self._elapsed.pop(mac, None)
        self._decisions = tuple(item for item in self._decisions if item.mac != mac)

    def is_suppressed(self, mac: str) -> bool:
        """Exclude confirmed removals until policy permits release or protection overrides it."""
        try:
            return canonical_mac(mac) in self._suppressed
        except ValueError:
            return False


STORE_VERSION = 1


def cleanup_store_key(entry_id: str) -> str:
    return f"tplink_router.client_cleanup.{entry_id}"


class CleanupStorage(Protocol):
    async def async_load(self) -> dict | None: ...
    async def async_save(self, data: dict) -> None: ...
    async def async_remove(self) -> None: ...


class CleanupPersistence:
    """Propagate storage errors; the caller must suspend cleanup on failure."""

    def __init__(self, storage: CleanupStorage):
        self._storage = storage
        self._saved: dict | None = None

    async def async_load(self, options: CleanupOptions, *, max_gap_seconds: float) -> CleanupEngine:
        data = await self._storage.async_load()
        engine = CleanupEngine(options, max_gap_seconds=max_gap_seconds, state=data)
        self._saved = data
        return engine

    async def async_save(self, engine: CleanupEngine) -> None:
        data = engine.snapshot()
        if data != self._saved:
            await self._storage.async_save(data)
            self._saved = data

    async def async_remove(self) -> None:
        await self._storage.async_remove()
        self._saved = None


def create_cleanup_persistence(hass, entry_id: str) -> CleanupPersistence:
    # Same private HA Store mechanism as the existing Wi-Fi change store.
    from homeassistant.helpers.storage import Store

    return CleanupPersistence(Store(hass, STORE_VERSION, cleanup_store_key(entry_id), private=True))
