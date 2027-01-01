"""Cleanup tests for cleanup_runtime."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.tplink_router.cleanup_observation import (
    PollEvidence,
    ProtectionRead,
    RegistryClient,
    RegistryEvidence,
    capture_removal_evidence,
    rollout_evidence,
    setup_router_mac,
    summarize_registry_comparison,
    FieldSimulation,
    summarize_capture,
)
from custom_components.tplink_router.cleanup_runtime import (
    CleanupQualification,
    CleanupRuntime,
    cleanup_options,
    run_removal_batch,
    CleanupRequestError,
    async_request_cleanup,
    CONF_CLEANUP_REDISCOVERY,
    async_set_rediscovery,
    preserve_rediscovery,
    rediscovery_only_change,
    CleanupReport,
    format_report,
    CONF_CLEANUP_AUTOMATIC,
    async_set_automatic_cleanup,
    cleanup_switches_only_change,
    preserve_cleanup_switches,
    async_cleanup_update_only,
    cleanup_entry_metadata,
    prepare_rollout_preferences,
)
from custom_components.tplink_router.cleanup_registry import RemovalTransaction, positive_reference, _customized
from custom_components.tplink_router.client_cleanup import CleanupEngine, CleanupOptions, CleanupPersistence


MAC = "02:11:22:33:44:55"
ROUTER = "00:00:5e:00:53:01"
EMPTY = ProtectionRead(())
CLIENT = RegistryClient(MAC, "device", True, True, False, False, False, ("device_tracker.client",))
SOURCE = PollEvidence(ROUTER, (), (MAC,), True, EMPTY, EMPTY, EMPTY)
QUALIFIED = CleanupQualification(True, False, frozenset({"mesh", "reservations", "blocked"}), True, True)


class Journal:
    data = None

    async def async_load(self):
        return deepcopy(self.data)

    async def async_save(self, data):
        self.data = deepcopy(data)


def run(coro):
    return asyncio.run(coro)


def setup(*, simulation=False, qualification=QUALIFIED):
    clock = Mock(return_value=0)
    engine = CleanupEngine(CleanupOptions(rule1=True, simulation=simulation, offline_seconds=10), max_gap_seconds=20)
    journal = Journal()
    exists = [CLIENT]

    def registry():
        return RegistryEvidence("entry", tuple(exists), True, ROUTER)
    refresh = AsyncMock(return_value=SOURCE)
    absent = Mock(side_effect=lambda _: not exists)
    remove = Mock(side_effect=lambda _: exists.clear())
    persistence = Mock(async_save=AsyncMock())
    runtime = CleanupRuntime(
        engine, persistence, RemovalTransaction(journal, "entry"), registry, "entry", Mock(),
        qualification=qualification, clock=clock, receipt_absent=absent, refresh_evidence=refresh,
        registry_remove=remove, lifecycle_ok=Mock(return_value=True), after_removal=Mock(),
        platform_absent=Mock(return_value=True), automatic_enabled=True,
    )
    poll = Mock(continuity=0)
    poll.evidence.return_value = SOURCE
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    clock.return_value = 11
    return runtime, journal, poll, exists, clock


def test_fresh_read_after_intent_then_remove_persist_and_reload():
    rt, journal, poll, exists, _ = setup()
    events = []

    async def refresh():
        assert journal.data["phase"] == "intent"
        events.append("refresh")
        return SOURCE

    def remove(plan):
        assert events == ["refresh"]
        assert rt.is_discovery_excluded(plan.mac)
        exists.clear()
        events.append("remove")

    async def save(engine):
        assert journal.data["phase"] == "removed"
        assert engine.is_suppressed(MAC)
        events.append("save")

    rt.refresh_evidence.side_effect = refresh
    rt.registry_remove.side_effect = remove
    rt.persistence.async_save.side_effect = save
    rt.after_removal.side_effect = lambda plan: events.append("evict")
    run(rt.async_observe(poll))
    assert events == ["refresh", "remove", "save", "evict"]
    assert journal.data == {} and rt.status == "removal_committed"
    assert rt.is_discovery_excluded(MAC)
    assert rt.engine.diagnostics.cleaned_clients == 1


@pytest.mark.parametrize("simulation,qualification", [
    (True, QUALIFIED), (False, replace(QUALIFIED, live=False)), (False, replace(QUALIFIED, discovery=False)),
    (False, replace(QUALIFIED, protections=frozenset({"mesh"}))),
])
def test_closed_gates_never_start_extra_session(simulation, qualification):
    rt, journal, poll, exists, _ = setup(simulation=simulation, qualification=qualification)
    run(rt.async_observe(poll))
    assert journal.data is None and exists
    rt.refresh_evidence.assert_not_awaited()
    rt.registry_remove.assert_not_called()
    rt.after_removal.assert_not_called()


@pytest.mark.parametrize("source", [
    replace(SOURCE, online=(MAC,), offline=()), replace(SOURCE, offline=()),
    replace(SOURCE, blocked=ProtectionRead((MAC,))), replace(SOURCE, mesh=ProtectionRead()), PollEvidence(),
])
def test_refreshed_router_evidence_can_veto(source):
    rt, journal, poll, exists, _ = setup()
    rt.refresh_evidence.return_value = source
    run(rt.async_observe(poll))
    assert rt.status == "removal_vetoed" and journal.data == {} and exists
    assert not rt.is_discovery_excluded(MAC)
    rt.registry_remove.assert_not_called()
    rt.after_removal.assert_not_called()


@pytest.mark.parametrize("change", ["reference", "entity", "pause", "timeout", "qualification", "failure"])
def test_refresh_window_detects_registry_lifecycle_and_read_changes(change):
    rt, journal, poll, exists, clock = setup()

    async def refresh():
        if change == "reference":
            exists[:] = [replace(CLIENT, referenced=True)]
        elif change == "entity":
            exists[:] = [replace(CLIENT, entity_ids=("device_tracker.changed",))]
        elif change == "pause":
            poll.continuity += 1
            rt.invalidate()
        elif change == "timeout":
            clock.return_value = 32
        elif change == "qualification":
            rt.qualification = replace(QUALIFIED, live=False)
        else:
            raise OSError("read failed")
        return SOURCE

    rt.refresh_evidence.side_effect = refresh
    run(rt.async_observe(poll))
    assert rt.status == "removal_vetoed" and journal.data == {} and exists
    rt.registry_remove.assert_not_called()


def test_partial_mutation_error_holds_discovery_and_journal():
    rt, journal, poll, _, _ = setup()
    rt.registry_remove.side_effect = OSError("registry failure")
    run(rt.async_observe(poll))
    assert rt.status == "observation_or_storage_error" and journal.data["phase"] == "intent"
    assert rt.is_discovery_excluded(MAC)
    rt.after_removal.assert_not_called()


def test_receipt_save_failure_holds_discovery_and_does_not_reload():
    rt, journal, poll, exists, _ = setup()
    rt.persistence.async_save.side_effect = OSError("disk failure")
    run(rt.async_observe(poll))
    assert not exists and journal.data["phase"] == "removed"
    assert rt.status == "observation_or_storage_error" and rt.is_discovery_excluded(MAC)
    rt.after_removal.assert_not_called()


def test_cancelled_refresh_never_mutates_and_retains_intent():
    rt, journal, poll, exists, _ = setup()
    rt.refresh_evidence.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        run(rt.async_observe(poll))
    assert exists and journal.data["phase"] == "intent"
    rt.registry_remove.assert_not_called()


def test_lifecycle_veto_before_transaction():
    rt, journal, poll, _, _ = setup()
    rt.lifecycle_ok.return_value = False
    run(rt.async_observe(poll))
    assert journal.data is None
    rt.refresh_evidence.assert_not_awaited()


def router():
    router = Mock()
    router.get_mesh_nodes.return_value = []
    router.get_ipv4_reservations.return_value = []
    router.get_blocked_devices.return_value = []
    router.get_status.return_value = SimpleNamespace(lan_macaddr=ROUTER, devices=[])
    return router


def test_strict_refresh_uses_one_session_and_status_last():
    obj = router()

    def request(router, collect, logout_failed):
        router.authorize()
        collect()
        router.logout()

    result = capture_removal_evidence(obj, request)
    assert result.status_reliable and result.blocked == EMPTY
    assert [call[0] for call in obj.mock_calls] == [
        "authorize", "get_mesh_nodes", "get_ipv4_reservations", "get_blocked_devices", "get_status", "logout",
    ]


def test_failed_logout_discards_strict_refresh():
    obj = router()

    def request(router, collect, logout_failed):
        collect()
        logout_failed()

    assert not capture_removal_evidence(obj, request).status_reliable


def test_failed_protection_read_has_no_fallback():
    obj = router()
    obj.get_blocked_devices.side_effect = OSError("failed")
    with pytest.raises(OSError):
        capture_removal_evidence(obj, lambda router, collect, reset: collect())
    obj.get_status.assert_not_called()


def test_missing_blocked_api_is_an_empty_refresh_protection():
    obj = Mock(spec=["get_mesh_nodes", "get_ipv4_reservations", "get_status", "authorize", "logout"])
    obj.get_mesh_nodes.return_value = []
    obj.get_ipv4_reservations.return_value = []
    obj.get_status.return_value = SimpleNamespace(lan_macaddr=ROUTER, devices=[])

    def request(router, collect, logout_failed):
        collect()

    result = capture_removal_evidence(obj, request)
    assert result.status_reliable and result.blocked == EMPTY
    assert result.mesh == EMPTY and result.reservations == EMPTY


def test_failed_intent_save_does_not_hide_unremoved_client():
    rt, journal, poll, exists, _ = setup()
    journal.async_save = AsyncMock(side_effect=OSError("intent failed"))
    run(rt.async_observe(poll))
    assert exists and not rt.is_discovery_excluded(MAC)
    rt.registry_remove.assert_not_called()
    rt.refresh_evidence.assert_not_awaited()


def runtime_setup(*, enabled=True, suppressed=()):
    engine = Mock()
    engine.options = CleanupOptions(rule1=enabled)
    state = {"suppressed": list(suppressed), "cleaned": list(suppressed)}
    engine.snapshot.side_effect = lambda: {key: list(value) for key, value in state.items()}
    engine.is_suppressed.side_effect = lambda mac: mac in state["suppressed"]
    engine.observe.return_value = SimpleNamespace(status="ok", decisions=())
    persistence = Mock(async_save=AsyncMock())
    transaction = Mock(pending=AsyncMock(return_value=None))
    read_registry = Mock(return_value=SimpleNamespace(complete=True, entry_id="entry", clients=()))
    clock = Mock(return_value=0)
    runtime = CleanupRuntime(engine, persistence, transaction, read_registry, "entry", Mock(), clock=clock)
    poll = Mock(continuity=0)
    poll.evidence.return_value = SimpleNamespace(status_reliable=False)
    return runtime, poll, state, clock


def test_options_default_off_and_simulation_forced():
    assert cleanup_options({}) == CleanupOptions()
    options = cleanup_options({"cleanup_rule1": True, "cleanup_rule2": True, "cleanup_simulation": False,
                               "cleanup_rediscovery_allowed": False})
    assert options.rule1 and not options.rule2 and options.simulation and not options.rediscovery_allowed


def test_disabled_runtime_does_not_read_registry_or_save():
    runtime, poll, _, _ = runtime_setup(enabled=False)
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "disabled"
    runtime.read_registry.assert_not_called()
    runtime.persistence.async_save.assert_not_awaited()
    poll.evidence.assert_not_called()


def test_unqualified_poll_is_not_consumed():
    runtime, poll, _, _ = runtime_setup()
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "unqualified_observation"
    runtime.engine.observe.assert_not_called()
    poll.evidence.assert_called_once_with(qualified=False, online_coverage_qualified=False,
                                          qualified_protections=frozenset())


def test_pending_removal_blocks_observation_without_replay():
    runtime, poll, _, _ = runtime_setup()
    runtime.transaction.pending.return_value = object()
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "pending_removal_review"
    poll.evidence.assert_not_called()
    runtime.transaction.execute.assert_not_called()


def test_restored_exclusion_conflict_requires_review():
    runtime, poll, _, _ = runtime_setup(suppressed=("02:11:22:33:44:55",))
    runtime.read_registry.return_value.clients = (SimpleNamespace(mac="02:11:22:33:44:55"),)
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "exclusion_registry_review"
    poll.evidence.assert_not_called()


def test_storage_read_failure_keeps_runtime_closed():
    runtime, poll, _, _ = runtime_setup()
    runtime.transaction.pending.side_effect = OSError("read failure")
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "startup_evidence_error"
    poll.evidence.assert_not_called()


def qualify(runtime, poll, monkeypatch):
    runtime.qualification = CleanupQualification(True, True, frozenset({"mesh"}))
    poll.evidence.return_value = SimpleNamespace(status_reliable=True)
    monkeypatch.setattr("custom_components.tplink_router.cleanup_runtime.build_observation",
                        Mock(return_value=SimpleNamespace(observation="fresh")))


def test_qualified_poll_and_continuity(monkeypatch):
    runtime, poll, _, _ = runtime_setup()
    qualify(runtime, poll, monkeypatch)
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "ok"
    runtime.engine.observe.assert_called_once_with("fresh", now=0)
    count = runtime.engine.invalidate.call_count
    run(runtime.async_observe(poll))
    assert runtime.engine.invalidate.call_count == count
    poll.continuity += 1
    run(runtime.async_observe(poll))
    assert runtime.engine.invalidate.call_count == count + 1
    poll.evidence.assert_called_with(qualified=True, online_coverage_qualified=True,
                                     qualified_protections=frozenset({"mesh"}))


def test_checkpoint_and_immediate_exclusion_save(monkeypatch):
    runtime, poll, state, clock = runtime_setup(suppressed=("02:11:22:33:44:55",))
    qualify(runtime, poll, monkeypatch)
    run(runtime.async_start())
    clock.return_value = 299
    run(runtime.async_observe(poll))
    runtime.persistence.async_save.assert_not_awaited()
    clock.return_value = 300
    run(runtime.async_observe(poll))
    runtime.persistence.async_save.assert_awaited_once()
    state["suppressed"].clear()
    clock.return_value = 301
    run(runtime.async_observe(poll))
    assert runtime.persistence.async_save.await_count == 2


def test_save_failure_suspends_without_router_failure(monkeypatch):
    runtime, poll, _, clock = runtime_setup()
    qualify(runtime, poll, monkeypatch)
    run(runtime.async_start())
    runtime.persistence.async_save.side_effect = OSError("disk failure")
    clock.return_value = 300
    run(runtime.async_observe(poll))
    assert runtime.status == "observation_or_storage_error" and runtime.evaluation is None
    run(runtime.async_observe(poll))
    runtime.engine.observe.assert_called_once()


def test_pause_during_save_invalidates_evaluation(monkeypatch):
    runtime, poll, _, clock = runtime_setup()
    qualify(runtime, poll, monkeypatch)
    run(runtime.async_start())
    clock.return_value = 300

    async def pause(_):
        poll.continuity += 1
        runtime.invalidate()

    runtime.persistence.async_save.side_effect = pause
    run(runtime.async_observe(poll))
    assert runtime.evaluation is None and runtime.status == "waiting_for_poll"


def test_serial_batch_skips_non_candidates_and_unplannable():
    seen = []
    decisions = [SimpleNamespace(live_candidate=n != 0, number=n) for n in range(4)]

    async def attempt(decision):
        seen.append(decision.number)
        return None if decision.number == 1 else True

    asyncio.run(run_removal_batch(decisions, attempt, lambda: True, multiple=True))
    assert seen == [1, 2, 3]
    seen.clear()
    asyncio.run(run_removal_batch(decisions, attempt, lambda: True, multiple=False))
    assert seen == [1, 2]


def test_batch_stops_at_veto_or_expired_cycle():
    seen = []
    decisions = [SimpleNamespace(live_candidate=True, number=n) for n in range(4)]

    async def attempt(decision):
        seen.append(decision.number)
        return decision.number != 1

    asyncio.run(run_removal_batch(decisions, attempt, lambda: True, multiple=True))
    assert seen == [0, 1]
    seen.clear()
    asyncio.run(run_removal_batch(decisions, attempt, lambda: len(seen) < 1, multiple=True))
    assert seen == [0]


def test_batch_exception_stops_remaining_candidates():
    seen = []

    async def attempt(decision):
        seen.append(decision.number)
        raise OSError('journal failure')

    decisions = [SimpleNamespace(live_candidate=True, number=n) for n in range(3)]
    with pytest.raises(OSError):
        asyncio.run(run_removal_batch(decisions, attempt, lambda: True, multiple=True))
    assert seen == [0]


def coordinator(runtime):
    return SimpleNamespace(cleanup_runtime=runtime, scan_stopped_at=None,
                           _should_stop_polling=Mock(return_value=False), async_refresh=AsyncMock(),
                           last_update_success=True)


@pytest.mark.parametrize("rule1,rule2", [(True, False), (False, True), (True, True)])
def test_manual_button_requests_normal_poll_without_bypassing_gates(rule1, rule2):
    runtime, journal, _, exists, _ = setup(simulation=True, qualification=CleanupQualification())
    runtime.engine.options = replace(runtime.engine.options, rule1=rule1, rule2=rule2)
    coord = coordinator(runtime)
    before = runtime.engine.snapshot()
    run(async_request_cleanup(coord))
    coord.async_refresh.assert_awaited_once_with()
    assert runtime.engine.snapshot() == before and journal.data is None and exists
    runtime.registry_remove.assert_not_called()
    runtime.refresh_evidence.assert_not_awaited()
    assert runtime.engine.options.simulation and not runtime.qualification.live


@pytest.mark.parametrize("condition", ["disabled", "paused", "stopping", "missing", "suspended"])
def test_manual_button_refuses_invalid_lifecycle_or_disabled_rules(condition):
    runtime, _, _, _, _ = setup(simulation=True)
    coord = coordinator(runtime)
    if condition == "disabled":
        runtime.engine.options = replace(runtime.engine.options, rule1=False, rule2=False)
    elif condition == "paused":
        coord.scan_stopped_at = object()
    elif condition == "stopping":
        coord._should_stop_polling.return_value = True
    elif condition == "missing":
        coord.cleanup_runtime = None
    else:
        runtime._block("pending_removal_review")
    with pytest.raises(CleanupRequestError):
        run(async_request_cleanup(coord))
    coord.async_refresh.assert_not_awaited()
    runtime.registry_remove.assert_not_called()


def test_manual_request_does_not_swallow_refresh_failure():
    runtime, _, _, _, _ = setup(simulation=True)
    coord = coordinator(runtime)
    coord.async_refresh.side_effect = OSError("poll failure")
    with pytest.raises(OSError):
        run(async_request_cleanup(coord))


def test_options_are_independent_and_simulation_is_forced():
    options = cleanup_options({"cleanup_rule1": False, "cleanup_rule2": True, "cleanup_simulation": False,
                               "cleanup_offline_seconds": 3600, CONF_CLEANUP_REDISCOVERY: False})
    assert not options.rule1 and not options.rule2 and options.simulation
    assert options.offline_seconds == 3600 and not options.rediscovery_allowed


def test_preserve_switch_when_options_submitted():
    assert preserve_rediscovery({"host": "router"}, {CONF_CLEANUP_REDISCOVERY: False}) == {
        "host": "router", CONF_CLEANUP_REDISCOVERY: False,
    }
    assert preserve_rediscovery({}, {}) == {CONF_CLEANUP_REDISCOVERY: True}


def test_skip_reload_only_for_isolated_setting_change():
    old = {"host": "router"}
    new = {**old, CONF_CLEANUP_REDISCOVERY: False}
    assert rediscovery_only_change(old, new)
    assert rediscovery_only_change(new, old)
    assert not rediscovery_only_change(old, old)
    assert not rediscovery_only_change(old, {**new, "host": "other"})


def test_switch_persists_without_router_request_or_timer_reset():
    runtime, _, _, _, _ = setup(simulation=True)
    entry = SimpleNamespace(data={"host": "router"})
    coordinator = SimpleNamespace(cleanup_runtime=runtime, _lock=asyncio.Lock(), _should_stop_polling=lambda: False)
    hass = Mock()
    hass.config_entries.async_update_entry.side_effect = lambda entry, *, data: setattr(entry, "data", data)
    before = runtime.engine.snapshot()
    run(async_set_rediscovery(hass, coordinator, entry, False))
    assert entry.data == {"host": "router", CONF_CLEANUP_REDISCOVERY: False}
    assert not runtime.engine.options.rediscovery_allowed
    assert runtime.engine.snapshot() == before
    runtime.refresh_evidence.assert_not_awaited()
    run(async_set_rediscovery(hass, coordinator, entry, False))
    hass.config_entries.async_update_entry.assert_called_once()


def test_switch_refuses_unavailable_runtime_and_storage_error():
    runtime, _, _, _, _ = setup(simulation=True)
    entry = SimpleNamespace(data={})
    coordinator = SimpleNamespace(cleanup_runtime=runtime, _lock=asyncio.Lock(), _should_stop_polling=lambda: True)
    hass = Mock()
    with pytest.raises(RuntimeError):
        run(async_set_rediscovery(hass, coordinator, entry, False))
    hass.config_entries.async_update_entry.assert_not_called()
    coordinator._should_stop_polling = lambda: False
    hass.config_entries.async_update_entry.side_effect = OSError("save failed")
    with pytest.raises(OSError):
        run(async_set_rediscovery(hass, coordinator, entry, False))
    assert runtime.engine.options.rediscovery_allowed


def test_online_diagnostic_requires_qualified_coverage_and_invalidates():
    runtime, _, poll, _, clock = setup(simulation=True)
    runtime.engine.record_confirmed_removal(MAC)
    runtime.engine.set_rediscovery_allowed(False)
    poll.evidence.return_value = replace(SOURCE, online=(MAC,), offline=())
    run(runtime.async_observe(poll))
    assert runtime.diagnostics.cleaned_clients == 1
    assert runtime.diagnostics.excluded_clients == 1
    assert runtime.diagnostics.excluded_online_clients is None
    runtime.qualification = replace(QUALIFIED, online_coverage=True)
    poll.evidence.return_value = replace(poll.evidence.return_value, online_coverage_qualified=True)
    clock.return_value += 1
    run(runtime.async_observe(poll))
    assert runtime.diagnostics.excluded_online_clients == 1
    listener = Mock()
    unsubscribe = runtime.add_diagnostic_listener(listener)
    runtime.invalidate()
    listener.assert_called_once()
    assert runtime.diagnostics.excluded_online_clients is None
    assert runtime.diagnostics.cleaned_clients == 1
    unsubscribe()
    runtime.invalidate()
    listener.assert_called_once()


def test_failed_exclusion_save_does_not_report_uncommitted_counts():
    runtime, _, poll, _, _ = setup(simulation=True)
    runtime.engine.record_confirmed_removal(MAC)
    runtime.persistence.async_save.side_effect = OSError("save failed")
    run(runtime.async_observe(poll))
    assert runtime.diagnostics.cleaned_clients == 0
    assert runtime.diagnostics.excluded_clients == 0
    assert runtime.diagnostics.excluded_online_clients is None


def test_unknown_count_is_not_zero():
    _, body = format_report(CleanupReport(True, "unqualified_observation", online=48, inactive=0, local_inactive=0))
    assert "could not be determined" in body and "Reported online: 48" in body
    assert "removal of 0" not in body


def test_known_simulation_counts_and_translations():
    for count in (0, 3):
        _, body = format_report(CleanupReport(True, "ok", count), {"simulation": "Simulation de {count} appareils"})
        assert body == f"Simulation de {count} appareils"
    _, body = format_report(CleanupReport(True, "ok", 2), {"simulation": "{bad_placeholder}"})
    assert "removal of 2" in body


def test_manual_snapshot_does_not_inherit_later_poll():
    rt, _, poll, _, _ = setup(simulation=True)
    rt.automatic_enabled = False
    coord = coordinator(rt)

    async def refresh():
        await rt.async_observe(poll)
        rt.invalidate()

    coord.async_refresh.side_effect = refresh
    report = run(async_request_cleanup(coord))
    assert report.candidates == 1 and report.simulation and rt.evaluation is None
    assert rt._manual_report is None


def test_manual_no_observation_does_not_return_stale_preview():
    rt, _, poll, _, _ = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    run(rt.async_observe(poll))
    assert rt.preview is not None
    report = run(async_request_cleanup(coordinator(rt)))
    assert report.status == "no_observation" and report.candidates is None and report.online is None


def test_field_preview_report_is_not_a_simulated_candidate_count():
    rt, _, poll, _, _ = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    coord = coordinator(rt)

    async def refresh():
        await rt.async_observe(poll)

    coord.async_refresh.side_effect = refresh
    report = run(async_request_cleanup(coord))
    assert report.candidates is None and report.inactive == 1 and report.removed == 0


def test_automatic_reports_only_removal_and_new_blocked_status():
    rt, _, poll, _, _ = setup()
    rt.notifier = Mock()
    run(rt.async_observe(poll))
    report = rt.notifier.call_args.args[0]
    assert report.removed == 1 and not report.simulation
    rt._block("pending_removal_review")
    run(rt.async_observe(poll))
    run(rt.async_observe(poll))
    assert rt.notifier.call_count == 2
    assert rt.notifier.call_args.args[0].status == "pending_removal_review"


def test_simulation_does_not_spam_automatic_notifications():
    rt, _, poll, _, _ = setup(simulation=True)
    rt.notifier = Mock()
    run(rt.async_observe(poll))
    assert rt.report().candidates == 1
    rt.notifier.assert_not_called()
    rt.notifier.side_effect = RuntimeError("notification error")
    rt.notify_report(rt.report())
    assert rt.status == "ok"


def test_rule2_legacy_setting_is_inert():
    assert not cleanup_options({"cleanup_rule2": True}).rule2


def test_automatic_off_tracks_age_but_manual_can_remove():
    rt, journal, poll, exists, clock = setup()
    rt.automatic_enabled = False
    run(rt.async_observe(poll))
    assert rt.engine.snapshot()['offline_seconds'][MAC] == 11
    assert exists and journal.data is None
    coord = coordinator(rt)

    async def refresh():
        await rt.async_observe(poll)

    coord.async_refresh.side_effect = refresh
    clock.return_value = 12
    run(async_request_cleanup(coord))
    assert not exists and journal.data == {} and not rt.automatic_enabled
    assert rt._manual_task is None


def test_manual_permission_is_not_shared_with_other_tasks():
    rt, journal, poll, exists, _ = setup()
    rt.automatic_enabled = False
    coord = coordinator(rt)

    async def refresh():
        assert rt.manual_request_active
        await asyncio.create_task(rt.async_observe(poll))
        with pytest.raises(CleanupRequestError):
            await asyncio.create_task(async_request_cleanup(coord))
        assert exists and journal.data is None

    coord.async_refresh.side_effect = refresh
    run(async_request_cleanup(coord))
    assert rt._manual_task is None


def test_manual_cancel_clears_scope():
    rt, _, _, _, _ = setup()
    coord = coordinator(rt)
    coord.async_refresh.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        run(async_request_cleanup(coord))
    assert rt._manual_task is None


def test_manual_refresh_failure_reported():
    rt, _, _, _, _ = setup()
    coord = coordinator(rt)
    coord.last_update_success = False
    with pytest.raises(CleanupRequestError):
        run(async_request_cleanup(coord))
    assert rt._manual_task is None


def test_manual_still_simulates_when_automatic_off():
    rt, journal, poll, exists, _ = setup(simulation=True)
    rt.automatic_enabled = False
    coord = coordinator(rt)

    async def refresh():
        await rt.async_observe(poll)

    coord.async_refresh.side_effect = refresh
    run(async_request_cleanup(coord))
    assert exists and journal.data is None
    rt.registry_remove.assert_not_called()


def test_switch_preserves_age_and_other_preferences():
    rt, _, poll, _, _ = setup(simulation=True)
    coord = SimpleNamespace(cleanup_runtime=rt, _lock=asyncio.Lock(), _should_stop_polling=lambda: False)
    entry = SimpleNamespace(data={CONF_CLEANUP_REDISCOVERY: False, 'host': 'router'})
    hass = Mock()
    hass.config_entries.async_update_entry.side_effect = lambda entry, *, data: setattr(entry, 'data', data)
    run(rt.async_observe(poll))
    before = rt.engine.snapshot()
    run(async_set_automatic_cleanup(hass, coord, entry, False))
    run(async_set_automatic_cleanup(hass, coord, entry, True))
    assert entry.data == {CONF_CLEANUP_REDISCOVERY: False, CONF_CLEANUP_AUTOMATIC: True, 'host': 'router'}
    assert rt.engine.snapshot() == before and rt.automatic_enabled
    rt.refresh_evidence.assert_not_awaited()


def test_switch_save_failure_does_not_change_runtime():
    rt, _, _, _, _ = setup()
    coord = SimpleNamespace(cleanup_runtime=rt, _lock=asyncio.Lock(), _should_stop_polling=lambda: False)
    entry = SimpleNamespace(data={CONF_CLEANUP_AUTOMATIC: True})
    hass = Mock()
    hass.config_entries.async_update_entry.side_effect = OSError('save failed')
    with pytest.raises(OSError):
        run(async_set_automatic_cleanup(hass, coord, entry, False))
    assert rt.automatic_enabled


def test_switch_preferences_preserved_and_only_switch_changes_skip_reload():
    old = {'host': 'router'}
    new = preserve_cleanup_switches(old, {CONF_CLEANUP_AUTOMATIC: True, CONF_CLEANUP_REDISCOVERY: False})
    assert new == {**old, CONF_CLEANUP_AUTOMATIC: True, CONF_CLEANUP_REDISCOVERY: False}
    assert preserve_cleanup_switches({}, {})[CONF_CLEANUP_AUTOMATIC] is False
    assert cleanup_switches_only_change(old, new)
    assert not cleanup_switches_only_change(old, old)
    assert not cleanup_switches_only_change(old, {**new, 'host': 'new'})


def reload_setup():
    entry = SimpleNamespace(data={'host': 'router'}, options={}, pref_disable_polling=False,
                            pref_disable_new_entities=False, title='router', unique_id='mac',
                            version=1, minor_version=1)
    options = SimpleNamespace(rediscovery_allowed=True)
    engine = SimpleNamespace(options=options,
                             set_rediscovery_allowed=lambda value: setattr(options, 'rediscovery_allowed', value))
    rt = SimpleNamespace(automatic_enabled=False, engine=engine, notify_diagnostics=Mock())
    coordinator = SimpleNamespace(cleanup_runtime=rt, _lock=asyncio.Lock(), _should_stop_polling=lambda: False,
                                  cleanup_entry_data=dict(entry.data),
                                  cleanup_entry_metadata=cleanup_entry_metadata(entry))
    return entry, coordinator


@pytest.mark.parametrize('key,setter,values', [
    (CONF_CLEANUP_AUTOMATIC, async_set_automatic_cleanup, [True, False]),
    (CONF_CLEANUP_REDISCOVERY, async_set_rediscovery, [False, True]),
])
def test_listener_waits_for_setter_and_accepts_duplicate_callbacks(key, setter, values):
    async def scenario():
        entry, coordinator = reload_setup()
        tasks = []

        def update(entry, *, data):
            entry.data = data
            # Eager execution must suspend at the existing lock before inspecting runtime state.
            tasks.append(asyncio.Task(async_cleanup_update_only(coordinator, entry),
                                      loop=asyncio.get_running_loop(), eager_start=True))
            assert not tasks[-1].done()

        hass = SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=update))
        for value in values:
            await setter(hass, coordinator, entry, value)
            assert await tasks[-1] is True
            assert entry.data[key] is value
            assert await async_cleanup_update_only(coordinator, entry) is True
        assert len(tasks) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize('change', ['host', 'options', 'polling', 'runtime_mismatch', 'stopping'])
def test_real_configuration_changes_still_reload(change):
    async def scenario():
        entry, coordinator = reload_setup()
        if change == 'host':
            entry.data['host'] = 'another'
        elif change == 'options':
            entry.options['other'] = True
        elif change == 'polling':
            entry.pref_disable_polling = True
        elif change == 'runtime_mismatch':
            entry.data[CONF_CLEANUP_AUTOMATIC] = True
        else:
            coordinator._should_stop_polling = lambda: True
        assert await async_cleanup_update_only(coordinator, entry) is False

    asyncio.run(scenario())


ENTRY = "entry"
HARDWARE = "00:00:5e:00:53:02"
A = "02:11:22:33:44:55"
B = "06:11:22:33:44:55"
C = "0a:11:22:33:44:55"
ROLLOUT_SOURCE = PollEvidence(ROUTER, (HARDWARE, C), (), True, EMPTY, EMPTY, EMPTY)
OPTIONS = CleanupOptions(rule1=True, simulation=False, offline_seconds=10)


def client(mac, **kw):
    fields = dict(mac=mac, device_id=mac, owned_by_entry=True, client_only=True, restored_mesh=False,
                  customized=False, referenced=False, entity_ids=("device_tracker." + mac.replace(":", ""),))
    return RegistryClient(**(fields | kw))


ROUTER_CLIENT = client(ROUTER, client_only=False, entity_ids=("sensor.router",))
BASE = (ROUTER_CLIENT, client(HARDWARE), client(A), client(B), client(C))
REG = RegistryEvidence(ENTRY, BASE, True, ROUTER)


def proposals(source=ROLLOUT_SOURCE, registry=REG, options=OPTIONS):
    engine = CleanupEngine(options, max_gap_seconds=20)
    evidence = rollout_evidence(source, registry, ENTRY)
    engine.observe(evidence.observation, now=0)
    before = engine.observe(evidence.observation, now=10)
    assert not any(d.candidate for d in before.decisions)
    return engine.observe(evidence.observation, now=11)


def test_multiple_absent_local_mac_candidates_only():
    result = proposals()
    assert {d.mac for d in result.decisions if d.live_candidate} == {A, B}
    assert result.rule2_status == "disabled"


@pytest.mark.parametrize("patch", [
    {"owned_by_entry": False}, {"owned_by_entry": None}, {"client_only": False}, {"client_only": None},
    {"restored_mesh": True}, {"restored_mesh": None}, {"customized": True}, {"customized": None},
    {"referenced": True}, {"referenced": None}, {"entity_ids": ("sensor.client",)},
])
def test_no_unknown_registry_clearance_or_positive_veto_is_overridden(patch):
    entries = tuple(replace(c, **patch) if c.mac == A else c for c in BASE)
    result = proposals(registry=replace(REG, clients=entries))
    assert {d.mac for d in result.decisions if d.live_candidate} == {B}


@pytest.mark.parametrize("source", [
    replace(ROLLOUT_SOURCE, online=()), replace(ROLLOUT_SOURCE, status_reliable=False),
    replace(ROLLOUT_SOURCE, mesh=ProtectionRead()),
    replace(ROLLOUT_SOURCE, reservations=ProtectionRead()), replace(ROLLOUT_SOURCE, blocked=ProtectionRead()),
    replace(ROLLOUT_SOURCE, online=(HARDWARE, HARDWARE)), replace(ROLLOUT_SOURCE, offline=(C,)),
    replace(ROLLOUT_SOURCE, router_mac=B), replace(ROLLOUT_SOURCE, online=("bad",)),
])
def test_incomplete_or_inconsistent_source_never_authorizes(source):
    assert not any(d.candidate for d in proposals(source=source).decisions)


def test_empty_online_list_keeps_offline_timers_without_authorizing():
    engine = CleanupEngine(OPTIONS, max_gap_seconds=20)
    evidence = rollout_evidence(ROLLOUT_SOURCE, REG, ENTRY)
    engine.observe(evidence.observation, now=0)
    aged = engine.observe(evidence.observation, now=11)
    assert {d.mac for d in aged.decisions if d.live_candidate} == {A, B}
    held = engine.observe(rollout_evidence(replace(ROLLOUT_SOURCE, online=()), REG, ENTRY).observation, now=12)
    assert held.status == "ok"
    assert not held.decisions
    assert engine.snapshot()["offline_seconds"][A] == 11
    resumed = engine.observe(evidence.observation, now=13)
    assert {d.mac for d in resumed.decisions if d.live_candidate} == {A, B}


@pytest.mark.parametrize("field", ["mesh", "reservations", "blocked"])
def test_router_protection_sources_veto_target(field):
    result = proposals(source=replace(ROLLOUT_SOURCE, **{field: ProtectionRead((A,))}))
    assert {d.mac for d in result.decisions if d.live_candidate} == {B}


@pytest.mark.parametrize("registry", [
    replace(REG, complete=False), replace(REG, entry_id="foreign"), replace(REG, router_mac=B),
    replace(REG, clients=BASE[1:]), replace(REG, clients=BASE + (client(A),)),
    replace(REG, clients=BASE + (client("0e:11:22:33:44:55", entity_ids=BASE[2].entity_ids),)),
])
def test_registry_structure_required(registry):
    assert not any(d.candidate for d in proposals(registry=registry).decisions)


def test_legacy_or_fresh_configuration_cannot_implicitly_arm_generalization():
    assert cleanup_options({"cleanup_simulation": False, "cleanup_rule1": True}).simulation
    assert cleanup_options({"cleanup_observed_absence": "true", "cleanup_simulation": False}).simulation
    data = {"cleanup_observed_absence": True, "cleanup_simulation": False, "cleanup_automatic_enabled": True}
    prepared = prepare_rollout_preferences(data, {})
    assert prepared["cleanup_simulation"] is True and prepared["cleanup_automatic_enabled"] is False
    assert cleanup_options(prepared).simulation
    assert prepare_rollout_preferences(data, prepared) == data
    assert not cleanup_options(data).simulation
    assert prepare_rollout_preferences({**data, "cleanup_observed_absence": False}, data)["cleanup_simulation"]


def test_static_reference_clearance_is_explicit_and_needs_every_check():
    device = SimpleNamespace(id="device")
    entry = SimpleNamespace(entity_id="device_tracker.x", id="uuid")
    empty = Mock(return_value=[])
    assert positive_reference(device, [entry], [empty], [empty]) is None
    assert positive_reference(device, [entry], [empty], [empty], clear_static=True) is False
    failed = Mock(side_effect=RuntimeError("failure"))
    assert positive_reference(device, [entry], [empty], [failed], clear_static=True) is None
    assert positive_reference(device, [entry], [empty], [lambda _: None], clear_static=True) is None
    assert positive_reference(device, [entry], [], [empty], clear_static=True) is None
    assert positive_reference(device, [SimpleNamespace(entity_id="device_tracker.x")],
                              [empty], [empty], clear_static=True) is None
    assert positive_reference(device, [entry], [failed], [lambda x: [1] if x == "uuid" else []],
                              clear_static=True) is True


class Store:
    def __init__(self):
        self.data = None

    async def async_load(self):
        return deepcopy(self.data)

    async def async_save(self, data):
        self.data = deepcopy(data)


async def rollout_setup(*, options=OPTIONS, automatic=False, generalized=True, store=None, journal=None, clients=BASE):
    clock = Mock(return_value=0)
    store = store or Store()
    journal = journal or Store()
    persistence = CleanupPersistence(store)
    engine = await persistence.async_load(options, max_gap_seconds=20)
    exists = list(clients)

    def registry():
        return replace(REG, clients=tuple(exists))
    remove = Mock(side_effect=lambda plan: exists.remove(next(c for c in exists if c.mac == plan.mac)))
    rt = CleanupRuntime(
        engine, persistence, RemovalTransaction(journal, ENTRY), registry, ENTRY, Mock(), clock=clock,
        receipt_absent=Mock(side_effect=lambda plan: not any(c.mac == plan.mac for c in exists)),
        refresh_evidence=AsyncMock(return_value=ROLLOUT_SOURCE), registry_remove=remove,
        lifecycle_ok=Mock(return_value=True), after_removal=Mock(), platform_absent=Mock(return_value=True),
        automatic_enabled=automatic, generalized=generalized, persisted_discovery=True,
        field_preview=True, preview_registry=registry,
    )
    rt.requested_simulation = options.simulation
    poll = Mock(continuity=0)
    poll.evidence.return_value = ROLLOUT_SOURCE
    await rt.async_start()
    await rt.async_observe(poll)
    clock.return_value = 11
    return SimpleNamespace(rt=rt, store=store, journal=journal, exists=exists, poll=poll, clock=clock)


def manual(c):
    return run(c.rt.async_manual_refresh(lambda: c.rt.async_observe(c.poll)))


def test_general_manual_drains_multiple_clients_in_one_cycle_and_preserves_history():
    c = run(rollout_setup())
    run(c.rt.async_observe(c.poll))
    c.rt.registry_remove.assert_not_called()
    assert c.rt.preview["generalized_cleanup"]["candidates"] == 2
    assert manual(c).removed == 2
    assert c.rt.preview["generalized_cleanup"]["candidates"] == 0
    assert c.journal.data == {}
    assert c.rt.is_discovery_excluded(A) and c.rt.is_discovery_excluded(B)
    assert c.rt.diagnostics.cleaned_clients == 2 and c.rt.diagnostics.excluded_clients == 2
    assert {x.mac for x in c.exists} == {ROUTER, HARDWARE, C}
    assert not c.rt.qualification.live
    assert c.rt.refresh_evidence.await_count == 2
    assert c.rt.registry_remove.call_count == 2
    assert manual(c).removed == 0


def test_automatic_batch_notifies_once_and_no_router_writes():
    c = run(rollout_setup(automatic=True))
    c.rt.notifier = Mock()
    run(c.rt.async_observe(c.poll))
    assert c.rt.registry_remove.call_count == 2
    assert c.rt.diagnostics.cleaned_clients == 2
    c.rt.notifier.assert_called_once()
    assert c.rt.notifier.call_args.args[0].removed == 2
    c.clock.return_value += 1
    run(c.rt.async_observe(c.poll))
    assert c.rt.registry_remove.call_count == 2
    c.rt.notifier.assert_called_once()


@pytest.mark.parametrize("options,generalized,automatic", [
    (replace(OPTIONS, simulation=True), True, True), (OPTIONS, False, True),
    (replace(OPTIONS, rule1=False), True, True),
])
def test_simulation_disabled_rule_or_unaccepted_policy_never_mutate(options, generalized, automatic):
    c = run(rollout_setup(options=options, generalized=generalized, automatic=automatic))
    assert manual(c).removed == 0
    c.rt.registry_remove.assert_not_called()
    c.rt.refresh_evidence.assert_not_awaited()


@pytest.mark.parametrize("change", ["online", "reference", "unknown", "entity", "policy", "failure", "protection"])
def test_fresh_revalidation_rejects_changed_target_or_authorization(change):
    c = run(rollout_setup())

    async def refresh():
        assert c.journal.data["phase"] == "intent"
        if change == "online":
            return replace(ROLLOUT_SOURCE, online=ROLLOUT_SOURCE.online + (A,))
        if change == "protection":
            return replace(ROLLOUT_SOURCE, mesh=ProtectionRead())
        if change in ("reference", "unknown", "entity"):
            patch = {"referenced": True} if change == "reference" else (
                {"referenced": None} if change == "unknown" else {"entity_ids": ("device_tracker.changed",)})
            c.exists[:] = [replace(x, **patch) if x.mac == A else x for x in c.exists]
        if change == "policy":
            c.rt.generalized = False
        if change == "failure":
            raise OSError("read failure")
        return ROLLOUT_SOURCE

    c.rt.refresh_evidence.side_effect = refresh
    assert manual(c).status == "removal_vetoed"
    c.rt.registry_remove.assert_not_called()
    assert c.journal.data == {} and c.rt.diagnostics.cleaned_clients == 0


def test_reconnect_resets_interval_and_failed_source_breaks_continuity():
    c = run(rollout_setup())
    c.poll.evidence.return_value = replace(ROLLOUT_SOURCE, online=ROLLOUT_SOURCE.online + (A, B))
    run(c.rt.async_observe(c.poll))
    c.poll.evidence.return_value = ROLLOUT_SOURCE
    c.clock.return_value = 12
    assert manual(c).removed == 0
    c.clock.return_value = 23
    c.poll.evidence.return_value = replace(ROLLOUT_SOURCE, blocked=ProtectionRead())
    assert manual(c).removed == 0
    c.clock.return_value = 24
    c.poll.evidence.return_value = ROLLOUT_SOURCE
    assert manual(c).removed == 0
    c.rt.registry_remove.assert_not_called()


@pytest.mark.parametrize("generalized", [False, True])
def test_persisted_exclusion_survives_reload_without_local_trial_and_only_releases_on_positive_online(generalized):
    c = run(rollout_setup())
    assert manual(c).removed == 2
    clients = tuple(c.exists)
    opts = replace(OPTIONS, rule1=False, simulation=True, rediscovery_allowed=False)
    after = run(rollout_setup(options=opts, generalized=generalized, store=c.store, journal=c.journal, clients=clients))
    assert after.rt.diagnostics.cleaned_clients == 2 and after.rt.is_discovery_excluded(A)
    after.poll.evidence.return_value = replace(ROLLOUT_SOURCE, online=ROLLOUT_SOURCE.online + (A,))
    run(after.rt.async_observe(after.poll))
    assert after.rt.is_discovery_excluded(A)
    after.rt.engine.set_rediscovery_allowed(True)
    after.poll.evidence.return_value = ROLLOUT_SOURCE
    run(after.rt.async_observe(after.poll))
    assert after.rt.is_discovery_excluded(A)
    after.poll.evidence.return_value = replace(ROLLOUT_SOURCE, online=ROLLOUT_SOURCE.online + (A,))
    run(after.rt.async_observe(after.poll))
    assert not after.rt.is_discovery_excluded(A)
    assert after.store.data["suppressed"] == [B] and after.store.data["cleaned"] == [A, B]
    after.rt.registry_remove.assert_not_called()


def test_positive_only_never_proposes_a_removal_even_if_rule1_is_enabled():
    engine = CleanupEngine(OPTIONS, max_gap_seconds=20)
    engine.record_confirmed_removal(A)
    evidence = rollout_evidence(ROLLOUT_SOURCE, replace(REG, clients=tuple(c for c in BASE if c.mac != A)),
                                ENTRY, positive_only=True)
    engine.observe(evidence.observation, now=0)
    assert not engine.observe(evidence.observation, now=11).decisions
    assert engine.is_suppressed(A)


def test_second_candidate_reconnect_stops_batch_and_preserves_first_receipt():
    from custom_components.tplink_router.cleanup_runtime import format_report

    c = run(rollout_setup())
    c.rt.refresh_evidence.side_effect = [ROLLOUT_SOURCE, replace(ROLLOUT_SOURCE, online=ROLLOUT_SOURCE.online + (B,))]
    report = manual(c)
    assert report.removed == 1 and report.status == "removal_vetoed"
    assert c.rt.registry_remove.call_count == 1
    assert c.rt.diagnostics.cleaned_clients == 1 and c.rt.is_discovery_excluded(A)
    assert {x.mac for x in c.exists} == {ROUTER, HARDWARE, B, C}
    assert c.journal.data == {}
    _, body = format_report(report)
    assert "1 device(s) removed" in body and "could not be completed" in body


def test_second_candidate_transaction_failure_keeps_first_confirmed_count_and_holds_target():
    c = run(rollout_setup())
    original = c.rt.registry_remove.side_effect

    def remove(plan):
        if plan.mac == B:
            raise OSError("second removal failed")
        original(plan)

    c.rt.registry_remove.side_effect = remove
    report = manual(c)
    assert report.removed == 1 and report.status == "observation_or_storage_error"
    assert c.rt.diagnostics.cleaned_clients == 1
    assert c.rt.is_discovery_excluded(A) and c.rt.is_discovery_held(B)
    assert c.journal.data["phase"] == "intent"
    assert c.journal.data["plan"]["mac"] == B
    assert c.rt.manual_cleanup_blocked


def test_batch_age_limit_stops_before_next_transaction():
    c = run(rollout_setup())

    def elapsed(plan):
        c.clock.return_value = 32

    c.rt.after_removal.side_effect = elapsed
    report = manual(c)
    assert report.removed == 1 and report.status == "removal_committed"
    assert c.rt.refresh_evidence.await_count == 1
    assert c.rt.registry_remove.call_count == 1
    assert c.journal.data == {}


def test_other_candidate_online_during_refresh_loses_old_decision():
    c = run(rollout_setup())
    c.rt.refresh_evidence.side_effect = [replace(ROLLOUT_SOURCE, online=ROLLOUT_SOURCE.online + (B,)), ROLLOUT_SOURCE]
    report = manual(c)
    assert report.removed == 1
    assert {x.mac for x in c.exists} == {ROUTER, HARDWARE, B, C}
    assert c.rt.preview["generalized_cleanup"]["candidates"] == 0
    assert B not in c.rt.engine.snapshot()["offline_seconds"]
    assert c.rt.refresh_evidence.await_count == 1
    c.rt.refresh_evidence.side_effect = None
    c.clock.return_value += 1
    assert manual(c).removed == 0
    assert c.rt.engine.snapshot()["offline_seconds"][B] == 0
    c.clock.return_value += 11
    assert manual(c).removed == 1


def test_simulation_candidate_count_is_preserved():
    c = run(rollout_setup(options=replace(OPTIONS, simulation=True)))
    assert manual(c).candidates == 2
    assert c.rt.preview["generalized_cleanup"]["candidates"] == 2
    c.rt.registry_remove.assert_not_called()


@pytest.mark.parametrize("generalized", [False, True])
@pytest.mark.parametrize("rediscovery", [False, True])
def test_partial_protection_read_allows_only_positive_rediscovery(generalized, rediscovery):
    c = run(rollout_setup())
    assert manual(c).removed == 2
    opts = replace(OPTIONS, rule1=True, rediscovery_allowed=rediscovery)
    after = run(rollout_setup(options=opts, generalized=generalized, store=c.store, journal=c.journal,
                              clients=tuple(c.exists)))
    after.poll.evidence.return_value = replace(
        ROLLOUT_SOURCE, online=ROLLOUT_SOURCE.online + (A,), mesh=ProtectionRead(),
    )
    run(after.rt.async_observe(after.poll))
    assert after.rt.is_discovery_excluded(A) is not rediscovery
    assert after.rt.is_discovery_excluded(B)
    assert after.rt.diagnostics.cleaned_clients == 2
    after.rt.registry_remove.assert_not_called()
    if rediscovery:
        assert after.store.data["suppressed"] == [B]


def test_positive_only_partial_evidence_never_authorizes_removal():
    source = replace(ROLLOUT_SOURCE, online=ROLLOUT_SOURCE.online + (A,), mesh=ProtectionRead())
    evidence = rollout_evidence(source, REG, ENTRY, positive_only=True)
    assert evidence.observation.reliable and not evidence.observation.protection_complete
    assert not evidence.observation.known and not evidence.observation.offline and not evidence.observation.uncertain
    assert not rollout_evidence(source, REG, ENTRY).observation.reliable


@pytest.mark.parametrize("positive", [True, False])
def test_startup_conflict_recovers_only_on_positive_protection(positive):
    c = run(rollout_setup())
    assert manual(c).removed == 2
    # A protected client was recreated while its exclusion remained stored.
    opts = replace(OPTIONS, rediscovery_allowed=False)
    after = run(rollout_setup(options=opts, generalized=True, store=c.store, journal=c.journal,
                              clients=tuple(c.exists) + (client(A),)))
    assert after.rt.status == "exclusion_registry_review"
    after.poll.evidence.return_value = replace(
        ROLLOUT_SOURCE, reservations=ProtectionRead((A,)) if positive else EMPTY, mesh=ProtectionRead(),
    )
    run(after.rt.async_observe(after.poll))
    assert after.rt.manual_cleanup_blocked is not positive
    assert after.rt.is_discovery_excluded(A) is not positive
    assert after.rt.is_discovery_excluded(B)
    assert after.rt.diagnostics.cleaned_clients == 2
    after.rt.registry_remove.assert_not_called()
    if positive:
        assert after.store.data["suppressed"] == [B]
        assert after.rt.status == "waiting_for_poll"


def test_reconciliation_storage_failure_remains_blocked():
    c = run(rollout_setup())
    assert manual(c).removed == 2
    opts = replace(OPTIONS, rediscovery_allowed=False)
    after = run(rollout_setup(options=opts, store=c.store, journal=c.journal,
                              clients=tuple(c.exists) + (client(A),)))
    assert after.rt.manual_cleanup_blocked
    after.poll.evidence.return_value = replace(
        ROLLOUT_SOURCE, reservations=ProtectionRead((A,)), mesh=ProtectionRead(),
    )
    after.rt.persistence.async_save = AsyncMock(side_effect=OSError("save failure"))
    run(after.rt.async_observe(after.poll))
    assert after.rt.status == "observation_or_storage_error"
    assert after.rt.is_discovery_excluded(A)
    assert after.rt.manual_cleanup_blocked
    after.rt.registry_remove.assert_not_called()


def test_invalid_observation_does_not_report_zero_eligible_candidates():
    c = run(rollout_setup())
    c.poll.evidence.return_value = replace(ROLLOUT_SOURCE, mesh=ProtectionRead())
    report = manual(c)
    assert report.candidates is None and report.removed == 0
    assert "candidates" not in c.rt.preview["generalized_cleanup"]


PREVIEW_ROUTER_CLIENT = replace(
    CLIENT, mac=ROUTER, device_id="router", entity_ids=("sensor.router",), client_only=False,
)
OTHER = "06:11:22:33:44:55"
OTHER_CLIENT = replace(CLIENT, mac=OTHER, device_id="other", entity_ids=("device_tracker.other",))


def preview_evidence(*clients):
    return RegistryEvidence("entry", (PREVIEW_ROUTER_CLIENT, *clients), True, ROUTER)


def test_comparison_distinguishes_online_inactive_missing_and_protected():
    local_mesh = replace(CLIENT, mac="0a:11:22:33:44:55", device_id="mesh", restored_mesh=True,
                         entity_ids=("device_tracker.mesh",))
    source = replace(SOURCE, online=(MAC,), offline=(), reservations=ProtectionRead((OTHER,)))
    result = summarize_registry_comparison(source, preview_evidence(CLIENT, OTHER_CLIENT, local_mesh), "entry")
    assert result == {"status": "unqualified", "known_client_devices": 2, "known_local_mac_clients": 2,
                      "known_local_mac_online": 1, "known_local_mac_inactive": 0, "known_local_mac_missing": 1,
                      "missing_local_mac_protected": 1, "missing_local_mac_without_observed_veto": 0,
                      "unknown_protection_sources": 0}


def test_unknown_clearance_not_eligibility():
    source = replace(SOURCE, offline=(MAC,), mesh=ProtectionRead())
    result = summarize_registry_comparison(
        source, preview_evidence(CLIENT, replace(OTHER_CLIENT, referenced=None)), "entry",
    )
    assert result["known_local_mac_inactive"] == 1
    assert result["known_local_mac_missing"] == 1
    assert result["missing_local_mac_without_observed_veto"] == 1
    assert result["unknown_protection_sources"] == 1 and result["status"] == "unqualified"


@pytest.mark.parametrize("registry", [
    RegistryEvidence("entry"), preview_evidence(CLIENT, CLIENT),
    replace(preview_evidence(CLIENT), entry_id="foreign"),
    replace(preview_evidence(CLIENT), router_mac=OTHER),
    RegistryEvidence("entry", (CLIENT,), True, ROUTER),
])
def test_invalid_registry_comparison_is_unknown(registry):
    assert summarize_registry_comparison(SOURCE, registry, "entry") == {"status": "unavailable"}


def test_setup_identity_uses_registered_router_not_entry_unique_id():
    coord = SimpleNamespace(
        status=SimpleNamespace(lan_macaddr=ROUTER),
        device_info_kwargs={"identifiers": {("tplink_router", ROUTER)}},
    )
    devices = Mock()
    devices.async_get_devices.return_value = [
        SimpleNamespace(config_entry_id="entry", connections={("mac", ROUTER)}),
    ]
    assert setup_router_mac(coord, devices, "entry") == ROUTER
    coord.status.lan_macaddr = OTHER
    assert setup_router_mac(coord, devices, "entry") is None
    coord.status.lan_macaddr = ROUTER
    devices.async_get_devices.return_value = []
    assert setup_router_mac(coord, devices, "entry") is None


def test_field_comparison_does_not_authorize_decisions_or_writes():
    rt, journal, poll, exists, _ = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    rt.preview_registry = Mock(return_value=preview_evidence(CLIENT, OTHER_CLIENT))
    run(rt.async_observe(poll))
    assert rt.preview["registry_comparison"]["known_local_mac_missing"] == 1
    assert rt.evaluation is None and rt.report().candidates is None
    assert exists and journal.data is None
    rt.registry_remove.assert_not_called()
    rt.persistence.async_save.assert_not_awaited()
    rt.preview_registry.side_effect = OSError("registry error")
    run(rt.async_observe(poll))
    assert rt.preview["registry_comparison"] == {"status": "unavailable"}
    assert rt.status == "unqualified_observation"


def indicative_entity(**kwargs):
    fields = dict(domain="device_tracker", entity_category="diagnostic", name=None, icon=None,
                  area_id=None, labels=set(), aliases=set(), categories={}, disabled_by=None, hidden_by=None,
                  options={"conversation": {"should_expose": False}})
    return SimpleNamespace(**{**fields, **kwargs})


def indicative_device(**kwargs):
    return SimpleNamespace(**{**dict(name_by_user=None, area_id=None, labels=set(), disabled_by=None), **kwargs})


@pytest.mark.parametrize("item", [
    indicative_entity(), indicative_entity(domain="sensor"),
    indicative_entity(domain="device_tracker", entity_category=None),
])
def test_core_default_non_exposure_is_not_a_positive_customization(item):
    assert not _customized(indicative_device(), [item])


@pytest.mark.parametrize("item", [
    indicative_entity(options={"conversation": {"should_expose": True}}),
    indicative_entity(options={"conversation": {"should_expose": 0}}),
    indicative_entity(options={"conversation": {"should_expose": False, "other": True}}),
    indicative_entity(options={"conversation": {"should_expose": False}, "other": {}}),
    indicative_entity(domain="switch", entity_category=None), indicative_entity(name="My device"),
    indicative_entity(hidden_by="user"),
])
def test_other_options_and_user_customizations_still_protect(item):
    assert _customized(indicative_device(), [item])


def test_device_customization_still_protects():
    assert _customized(indicative_device(area_id="area"), [indicative_entity()])


def simulation():
    return FieldSimulation(CleanupOptions(rule1=True, simulation=False, offline_seconds=10), 20)


def sample():
    return replace(SOURCE, online=(ROUTER,), offline=())


def registry():
    return preview_evidence(replace(CLIENT, customized=None, referenced=None))


def test_missing_duration_is_indicative_and_reconnect_resets_it():
    sim = simulation()
    assert sim.observe(sample(), registry(), "entry", 0) == {
        "status": "indicative", "candidates": 0, "waiting": 1, "longest_seconds": 0,
    }
    assert sim.observe(sample(), registry(), "entry", 10)["candidates"] == 0
    assert sim.observe(sample(), registry(), "entry", 11)["candidates"] == 1
    assert sim.observe(replace(sample(), online=(ROUTER, MAC)), registry(), "entry", 12)["waiting"] == 0
    result = sim.observe(sample(), registry(), "entry", 13)
    assert result["candidates"] == 0 and result["longest_seconds"] == 0


@pytest.mark.parametrize("change", [
    {"customized": True}, {"referenced": True}, {"owned_by_entry": None}, {"client_only": False},
    {"restored_mesh": True},
])
def test_positive_veto_or_unknown_identity_still_prevents_indicative_candidate(change):
    sim = simulation()
    reg = preview_evidence(replace(CLIENT, **change))
    sim.observe(sample(), reg, "entry", 0)
    result = sim.observe(sample(), reg, "entry", 11)
    assert result["candidates"] == 0 and result["waiting"] == 0


@pytest.mark.parametrize("bad", [PollEvidence(), replace(sample(), blocked=ProtectionRead())])
def test_incomplete_capture_resets_indicative_age(bad):
    sim = simulation()
    sim.observe(sample(), registry(), "entry", 0)
    assert sim.observe(bad, registry(), "entry", 11) == {"status": "unavailable"}
    assert sim.observe(sample(), registry(), "entry", 12)["longest_seconds"] == 0


def test_empty_online_list_keeps_indicative_age():
    sim = simulation()
    sim.observe(sample(), registry(), "entry", 0)
    assert sim.observe(sample(), registry(), "entry", 11)["candidates"] == 1
    held = sim.observe(replace(sample(), online=()), registry(), "entry", 12)
    assert held["status"] == "indicative" and held["candidates"] == 0
    assert held["longest_seconds"] == 11
    assert sim.observe(sample(), registry(), "entry", 13)["candidates"] == 1


def test_reservation_and_gap_prevent_candidate():
    sim = simulation()
    source = replace(sample(), reservations=ProtectionRead((MAC,)))
    sim.observe(source, registry(), "entry", 0)
    assert sim.observe(source, registry(), "entry", 11)["waiting"] == 0
    assert sim.observe(sample(), registry(), "entry", 32)["longest_seconds"] == 0


def test_runtime_shadow_report_is_not_real_eligibility_and_never_mutates():
    rt, journal, poll, exists, clock = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    rt.preview_registry = Mock(return_value=preview_evidence(CLIENT, OTHER_CLIENT))
    rt.field_simulation = FieldSimulation(rt.engine.options, rt.engine.max_gap_seconds)
    poll.evidence.return_value = sample()
    clock.return_value = 0
    run(rt.async_observe(poll))
    clock.return_value = 11
    run(rt.async_observe(poll))
    report = rt.report()
    assert report.candidates is None and report.indicative_candidates == 2 and report.simulation
    assert rt.evaluation is None and rt.engine.snapshot()["offline_seconds"] == {}
    assert journal.data is None and exists and not rt.qualification.live
    rt.registry_remove.assert_not_called()
    rt.refresh_evidence.assert_not_awaited()
    rt.persistence.async_save.assert_not_awaited()
    _, body = format_report(report)
    assert "Indicative simulation of removal of 2" in body and "Assuming complete" in body
    rt.invalidate()
    clock.return_value = 12
    run(rt.async_observe(poll))
    assert rt.report().indicative_candidates == 0


def test_raw_capture_reports_counts_but_never_qualifies_sources():
    source = replace(SOURCE, online=("00:11:22:33:44:55",), offline=(MAC, "00:11:22:33:44:66"),
                     mesh=ProtectionRead())
    assert summarize_capture(source) == {
        "status": "unqualified", "reported_online": 1, "reported_inactive": 2,
        "reported_local_mac_inactive": 1, "mesh_records": None,
        "reservation_records": 0, "blocked_records": 0,
    }
    assert summarize_capture(PollEvidence()) == {"status": "unavailable"}


def test_field_preview_cannot_invoke_engine_or_removal_and_clears_on_failure():
    rt, journal, poll, exists, _ = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    before = rt.engine.snapshot()
    run(rt.async_observe(poll))
    assert rt.preview["reported_local_mac_inactive"] == 1
    assert rt.status == "unqualified_observation"
    assert rt.engine.snapshot() == {**before, "offline_seconds": {}} and rt.evaluation is None
    assert exists and journal.data is None
    rt.registry_remove.assert_not_called()
    rt.refresh_evidence.assert_not_awaited()
    rt.persistence.async_save.assert_not_awaited()
    rt.invalidate()
    assert rt.preview is None
