"""Fresh cleanup observations across the coordinator's polling lifecycle."""
from dataclasses import replace

from .cleanup_observation import PollCapture, PollEvidence, ProtectionRead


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
