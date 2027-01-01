"""Cleanup tests for cleanup_observation."""

import logging
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock
from datetime import datetime

import pytest

from custom_components.tplink_router.client_cleanup import CleanupEngine, CleanupOptions
from custom_components.tplink_router.cleanup_observation import (
    PollCapture,
    PollEvidence,
    ProtectionRead,
    RegistryClient,
    RegistryEvidence,
    build_observation,
    CleanupPollState,
)
from custom_components.tplink_router.cleanup_registry import prepare_removal
from custom_components.tplink_router.coordinator import collect_status
from custom_components.tplink_router import coordinator as module


MAC = "02:11:22:33:44:55"
OTHER = "06:11:22:33:44:55"
ROUTER = "00:00:5e:00:53:01"
ENTRY = "entry-a"
EMPTY = ProtectionRead(())
CLIENT = RegistryClient(MAC, "device-a", True, True, False, False, False, ("device_tracker.client",))
REGISTRY = RegistryEvidence(ENTRY, (CLIENT,), True, ROUTER)


def row(mac=MAC, active=False):
    return SimpleNamespace(macaddr=mac, active=active)


def poll(*rows, qualified=True, **overrides):
    args = {"mesh": EMPTY, "reservations": EMPTY, "blocked": EMPTY, **overrides}
    status = SimpleNamespace(lan_macaddr=ROUTER, devices=list(rows))
    return PollEvidence.from_status(status, qualified=qualified, **args)


def evidence(source, registry=REGISTRY):
    return build_observation(source, registry, entry_id=ENTRY)


def candidate(source=None, *, simulation=False):
    subject = CleanupEngine(CleanupOptions(rule1=True, simulation=simulation, offline_seconds=10), max_gap_seconds=20)
    observed = evidence(source if source is not None else poll(row()))
    subject.observe(observed.observation, now=0)
    decision = subject.observe(observed.observation, now=11).decisions[0]
    return subject, decision, observed


def test_normalized_explicit_inactive_and_active():
    obs = evidence(poll(row("02-11-22-33-44-55"), row(OTHER, True))).observation
    assert obs.reliable and obs.protection_complete
    assert obs.known == (MAC,)
    assert obs.offline == (MAC,)
    assert obs.online == (OTHER,)
    assert obs.protected == (ROUTER,)


def test_absence_from_status_never_means_offline():
    subject, decision, _ = candidate(poll())
    assert decision.reason == "offline_unconfirmed"
    assert not decision.candidate
    assert subject.snapshot()["offline_seconds"] == {}


@pytest.mark.parametrize("rows", [
    [row(MAC), row("021122334455")], [row(MAC), row(MAC, True)],
    [row("bad")], [row(active=None)], [row(active=0)],
    [row("00:00:00:00:00:00")], [row("03:11:22:33:44:55")],
])
def test_invalid_or_duplicate_status_rejected(rows):
    assert not evidence(poll(*rows)).observation.reliable


def test_unqualified_success_does_not_authorize_decision():
    subject, _, _ = candidate()
    result = subject.observe(evidence(poll(row(), qualified=False)).observation, now=12)
    assert result.status == "unreliable_observation"
    assert subject.snapshot()["offline_seconds"] == {}


@pytest.mark.parametrize("source", ["mesh", "reservations", "blocked"])
def test_unknown_protection_fails_closed_even_after_threshold(source):
    _, decision, observed = candidate(poll(row(), **{source: ProtectionRead()}))
    assert decision.reason == "protection_unknown"
    assert observed.observation.protection_complete is False
    assert ROUTER in observed.observation.protected


@pytest.mark.parametrize("source, reason", [("mesh", "mesh"), ("reservations", "reservation"), ("blocked", "blocked")])
def test_known_protection_has_priority_even_if_another_source_is_unknown(source, reason):
    unknown = "blocked" if source != "blocked" else "mesh"
    _, decision, observed = candidate(poll(row(), **{source: ProtectionRead((MAC,)), unknown: ProtectionRead()}))
    assert decision.reason == "protected"
    assert (MAC, reason) in observed.reasons


def test_empty_protection_read_is_not_failed_read():
    assert ProtectionRead.from_rows([]) == EMPTY
    for rows in (None, [row("bad")], [SimpleNamespace()], "not-a-list"):
        assert ProtectionRead.from_rows(rows).macs is None
    assert ProtectionRead.from_rows([row(MAC), row("021122334455")]).macs == (MAC,)


@pytest.mark.parametrize("registry", [
    replace(REGISTRY, entry_id="entry-b"), replace(REGISTRY, complete=False),
    replace(REGISTRY, router_mac=None), replace(REGISTRY, router_mac=OTHER),
    replace(REGISTRY, clients=(CLIENT, replace(CLIENT, device_id="device-b"))),
    replace(REGISTRY, clients=(CLIENT, replace(CLIENT, mac=OTHER))),
    replace(REGISTRY, clients=(CLIENT, replace(CLIENT, mac=OTHER, device_id="device-b"))),
])
def test_registry_scope_and_ambiguity(registry):
    assert not evidence(poll(row()), registry).observation.reliable


@pytest.mark.parametrize("field, value, reason", [
    ("owned_by_entry", False, "shared_or_foreign_device"), ("client_only", False, "non_client_entities"),
    ("restored_mesh", True, "restored_mesh"), ("customized", True, "customized"),
    ("referenced", True, "referenced"), ("referenced", None, "registry_safety_unknown"),
    ("entity_ids", (), "registry_safety_unknown"),
])
def test_registry_protection_and_uncertainty(field, value, reason):
    observed = evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, **{field: value}),)))
    subject = CleanupEngine(CleanupOptions(rule1=True, offline_seconds=10), max_gap_seconds=20)
    subject.observe(observed.observation, now=0)
    decision = subject.observe(observed.observation, now=11).decisions[0]
    assert not decision.candidate
    if reason == "registry_safety_unknown":
        assert decision.reason == "protection_unknown"
        assert observed.observation.uncertain == (MAC,)
        assert MAC not in observed.observation.protected
    else:
        assert decision.reason == "protected"
        assert (MAC, reason) in observed.reasons


def test_unknown_registry_safety_does_not_release_excluded_client():
    subject, decision, _ = candidate()
    subject.record_removed(decision)
    subject.set_rediscovery_allowed(False)
    uncertain = replace(REGISTRY, clients=(replace(CLIENT, referenced=None),))
    subject.observe(evidence(poll(row(MAC, True)), uncertain).observation, now=12)
    assert subject.is_suppressed(MAC)
    subject.observe(evidence(poll(row(MAC, True), blocked=ProtectionRead((MAC,)), mesh=ProtectionRead())).observation,
                    now=13)
    assert not subject.is_suppressed(MAC)


def test_preflight_returns_only_exact_device_and_entities():
    subject, decision, observed = candidate()
    plan = prepare_removal(decision, subject, observed, evidence(poll(row())), entry_id=ENTRY)
    assert plan is not None
    assert (plan.entry_id, plan.mac, plan.device_id, plan.entity_ids) == (
        ENTRY, MAC, CLIENT.device_id, CLIENT.entity_ids
    )
    assert subject.diagnostics.cleaned_clients == 0


@pytest.mark.parametrize("fresh", [
    evidence(poll(row(MAC, True))), evidence(poll()), evidence(poll(row(), blocked=ProtectionRead((MAC,)))),
    evidence(poll(row(), mesh=ProtectionRead())), evidence(poll(row(), qualified=False)),
    evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, entity_ids=("sensor.new",)),))),
    evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, device_id="other"),))),
    evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, referenced=True),))),
    evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, referenced=None),))),
])
def test_preflight_vetoes_changed_evidence(fresh):
    subject, decision, observed = candidate()
    assert prepare_removal(decision, subject, observed, fresh, entry_id=ENTRY) is None


def test_preflight_vetoes_stale_simulation_and_foreign_entry():
    subject, decision, observed = candidate()
    assert prepare_removal(decision, subject, observed, observed, entry_id="entry-b") is None
    subject.observe(observed.observation, now=12)
    assert prepare_removal(decision, subject, observed, observed, entry_id=ENTRY) is None
    simulated, proposal, snapshot = candidate(simulation=True)
    assert prepare_removal(proposal, simulated, snapshot, snapshot, entry_id=ENTRY) is None


def test_qualified_online_coverage_can_establish_r1_offline_not_r2_inventory():
    subject, decision, observed = candidate(poll(online_coverage_qualified=True))
    assert decision.live_candidate
    assert observed.observation.offline == (MAC,)
    assert not observed.observation.online
    assert subject.observe(observed.observation, now=12).rule2_status == "disabled"
    with_r2 = CleanupEngine(CleanupOptions(rule2=True), max_gap_seconds=20)
    assert with_r2.observe(observed.observation, now=0).rule2_status == "inventory_unqualified"
    assert evidence(poll(row(MAC, True), online_coverage_qualified=True)).observation.offline == ()


def test_poll_capture_distinguishes_fallback_from_fresh_results():
    capture = PollCapture()
    status = SimpleNamespace(lan_macaddr=ROUTER, devices=[row()])
    calls = []
    rows = [row(OTHER)]

    def successful():
        calls.append("read")
        return rows

    def failed():
        raise OSError("read failed")

    assert capture.read("mesh", successful) is rows
    assert calls == ["read"]
    assert capture.read("reservations", list) == []
    with pytest.raises(OSError):
        capture.read("mesh", failed)
    assert not capture.evidence(session_ok=True, qualified=True).status_reliable
    capture.complete(status)
    result = capture.evidence(session_ok=True, qualified=True)
    assert result.status_reliable
    assert result.mesh.macs is None and result.blocked.macs is None
    assert result.reservations == EMPTY
    assert not capture.evidence(session_ok=False, qualified=True).status_reliable
    assert not capture.evidence(session_ok=True, qualified=False).status_reliable
    capture.reset()
    assert not capture.evidence(session_ok=True, qualified=True).status_reliable
    capture.complete(status)
    assert capture.evidence(session_ok=True, qualified=True).reservations.macs is None


def test_capture_freezes_rows_before_discovery_can_change_them():
    capture = PollCapture()
    device = row()
    status = SimpleNamespace(lan_macaddr=ROUTER, devices=[device])
    capture.complete(status)
    device.active = True
    status.devices.clear()
    assert capture.evidence(session_ok=True, qualified=True).offline == (MAC,)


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


LOGGER = logging.getLogger(__name__)
BLOCKED_MAC = "02:11:22:33:44:55"


def router():
    obj = Mock(spec=["get_status", "get_mesh_nodes", "get_ipv4_reservations", "get_blocked_devices", "get_lte_status"])
    obj.get_status.return_value = SimpleNamespace(lan_macaddr=ROUTER, devices=[])
    obj.get_mesh_nodes.return_value = []
    obj.get_ipv4_reservations.return_value = []
    obj.get_blocked_devices.return_value = [SimpleNamespace(macaddr=BLOCKED_MAC)]
    return obj


def collect(obj, capture, *, enabled=True, lte=None):
    previous_blocked = [SimpleNamespace(macaddr=BLOCKED_MAC)] if enabled else None
    return collect_status(
        obj, lte, None, None, None, None, [] if enabled else None, LOGGER,
        mesh_nodes=[] if enabled else None, blocked_devices=previous_blocked, cleanup_capture=capture,
    )


def test_capture_preserves_payload_and_request_count():
    original, instrumented = router(), router()
    capture = PollCapture()
    assert collect(original, None) == collect(instrumented, capture)
    assert original.mock_calls == instrumented.mock_calls
    observed = capture.evidence(session_ok=True, qualified=True)
    assert observed.status_reliable and observed.mesh.macs == () and observed.reservations.macs == ()
    assert observed.blocked.macs == (BLOCKED_MAC,)


def test_failed_optional_reads_do_not_look_fresh():
    obj, capture = router(), PollCapture()
    collect(obj, capture)
    obj.get_mesh_nodes.side_effect = OSError("mesh unavailable")
    obj.get_ipv4_reservations.side_effect = OSError("reservations unavailable")
    obj.get_blocked_devices.side_effect = OSError("blacklist unavailable")
    result = collect(obj, capture)
    assert result[8] == [] and result[7] == []
    assert result[12][0].macaddr == BLOCKED_MAC
    observed = capture.evidence(session_ok=True, qualified=True)
    assert observed.status_reliable
    assert observed.mesh.macs is None and observed.reservations.macs is None and observed.blocked.macs is None
    assert obj.get_blocked_devices.call_count == 2


def test_skipped_unsupported_or_interrupted_poll_never_reuses_previous_evidence():
    obj, capture = router(), PollCapture()
    collect(obj, capture)
    result = collect(obj, capture, enabled=False)
    assert result[7] is None and result[8] is None and result[12] is None
    observed = capture.evidence(session_ok=True, qualified=True)
    assert observed.mesh.macs == () and observed.reservations.macs == ()
    assert observed.blocked.macs == (BLOCKED_MAC,)
    obj.get_mesh_nodes.side_effect = NotImplementedError
    assert collect(obj, capture)[8] is None
    assert capture.evidence(session_ok=True, qualified=True).mesh.macs == ()
    assert not capture.evidence(session_ok=False, qualified=True).status_reliable
    obj.get_lte_status.side_effect = OSError("required read failed")
    with pytest.raises(OSError):
        collect(obj, capture, lte=object())
    assert not capture.evidence(session_ok=True, qualified=True).status_reliable


def test_skipped_none_payloads_stay_none_while_cleanup_captures_supported_reads():
    obj, capture = router(), PollCapture()
    obj.get_ipv4_reservations.return_value = [SimpleNamespace(macaddr=BLOCKED_MAC)]
    result = collect_status(
        obj, None, None, None, None, None, None, LOGGER, cleanup_capture=capture,
    )
    assert result[7] is None and result[8] is None and result[12] is None
    observed = capture.evidence(session_ok=True, qualified=True)
    assert observed.mesh.macs == () and observed.reservations.macs == (BLOCKED_MAC,)
    assert observed.blocked.macs == (BLOCKED_MAC,)
    assert obj.get_mesh_nodes.call_count == 1
    assert obj.get_ipv4_reservations.call_count == 1
    assert obj.get_blocked_devices.call_count == 1


def test_missing_protection_api_is_an_empty_cleanup_list():
    obj = Mock(spec=["get_status", "get_mesh_nodes"])
    obj.get_status.return_value = SimpleNamespace(lan_macaddr=ROUTER, devices=[])
    obj.get_mesh_nodes.return_value = []
    capture = PollCapture()
    result = collect_status(
        obj, None, None, None, None, None, None, LOGGER,
        mesh_nodes=[], cleanup_capture=capture,
    )
    assert result[7] is None and result[12] is None
    observed = capture.evidence(session_ok=True, qualified=True)
    assert observed.mesh.macs == ()
    assert observed.reservations.macs == () and observed.blocked.macs == ()


def test_explicit_reservation_option_off_leaves_cleanup_reservations_unknown():
    obj, capture = router(), PollCapture()
    collect_status(
        obj, None, None, None, None, None, None, LOGGER,
        cleanup_capture=capture, support_dhcp_reservations=False,
    )
    obj.get_ipv4_reservations.assert_not_called()
    assert capture.evidence(session_ok=True, qualified=True).reservations.macs is None


class FakeHass:
    async def async_add_executor_job(self, callback, *args):
        result = callback(*args)
        if self.after is not None:
            await self.after()
        return result

    after = None
    is_stopping = False


@pytest.fixture
def coordinator(monkeypatch):
    coord = module.TPLinkRouterCoordinator.__new__(module.TPLinkRouterCoordinator)
    coord.hass = FakeHass()
    coord.router = Mock()
    coord._lock = asyncio.Lock()
    coord._shutting_down = False
    coord.cleanup_poll = CleanupPollState()
    coord.scan_stopped_at = None
    coord.scan_pause_minutes = 0
    coord.retries = 2
    coord.backoff_seconds = 0
    coord._access_control_poll_count = 0
    coord.logger = logging.getLogger(__name__)
    coord.async_shutdown = AsyncMock()
    for key in (
        "status", "lte_status", "serving_cells", "vpn_server_status", "vpn_client_status",
        "port_status", "reservations", "mesh_nodes", "mesh_ap_list", "led_status",
        "access_control", "blocked_devices", "repeater_status", "wifi_passwords",
    ):
        setattr(coord, key, None)
    status = SimpleNamespace(lan_macaddr=ROUTER, devices=[SimpleNamespace(macaddr=MAC, active=False)])

    def collect(*args, cleanup_capture=None, **kwargs):
        if cleanup_capture is not None:
            cleanup_capture.complete(status)
        return (status,) + (None,) * 13

    collector = Mock(side_effect=collect)
    monkeypatch.setattr(module, "collect_status", collector)
    return coord, collector


def poll_evidence(coord):
    return coord.cleanup_poll.evidence(qualified=True)


def test_successful_poll_publishes_capture_without_extra_request(coordinator):
    coord, collector = coordinator
    asyncio.run(coord._async_update_data())
    assert poll_evidence(coord).offline == (MAC,)
    assert not coord.cleanup_poll.evidence().status_reliable
    assert collector.call_count == coord.router.authorize.call_count == coord.router.logout.call_count == 1


def test_cleanup_observe_runs_after_the_router_lock_is_released(coordinator):
    coord, _ = coordinator
    seen = []

    async def observe(poll):
        seen.append(coord._lock.locked())

    coord.cleanup_runtime = SimpleNamespace(async_observe=observe)
    asyncio.run(coord._async_update_data())
    assert seen == [False]


def test_failed_logout_keeps_normal_status_but_discards_cleanup(coordinator):
    coord, _ = coordinator
    coord.router.logout.side_effect = OSError("logout failed")
    asyncio.run(coord._async_update_data())
    assert coord.status.lan_macaddr == ROUTER
    assert not poll_evidence(coord).status_reliable
    assert coord.cleanup_poll.continuity == 1


def test_retry_breaks_continuity_then_publishes_only_new_capture(coordinator):
    coord, collector = coordinator
    successful = collector.side_effect

    def retry(*args, **kwargs):
        if collector.call_count == 1:
            raise OSError("poll failed")
        return successful(*args, **kwargs)

    collector.side_effect = retry
    asyncio.run(coord._async_update_data())
    assert collector.call_count == 2
    assert coord.cleanup_poll.continuity == 1
    assert poll_evidence(coord).offline == (MAC,)


def test_failed_poll_cannot_reuse_previous_capture(coordinator):
    coord, collector = coordinator
    asyncio.run(coord._async_update_data())
    collector.side_effect = OSError("poll failed")
    with pytest.raises(OSError):
        asyncio.run(coord._async_update_data())
    assert not poll_evidence(coord).status_reliable


def test_pause_invalidates_immediately_and_blocks_late_poll(coordinator):
    coord, _ = coordinator
    asyncio.run(coord._async_update_data())
    coord.scan_stopped_at = datetime.now()
    assert not poll_evidence(coord).status_reliable
    coord.scan_stopped_at = None

    async def pause():
        coord.scan_stopped_at = datetime.now()

    coord.hass.after = pause
    asyncio.run(coord._async_update_data())
    assert not poll_evidence(coord).status_reliable
    assert coord.scan_stopped_at is not None


def test_unload_during_poll_rejects_late_evidence(coordinator):
    coord, _ = coordinator
    coord.hass.after = coord.async_stop
    asyncio.run(coord._async_update_data())
    assert not poll_evidence(coord).status_reliable
    assert coord._shutting_down
    coord.async_shutdown.assert_awaited_once()


def test_cancelled_poll_invalidates(coordinator):
    coord, _ = coordinator
    asyncio.run(coord._async_update_data())

    async def cancel():
        raise asyncio.CancelledError

    coord.hass.after = cancel
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(coord._async_update_data())
    assert not poll_evidence(coord).status_reliable


def test_router_control_request_invalidates_capture(coordinator):
    coord, _ = coordinator
    asyncio.run(coord._async_update_data())
    assert poll_evidence(coord).status_reliable
    assert asyncio.run(coord._run_router_request(lambda: "ok")) == "ok"
    assert not poll_evidence(coord).status_reliable
