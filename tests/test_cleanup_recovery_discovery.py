import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.tplink_router.cleanup_discovery import client_discovery_allowed, registry_exclusions_clear
from custom_components.tplink_router.cleanup_removal import RemovalPlan
from custom_components.tplink_router.cleanup_runtime import CleanupQualification, CleanupRuntime
from custom_components.tplink_router.cleanup_transaction import PendingRemoval, RemovalTransaction
from custom_components.tplink_router.client_cleanup import CleanupEngine, CleanupOptions, Observation


MAC = "02:11:22:33:44:55"
OTHER = "06:11:22:33:44:55"
ROUTER = "00:00:5e:00:53:01"
PLAN = RemovalPlan("entry", MAC, "device", ("device_tracker.old",))


class MemoryJournal:
    def __init__(self, phase):
        self.data = PendingRemoval(PLAN, phase).dump() if phase else None

    async def async_load(self):
        return deepcopy(self.data)

    async def async_save(self, data):
        self.data = deepcopy(data)


def setup(phase=None, *, absent=True, state=None):
    journal = MemoryJournal(phase)
    engine = CleanupEngine(CleanupOptions(), max_gap_seconds=120, state=state)
    persistence = Mock(async_save=AsyncMock())
    read_registry = Mock(return_value=SimpleNamespace(complete=True, entry_id="entry", clients=()))
    runtime = CleanupRuntime(engine, persistence, RemovalTransaction(journal, "entry"), read_registry,
                             "entry", Mock(), receipt_absent=Mock(return_value=absent),
                             exclusions_clear=Mock(return_value=True), clock=lambda: 0)
    return runtime, journal


def run(coro):
    return asyncio.run(coro)


def test_verified_receipt_is_committed_before_journal_clear():
    runtime, journal = setup("removed")

    async def save(engine):
        assert journal.data["phase"] == "removed"
        assert engine.is_suppressed(MAC)

    runtime.persistence.async_save.side_effect = save
    run(runtime.async_start())
    assert runtime.status == "waiting_for_poll"
    assert runtime.engine.diagnostics.cleaned_clients == 1
    assert journal.data == {}
    runtime.persistence.async_save.assert_awaited_once()
    run(runtime.async_start())
    runtime.persistence.async_save.assert_awaited_once()


def test_receipt_recovery_idempotent_after_prior_state_save():
    runtime, journal = setup("removed", state={"offline_seconds": {}, "suppressed": [MAC], "cleaned": [MAC]})
    run(runtime.async_start())
    assert runtime.engine.diagnostics.cleaned_clients == 1
    assert runtime.engine.diagnostics.excluded_clients == 1
    assert journal.data == {}


@pytest.mark.parametrize("phase,absent", [("intent", True), ("removed", False)])
def test_ambiguous_intent_or_reappearing_registry_stays_pending(phase, absent):
    runtime, journal = setup(phase, absent=absent)
    run(runtime.async_start())
    assert runtime.status == "pending_removal_review"
    assert journal.data["phase"] == phase
    assert not runtime.engine.is_suppressed(MAC)
    runtime.persistence.async_save.assert_not_awaited()


def test_receipt_storage_failure_keeps_receipt():
    runtime, journal = setup("removed")
    runtime.persistence.async_save.side_effect = OSError("save failed")
    run(runtime.async_start())
    assert runtime.status == "startup_evidence_error"
    assert journal.data["phase"] == "removed"
    assert not runtime.is_discovery_excluded(MAC)


def test_startup_checks_orphan_conflicts_in_existing_exclusions():
    runtime, _ = setup(state={"offline_seconds": {}, "suppressed": [MAC], "cleaned": [MAC]})
    runtime.exclusions_clear.return_value = False
    run(runtime.async_start())
    assert runtime.status == "exclusion_registry_review"


def test_discovery_gate_requires_qualification_and_durable_exclusion():
    runtime, _ = setup("removed")
    run(runtime.async_start())
    assert not runtime.is_discovery_excluded(MAC)
    runtime.qualification = CleanupQualification(discovery=True)
    assert runtime.is_discovery_excluded("02-11-22-33-44-55")
    assert not runtime.is_discovery_excluded(OTHER)
    runtime.engine.record_confirmed_removal(OTHER)
    assert not runtime.is_discovery_excluded(OTHER)


def test_discovery_policy_allows_release_only_after_durable_update():
    runtime, _ = setup("removed")
    run(runtime.async_start())
    runtime.qualification = CleanupQualification(discovery=True)
    runtime.engine.observe(Observation(online=[MAC], reliable=True), now=1)
    assert not runtime.engine.is_suppressed(MAC)
    assert runtime.is_discovery_excluded(MAC)
    runtime._saved_exclusions = runtime._exclusions()
    assert not runtime.is_discovery_excluded(MAC)


def test_switch_off_does_not_release_on_reconnection():
    runtime, _ = setup("removed")
    run(runtime.async_start())
    runtime.qualification = CleanupQualification(discovery=True)
    runtime.engine.set_rediscovery_allowed(False)
    runtime.engine.observe(Observation(online=[MAC], reliable=True), now=1)
    assert runtime.is_discovery_excluded(MAC)
    assert runtime.engine.is_suppressed(MAC)


def coordinator():
    runtime, _ = setup("removed")
    run(runtime.async_start())
    runtime.qualification = CleanupQualification(discovery=True)
    return SimpleNamespace(cleanup_runtime=runtime, status=SimpleNamespace(lan_macaddr=ROUTER),
                           mesh_nodes=[], reservations=[], blocked_devices=[])


def test_shared_filter_keeps_excluded_mac_out_and_new_mac_in():
    coord = coordinator()
    assert not client_discovery_allowed(coord, MAC)
    assert client_discovery_allowed(coord, OTHER)
    assert client_discovery_allowed(SimpleNamespace(), MAC)


@pytest.mark.parametrize("source", ["mesh_nodes", "reservations", "blocked_devices"])
def test_positive_protection_overrides_filter_without_erasing_history(source):
    coord = coordinator()
    setattr(coord, source, [SimpleNamespace(macaddr=MAC)])
    assert client_discovery_allowed(coord, MAC)
    assert coord.cleanup_runtime.engine.is_suppressed(MAC)


def test_router_identity_is_never_hidden():
    coord = coordinator()
    coord.status.lan_macaddr = MAC
    assert client_discovery_allowed(coord, MAC)


@pytest.mark.parametrize("suffix", [MAC, "blocked_" + MAC, MAC + "_rssi", "mesh_" + MAC])
def test_orphan_entry_detected_even_if_renamed_or_disabled(suffix):
    devices = Mock()
    devices.async_get_devices.return_value = []
    entry = SimpleNamespace(config_entry_id="entry", platform="tplink_router",
                            unique_id="entry_tplink_router_" + suffix,
                            entity_id="sensor.renamed", disabled_by="integration")
    assert not registry_exclusions_clear(devices, [entry], "entry", [MAC])
    assert registry_exclusions_clear(devices, [entry], "entry", [OTHER])
    assert registry_exclusions_clear(devices, [replace_entry(entry, config_entry_id="foreign")], "entry", [MAC])


def replace_entry(entry, **kwargs):
    return SimpleNamespace(**(vars(entry) | kwargs))


def test_device_reappearance_conflicts_even_without_entity():
    devices = Mock()
    devices.async_get_devices.return_value = [object()]
    assert not registry_exclusions_clear(devices, [], "entry", [MAC])


@pytest.mark.parametrize("invalid", ["00:11:22:33:44:55", "03:11:22:33:44:55", "bad", "02-11-22-33-44-55"])
def test_receipt_identity_rejects_noncanonical_or_nonlocal(invalid):
    engine = CleanupEngine(CleanupOptions(), max_gap_seconds=60)
    with pytest.raises(ValueError):
        engine.record_confirmed_removal(invalid)


def test_running_storage_error_retains_durable_discovery_filter():
    runtime, _ = setup("removed")
    run(runtime.async_start())
    runtime.qualification = CleanupQualification(discovery=True)
    runtime._block("observation_or_storage_error")
    assert runtime.is_discovery_excluded(MAC)


def test_positive_reference_uses_device_entity_and_registry_ids():
    from custom_components.tplink_router.cleanup_references import positive_reference

    device = SimpleNamespace(id="device", composite_device_id="legacy")
    entry = SimpleNamespace(entity_id="device_tracker.renamed", id="registry-uuid")
    for key in (device.id, device.composite_device_id):
        assert positive_reference(device, [entry], [lambda x: [1] if x == key else []], []) is True
    for key in (entry.entity_id, entry.id):
        assert positive_reference(device, [entry], [], [lambda x: [1] if x == key else []]) is True


def test_missing_or_failed_static_reference_checks_are_not_clearance():
    from custom_components.tplink_router.cleanup_references import positive_reference

    device = SimpleNamespace(id="device")
    entry = SimpleNamespace(entity_id="sensor.client")
    failed = Mock(side_effect=RuntimeError("not available"))
    assert positive_reference(device, [entry], [failed], [lambda _: []]) is None
    assert positive_reference(device, [entry], [], [failed, lambda _: [1]]) is True
