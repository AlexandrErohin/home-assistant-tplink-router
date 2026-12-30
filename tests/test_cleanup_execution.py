import asyncio
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.tplink_router.cleanup_observation import (
    PollEvidence, ProtectionRead, RegistryClient, RegistryEvidence,
)
from custom_components.tplink_router.cleanup_refresh import capture_removal_evidence
from custom_components.tplink_router.cleanup_runtime import CleanupQualification, CleanupRuntime
from custom_components.tplink_router.cleanup_transaction import RemovalTransaction
from custom_components.tplink_router.client_cleanup import CleanupEngine, CleanupOptions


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
    registry = lambda: RegistryEvidence("entry", tuple(exists), True, ROUTER)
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


def test_failed_intent_save_does_not_hide_unremoved_client():
    rt, journal, poll, exists, _ = setup()
    journal.async_save = AsyncMock(side_effect=OSError("intent failed"))
    run(rt.async_observe(poll))
    assert exists and not rt.is_discovery_excluded(MAC)
    rt.registry_remove.assert_not_called()
    rt.refresh_evidence.assert_not_awaited()
