from types import SimpleNamespace

from custom_components.tplink_router.cleanup_poll import CleanupPollState


ROUTER = "00:00:5e:00:53:01"
MAC = "02:11:22:33:44:55"
ALL = frozenset({"mesh", "reservations", "blocked"})


def complete(capture, *, active=False):
    row = SimpleNamespace(macaddr=MAC, active=active)
    capture.read("mesh", list)
    capture.read("reservations", list)
    capture.read("blocked", lambda: [row])
    capture.complete(SimpleNamespace(lan_macaddr=ROUTER, devices=[row]))


def qualified(state):
    return state.evidence(qualified=True, qualified_protections=ALL)


def test_qualification_is_explicit_and_protection_sources_independent():
    state = CleanupPollState()
    capture = state.begin()
    complete(capture)
    assert state.finish(capture)
    assert not state.evidence().status_reliable
    assert state.evidence(qualified=True).blocked.macs is None
    observation = state.evidence(qualified=True, qualified_protections=frozenset({"blocked"}))
    assert observation.offline == (MAC,)
    assert observation.blocked.macs == (MAC,)
    assert observation.mesh.macs is None and observation.reservations.macs is None
    assert not observation.online_coverage_qualified
    assert state.evidence(qualified=True, online_coverage_qualified=True).online_coverage_qualified


def test_normal_polls_expire_previous_snapshot_without_breaking_continuity():
    state = CleanupPollState()
    first = state.begin()
    complete(first)
    assert state.finish(first)
    second = state.begin()
    assert not qualified(state).status_reliable
    complete(second, active=True)
    assert state.finish(second)
    assert state.continuity == 0
    assert qualified(state).online == (MAC,)


def test_failure_pause_or_stop_rejects_late_executor_result():
    state = CleanupPollState()
    capture = state.begin()
    state.invalidate()
    complete(capture)
    assert not state.finish(capture)
    assert not qualified(state).status_reliable
    assert state.continuity == 1
    retry = state.begin()
    complete(retry)
    assert state.finish(retry)
    assert state.continuity == 1


def test_overlapping_attempts_reject_old_capture():
    state = CleanupPollState()
    first = state.begin()
    second = state.begin()
    complete(first)
    assert not state.finish(first)
    assert state.continuity == 1
    complete(second)
    assert state.finish(second)
    assert qualified(state).offline == (MAC,)


def test_failed_logout_or_incomplete_capture_breaks_continuity():
    state = CleanupPollState()
    capture = state.begin()
    complete(capture)
    capture.reset()
    assert not state.finish(capture)
    assert state.continuity == 1
    assert not qualified(state).status_reliable
    assert not state.finish(capture)


def test_malformed_status_cannot_be_published():
    state = CleanupPollState()
    capture = state.begin()
    capture.complete(SimpleNamespace(lan_macaddr=ROUTER, devices=[SimpleNamespace(macaddr=MAC, active=None)]))
    assert not state.finish(capture)
    assert state.continuity == 1


def test_fresh_empty_is_not_cached_or_unknown():
    state = CleanupPollState()
    capture = state.begin()
    complete(capture)
    assert state.finish(capture)
    assert qualified(state).mesh.macs == ()
    second = state.begin()
    second.complete(SimpleNamespace(lan_macaddr=ROUTER, devices=[]))
    assert state.finish(second)
    assert qualified(state).mesh.macs is None and qualified(state).blocked.macs is None
