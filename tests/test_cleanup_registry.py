"""Cleanup tests for cleanup_registry."""

import asyncio
import sys
from copy import deepcopy
from dataclasses import replace
from functools import partial
from types import SimpleNamespace, ModuleType
from unittest.mock import Mock, AsyncMock
from enum import Enum

import pytest

from custom_components.tplink_router.cleanup_registry import (
    RegistryDeletion,
    RemovalPlan,
    PendingRemoval,
    RemovalTransaction,
    _customized,
    entity_id_customization,
    create_reference_reader,
    client_discovery_allowed,
    registry_exclusions_clear,
    CleanupPlatformCaches,
    platform_entities_absent,
    register_client_cache,
)
from custom_components.tplink_router.cleanup_runtime import CleanupQualification, CleanupRuntime
from custom_components.tplink_router.client_cleanup import CleanupEngine, CleanupOptions, Observation
from test_cleanup_runtime import CLIENT, SOURCE, setup


ROUTER = "00:00:5e:00:53:01"
WIFI_KEYS = ("signal",)
PLAN = RemovalPlan("entry", "02:11:22:33:44:55", "dev", ("device_tracker.client", "sensor.signal"))


class MemoryJournal:
    def __init__(self):
        self.data = None
        self.fail_phase = None
        self.on_save = None

    async def async_load(self):
        return deepcopy(self.data)

    async def async_save(self, data):
        if self.fail_phase == data.get("phase") and self.fail_phase is not None:
            raise OSError("save failed")
        self.data = deepcopy(data)
        if self.on_save:
            self.on_save()

    async def async_remove(self):
        self.data = None


def run(coro):
    return asyncio.run(coro)


def setup_registry():
    device = SimpleNamespace(id=PLAN.device_id, config_entry_id=PLAN.entry_id, is_composite_device=False,
                             composite_device_id=None, identifiers=set(), connections={("mac", PLAN.mac)},
                             via_device_id=None, name_by_user=None, area_id=None, labels=set(), disabled_by=None)
    devices = {PLAN.device_id: device}
    entities = {
        item: SimpleNamespace(
            entity_id=item, config_entry_id=PLAN.entry_id, platform="tplink_router",
            disabled_by="integration" if item.startswith("sensor.") else None,
        )
        for item in PLAN.entity_ids
    }
    for entity in entities.values():
        entity.domain = entity.entity_id.split(".")[0]
        suffix = PLAN.mac if entity.domain == "device_tracker" else PLAN.mac + "_signal"
        entity.unique_id = f"{PLAN.entry_id}_tplink_router_{suffix}"
        entity.name = entity.icon = entity.area_id = entity.hidden_by = None
        entity.labels = entity.aliases = entity.categories = entity.options = ()
    dr = Mock()
    er = Mock()
    dr.async_get.side_effect = devices.get
    dr.async_get_devices.side_effect = lambda *, connections, identifiers: [
        item for item in devices.values() if item.connections & connections or item.identifiers & identifiers
    ]
    dr.async_remove_device.side_effect = devices.pop
    er.async_get.side_effect = entities.get
    er.async_remove.side_effect = entities.pop

    def entries(registry, device_id, *, include_disabled_entities):
        assert include_disabled_entities is True
        return list(entities.values()) if device_id == PLAN.device_id else []

    children = Mock(return_value=[])
    deletion = RegistryDeletion(dr, er, entries, children, lambda: list(devices.values()),
                                regenerate_entity_id=lambda item: item.entity_id)
    return deletion, devices, entities, children


def execute(tx, deletion, *, qualified=True, revalidate=lambda: PLAN):
    return run(tx.execute(PLAN, live_qualified=qualified, revalidate=revalidate,
                          remove=partial(deletion.remove, router_mac=ROUTER, wifi_keys=WIFI_KEYS),
                          absent=deletion.absent))


def test_removes_device_and_enabled_and_disabled_entities_then_commits_history():
    deletion, devices, entities, _ = setup_registry()
    journal = MemoryJournal()
    tx = RemovalTransaction(journal, PLAN.entry_id)
    assert execute(tx, deletion) == "removed_pending_commit"
    assert devices == {} and entities == {}
    assert run(tx.pending()).phase == "removed"
    committed = []

    async def persist(plan):
        assert journal.data["phase"] == "removed"
        committed.append(plan.mac)

    assert run(tx.async_finish(absent=deletion.absent, persist_confirmed=persist)) == "committed"
    assert committed == [PLAN.mac] and journal.data == {}


def test_closed_gate_and_veto_never_mutate():
    deletion, devices, entities, _ = setup_registry()
    journal = MemoryJournal()
    tx = RemovalTransaction(journal, PLAN.entry_id)
    assert execute(tx, deletion, qualified=False) == "closed"
    assert execute(tx, deletion, revalidate=lambda: None) == "vetoed"
    assert journal.data is None and len(devices) == 1 and len(entities) == 2


def test_revalidate_after_durable_intent_detects_reconnection():
    deletion, devices, entities, _ = setup_registry()
    journal = MemoryJournal()
    tx = RemovalTransaction(journal, PLAN.entry_id)
    assert execute(tx, deletion, revalidate=lambda: PLAN if journal.data is None else None) == "vetoed"
    assert journal.data == {} and len(devices) == 1 and len(entities) == 2


def test_failed_intent_save_never_deletes():
    deletion, devices, entities, _ = setup_registry()
    journal = MemoryJournal()
    journal.fail_phase = "intent"
    with pytest.raises(OSError):
        execute(RemovalTransaction(journal, PLAN.entry_id), deletion)
    assert len(devices) == 1 and len(entities) == 2


def test_partial_entity_failure_does_not_remove_device_or_retry():
    deletion, devices, entities, _ = setup_registry()
    journal = MemoryJournal()
    tx = RemovalTransaction(journal, PLAN.entry_id)
    original = deletion.entities.async_remove.side_effect

    def fail_second(item):
        if item == PLAN.entity_ids[1]:
            raise OSError("entity failure")
        original(item)

    deletion.entities.async_remove.side_effect = fail_second
    with pytest.raises(OSError):
        execute(tx, deletion)
    assert len(devices) == 1 and len(entities) == 1
    restarted = RemovalTransaction(journal, PLAN.entry_id)
    assert run(restarted.pending()).phase == "intent"
    assert execute(restarted, deletion) == "pending_review"
    assert deletion.entities.async_remove.call_count == 2


def test_failed_receipt_save_leaves_ambiguous_intent():
    deletion, devices, entities, _ = setup_registry()
    journal = MemoryJournal()
    journal.fail_phase = "removed"
    tx = RemovalTransaction(journal, PLAN.entry_id)
    with pytest.raises(OSError):
        execute(tx, deletion)
    assert devices == {} and entities == {}
    assert run(tx.pending()).phase == "intent"

    async def persist(_):
        pytest.fail("ambiguous intent must not commit")

    assert run(tx.async_finish(absent=deletion.absent, persist_confirmed=persist)) == "pending_review"


def test_failed_history_save_keeps_receipt_for_idempotent_recovery():
    deletion, _, _, _ = setup_registry()
    journal = MemoryJournal()
    tx = RemovalTransaction(journal, PLAN.entry_id)
    execute(tx, deletion)

    async def fail(_):
        raise OSError("history failed")

    with pytest.raises(OSError):
        run(tx.async_finish(absent=deletion.absent, persist_confirmed=fail))
    assert run(tx.pending()).phase == "removed"
    history = set()

    async def persist(plan):
        history.add(plan.mac)

    assert run(tx.async_finish(absent=deletion.absent, persist_confirmed=persist)) == "committed"
    assert run(tx.async_finish(absent=deletion.absent, persist_confirmed=persist)) == "idle"
    assert history == {PLAN.mac}


@pytest.mark.parametrize("field,value", [
    ("config_entry_id", "foreign"), ("is_composite_device", True), ("composite_device_id", "old"),
    ("identifiers", {("tplink_router", "mesh")}), ("connections", {("mac", "02:00:00:00:00:01")}),
])
def test_device_safety_veto(field, value):
    deletion, devices, entities, _ = setup_registry()
    setattr(devices[PLAN.device_id], field, value)
    with pytest.raises(ValueError):
        deletion.remove(PLAN, router_mac=ROUTER, wifi_keys=WIFI_KEYS)
    assert len(devices) == 1 and len(entities) == 2


@pytest.mark.parametrize("change", ["child", "via", "shared", "foreign_entity", "new_entity"])
def test_related_devices_and_changed_entity_set_veto(change):
    deletion, devices, entities, children = setup_registry()
    if change == "child":
        children.return_value = [object()]
    elif change in ("via", "shared"):
        devices["other"] = SimpleNamespace(id="other", via_device_id=PLAN.device_id if change == "via" else None,
                                           connections={("mac", PLAN.mac)} if change == "shared" else set(),
                                           identifiers=set())
    elif change == "foreign_entity":
        entities[PLAN.entity_ids[1]].config_entry_id = "other"
    else:
        entities["sensor.extra"] = SimpleNamespace(entity_id="sensor.extra", config_entry_id=PLAN.entry_id,
                                                   platform="tplink_router")
    with pytest.raises(ValueError):
        deletion.remove(PLAN, router_mac=ROUTER, wifi_keys=WIFI_KEYS)
    assert deletion.entities.async_remove.call_count == 0
    assert deletion.devices.async_remove_device.call_count == 0


@pytest.mark.parametrize("plan", [replace(PLAN, entry_id="foreign"), replace(PLAN, mac="00:11:22:33:44:55"),
                                  replace(PLAN, entity_ids=()), replace(PLAN, entity_ids=("x", "x"))])
def test_invalid_pending_identity_rejected(plan):
    with pytest.raises(ValueError):
        PendingRemoval.load(PendingRemoval(plan).dump(), PLAN.entry_id)


def test_config_entry_removal_clears_journal():
    journal = MemoryJournal()
    journal.data = PendingRemoval(PLAN).dump()
    tx = RemovalTransaction(journal, PLAN.entry_id)
    run(tx.async_remove())
    assert run(tx.pending()) is None


def test_registry_evidence_has_no_negative_reference_assumption():
    deletion, _, _, _ = setup_registry()
    evidence = deletion.read_evidence(PLAN.entry_id, "00:00:5e:00:53:01", ("signal",))
    assert evidence.complete
    client = evidence.clients[0]
    assert client.owned_by_entry and client.client_only and not client.restored_mesh
    assert client.referenced is None and client.customized is None
    assert client.entity_ids == PLAN.entity_ids


def test_registry_evidence_reports_positive_protection_and_qualified_clearance():
    deletion, devices, entities, _ = setup_registry()
    args = (PLAN.entry_id, "00:00:5e:00:53:01", ("signal",))
    evidence = deletion.read_evidence(*args, references=lambda *_: False, customization_complete=True)
    assert evidence.clients[0].referenced is False and evidence.clients[0].customized is False
    devices[PLAN.device_id].name_by_user = "Important"
    entities[PLAN.entity_ids[0]].unique_id = f"{PLAN.entry_id}_tplink_router_mesh_{PLAN.mac}"
    evidence = deletion.read_evidence(*args, references=lambda *_: True)
    client = evidence.clients[0]
    assert client.customized and client.referenced and client.restored_mesh and not client.client_only


def test_registry_evidence_rejects_ambiguous_mac():
    deletion, devices, _, _ = setup_registry()
    devices[PLAN.device_id].connections.add(("mac", "06:11:22:33:44:55"))
    assert not deletion.read_evidence(PLAN.entry_id, "00:00:5e:00:53:01", ("signal",)).complete


def test_legacy_client_identifier_is_not_a_protection_and_transaction_removes_only_that_identity():
    deletion, devices, entities, _ = setup_registry()
    devices[PLAN.device_id].identifiers = {("tplink_router", PLAN.mac)}
    other = SimpleNamespace(id="physical", config_entry_id=PLAN.entry_id, via_device_id=None,
                            connections={("mac", "00:00:5e:00:53:02")}, identifiers=set())
    # The unrelated hardware identity must not be deleted with the random MAC.
    evidence = deletion.read_evidence(PLAN.entry_id, ROUTER, WIFI_KEYS)
    assert evidence.complete and evidence.clients[0].client_only and evidence.clients[0].owned_by_entry
    assert evidence.clients[0].protection_reason() == "registry_safety_unknown"
    devices[other.id] = other
    tx = RemovalTransaction(MemoryJournal(), PLAN.entry_id)
    assert execute(tx, deletion) == "removed_pending_commit"
    assert devices == {other.id: other} and not entities
    assert deletion.absent(PLAN)


@pytest.mark.parametrize("identifiers", [
    {("foreign", PLAN.mac)},
    {("tplink_router", PLAN.mac), ("foreign", PLAN.mac)},
    {("tplink_router", "06:11:22:33:44:55")},
    {("tplink_router", "02-11-22-33-44-55")},
])
def test_noncanonical_or_foreign_identifier_is_never_accepted(identifiers):
    deletion, devices, entities, _ = setup_registry()
    devices[PLAN.device_id].identifiers = identifiers
    evidence = deletion.read_evidence(PLAN.entry_id, ROUTER, WIFI_KEYS)
    assert not evidence.complete or not evidence.clients[0].client_only
    with pytest.raises(ValueError):
        deletion.remove(PLAN, router_mac=ROUTER, wifi_keys=WIFI_KEYS)
    assert len(devices) == 1 and len(entities) == 2
    deletion.entities.async_remove.assert_not_called()


@pytest.mark.parametrize("change", ["mesh", "router", "sensor_only", "wrong_entity_mac", "foreign_platform"])
def test_own_identifier_does_not_override_other_client_checks(change):
    deletion, devices, entities, _ = setup_registry()
    devices[PLAN.device_id].identifiers = {("tplink_router", PLAN.mac)}
    tracker = entities[PLAN.entity_ids[0]]
    router_mac = ROUTER
    plan = PLAN
    if change == "mesh":
        tracker.unique_id = f"{PLAN.entry_id}_tplink_router_mesh_{PLAN.mac}"
    elif change == "router":
        router_mac = PLAN.mac
    elif change == "sensor_only":
        del entities[tracker.entity_id]
        plan = replace(PLAN, entity_ids=(PLAN.entity_ids[1],))
    elif change == "wrong_entity_mac":
        tracker.unique_id = f"{PLAN.entry_id}_tplink_router_06:11:22:33:44:55"
    else:
        tracker.platform = "foreign"
    evidence = deletion.read_evidence(PLAN.entry_id, router_mac, WIFI_KEYS)
    assert evidence.complete and not evidence.clients[0].client_only
    with pytest.raises(ValueError):
        deletion.remove(plan, router_mac=router_mac, wifi_keys=WIFI_KEYS)
    deletion.entities.async_remove.assert_not_called()
    deletion.devices.async_remove_device.assert_not_called()


def test_identifier_collision_vetoes_even_without_a_second_mac_connection():
    deletion, devices, entities, _ = setup_registry()
    devices[PLAN.device_id].identifiers = {("tplink_router", PLAN.mac)}
    devices["other"] = SimpleNamespace(id="other", config_entry_id="foreign", via_device_id=None,
                                       connections=set(), identifiers={("tplink_router", PLAN.mac)})
    evidence = deletion.read_evidence(PLAN.entry_id, ROUTER, WIFI_KEYS)
    assert evidence.complete and not evidence.clients[0].owned_by_entry
    with pytest.raises(ValueError):
        deletion.remove(PLAN, router_mac=ROUTER, wifi_keys=WIFI_KEYS)
    deletion.entities.async_remove.assert_not_called()
    assert len(entities) == 2
    del devices[PLAN.device_id]
    entities.clear()
    assert not deletion.absent(PLAN)


def test_matching_identifier_does_not_override_positive_customization_or_reference():
    deletion, devices, _, _ = setup_registry()
    devices[PLAN.device_id].identifiers = {("tplink_router", PLAN.mac)}
    devices[PLAN.device_id].name_by_user = "Important"
    evidence = deletion.read_evidence(PLAN.entry_id, ROUTER, WIFI_KEYS, references=lambda *_: True)
    client = evidence.clients[0]
    assert client.client_only and client.customized and client.referenced
    assert client.protection_reason() == "customized"


def test_entity_id_only_rename_prevents_customization_clearance():
    deletion, _, _, _ = setup_registry()
    deletion.regenerate_entity_id = lambda item: (
        "device_tracker.default" if item.domain == "device_tracker" else item.entity_id
    )
    client = deletion.read_evidence(PLAN.entry_id, ROUTER, WIFI_KEYS, references=lambda *_: False,
                                    customization_complete=True).clients[0]
    assert client.customized is True and client.protection_reason() == "customized"


@pytest.mark.parametrize("regenerate", [None, Mock(side_effect=RuntimeError("unavailable"))])
def test_unavailable_default_id_check_remains_unknown(regenerate):
    deletion, _, _, _ = setup_registry()
    deletion.regenerate_entity_id = regenerate
    client = deletion.read_evidence(PLAN.entry_id, ROUTER, WIFI_KEYS, references=lambda *_: False,
                                    customization_complete=True).clients[0]
    assert client.customized is None and client.protection_reason() == "registry_safety_unknown"


class CoreName(Enum):
    COMPUTED = 0


COMPUTED_NAME = CoreName.COMPUTED


def entity(**kwargs):
    fields = dict(domain="device_tracker", entity_category="diagnostic", name=None, icon=None,
                  area_id=None, labels=set(), aliases=[COMPUTED_NAME], categories={}, disabled_by=None, hidden_by=None,
                  options={"conversation": {"should_expose": False}})
    return SimpleNamespace(**{**fields, **kwargs})


def device(**kwargs):
    return SimpleNamespace(**{**dict(name_by_user=None, area_id=None, labels=set(), disabled_by=None), **kwargs})


@pytest.mark.parametrize("aliases", [[], [COMPUTED_NAME]])
def test_core_defaults_are_not_customization(aliases):
    assert not _customized(device(), [entity(aliases=aliases)], computed_name=COMPUTED_NAME)


@pytest.mark.parametrize("aliases", [["Custom"], [COMPUTED_NAME, "Custom"], [None], [""],
                                     [COMPUTED_NAME, COMPUTED_NAME], [0]])
def test_any_other_alias_keeps_veto(aliases):
    assert _customized(device(), [entity(aliases=aliases)], computed_name=COMPUTED_NAME)


def test_unknown_core_marker_fails_closed():
    assert _customized(device(), [entity()])


@pytest.mark.parametrize("changes", [{"name": "Client"}, {"icon": "mdi:phone"}, {"area_id": "room"},
                                     {"labels": {"important"}}, {"categories": {"x": "y"}},
                                     {"disabled_by": "user"}, {"hidden_by": "user"},
                                     {"options": {"conversation": {"should_expose": True}}},
                                     {"options": {"conversation": {"should_expose": False}, "other": {}}}])
def test_all_other_customizations_still_protect(changes):
    assert _customized(device(), [entity(**changes)], computed_name=COMPUTED_NAME)


def test_device_customization_and_multiple_entities():
    assert _customized(device(name_by_user="Client"), [entity()], computed_name=COMPUTED_NAME)
    assert _customized(device(), [entity(), entity(aliases=["Custom"])], computed_name=COMPUTED_NAME)


@pytest.mark.parametrize("expected,result", [("device_tracker.client", False), ("device_tracker.default", True),
                                             (None, None), ("", None)])
def test_entity_id_default_comparison(expected, result):
    item = entity(entity_id="device_tracker.client")
    assert entity_id_customization([item], lambda entry: expected) is result


def test_unknown_default_never_proves_clearance_and_positive_mismatch_wins():
    items = [entity(entity_id="device_tracker.client"), entity(entity_id="device_tracker.custom")]
    assert entity_id_customization(items, None) is None

    def regenerate(item):
        if item is items[0]:
            raise RuntimeError("unavailable")
        return "device_tracker.default"

    assert entity_id_customization(items, regenerate) is True


ENTITY = "device_tracker.client"
UUID = "e" * 32
DEVICE = SimpleNamespace(id="device", composite_device_id=None)
ENTRY = SimpleNamespace(entity_id=ENTITY, id=UUID)


@pytest.fixture
def checks(monkeypatch):
    core = ModuleType("homeassistant")
    components = ModuleType("homeassistant.components")
    home = ModuleType("homeassistant.components.homeassistant")
    monkeypatch.setitem(sys.modules, "homeassistant", core)
    monkeypatch.setitem(sys.modules, "homeassistant.components", components)
    monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant", home)
    core.components = components
    components.homeassistant = home
    modules = {}
    for module, methods in {
        "automation": ("automations_with_device", "automations_with_entity"),
        "script": ("scripts_with_device", "scripts_with_entity"),
        "group": ("groups_with_entity",),
        "person": ("persons_with_entity",),
        "scene": ("scenes_with_entity",),
    }.items():
        obj = ModuleType(module)
        setattr(home if module == "scene" else components, module, obj)
        for name in methods:
            setattr(obj, name, Mock(return_value=[]))
            modules[name] = getattr(obj, name)

    def persons(hass, entity_id):
        # Core persons_with_entity calls split_entity_id, which raises on UUIDs.
        domain, _, object_id = entity_id.partition(".")
        if not domain or not object_id:
            raise ValueError("Invalid entity ID")
        return []

    modules["persons_with_entity"].side_effect = persons
    return modules


def test_factory_uses_only_entity_ids_for_entity_only_checks(checks):
    hass = object()
    reader = create_reference_reader(hass, clear_static=True)
    assert reader(DEVICE, [ENTRY]) is False
    for name in ("groups_with_entity", "persons_with_entity", "scenes_with_entity"):
        checks[name].assert_called_once_with(hass, ENTITY)
    for name in ("automations_with_entity", "scripts_with_entity"):
        assert [call.args for call in checks[name].call_args_list] == [(hass, ENTITY), (hass, UUID)]


@pytest.mark.parametrize("name", ["automations_with_entity", "scripts_with_entity"])
def test_registry_uuid_positive_reference_still_protects(checks, name):
    checks[name].side_effect = lambda hass, identifier: ["reference"] if identifier == UUID else []
    assert create_reference_reader(object(), clear_static=True)(DEVICE, [ENTRY]) is True


@pytest.mark.parametrize("name", ["groups_with_entity", "persons_with_entity", "scenes_with_entity"])
def test_entity_reference_still_protects(checks, name):
    checks[name].side_effect = lambda hass, identifier: ["reference"] if identifier == ENTITY else []
    assert create_reference_reader(object(), clear_static=True)(DEVICE, [ENTRY]) is True


def test_actual_helper_failure_still_prevents_clearance(checks):
    checks["persons_with_entity"].side_effect = RuntimeError("failed lookup")
    assert create_reference_reader(object(), clear_static=True)(DEVICE, [ENTRY]) is None


def test_positive_reference_wins_over_failed_lookup(checks):
    checks["groups_with_entity"].side_effect = RuntimeError("failed lookup")
    checks["persons_with_entity"].side_effect = None
    checks["persons_with_entity"].return_value = ["person"]
    assert create_reference_reader(object(), clear_static=True)(DEVICE, [ENTRY]) is True


def test_no_opt_in_still_returns_unknown(checks):
    assert create_reference_reader(object())(DEVICE, [ENTRY]) is None


def test_missing_registry_id_still_unknown(checks):
    assert create_reference_reader(object(), clear_static=True)(DEVICE, [SimpleNamespace(entity_id=ENTITY)]) is None


MAC = "02:11:22:33:44:55"
OTHER = "06:11:22:33:44:55"
RECOVERY_PLAN = RemovalPlan("entry", MAC, "device", ("device_tracker.old",))


class ReceiptJournal:
    def __init__(self, phase):
        self.data = PendingRemoval(RECOVERY_PLAN, phase).dump() if phase else None

    async def async_load(self):
        return deepcopy(self.data)

    async def async_save(self, data):
        self.data = deepcopy(data)


def recovery_setup(phase=None, *, absent=True, state=None):
    journal = ReceiptJournal(phase)
    engine = CleanupEngine(CleanupOptions(), max_gap_seconds=120, state=state)
    persistence = Mock(async_save=AsyncMock())
    read_registry = Mock(return_value=SimpleNamespace(complete=True, entry_id="entry", clients=()))
    runtime = CleanupRuntime(engine, persistence, RemovalTransaction(journal, "entry"), read_registry,
                             "entry", Mock(), receipt_absent=Mock(return_value=absent),
                             exclusions_clear=Mock(return_value=True), clock=lambda: 0)
    return runtime, journal


def run_recovery(coro):
    return asyncio.run(coro)


def test_verified_receipt_is_committed_before_journal_clear():
    runtime, journal = recovery_setup("removed")

    async def save(engine):
        assert journal.data["phase"] == "removed"
        assert engine.is_suppressed(MAC)

    runtime.persistence.async_save.side_effect = save
    run_recovery(runtime.async_start())
    assert runtime.status == "waiting_for_poll"
    assert runtime.engine.diagnostics.cleaned_clients == 1
    assert journal.data == {}
    runtime.persistence.async_save.assert_awaited_once()
    run_recovery(runtime.async_start())
    runtime.persistence.async_save.assert_awaited_once()


def test_receipt_recovery_idempotent_after_prior_state_save():
    runtime, journal = recovery_setup("removed", state={"offline_seconds": {}, "suppressed": [MAC], "cleaned": [MAC]})
    run_recovery(runtime.async_start())
    assert runtime.engine.diagnostics.cleaned_clients == 1
    assert runtime.engine.diagnostics.excluded_clients == 1
    assert journal.data == {}


@pytest.mark.parametrize("phase,absent", [("intent", True), ("removed", False)])
def test_ambiguous_intent_or_reappearing_registry_stays_pending(phase, absent):
    runtime, journal = recovery_setup(phase, absent=absent)
    run_recovery(runtime.async_start())
    assert runtime.status == "pending_removal_review"
    assert journal.data["phase"] == phase
    assert not runtime.engine.is_suppressed(MAC)
    runtime.persistence.async_save.assert_not_awaited()


def test_receipt_storage_failure_keeps_receipt():
    runtime, journal = recovery_setup("removed")
    runtime.persistence.async_save.side_effect = OSError("save failed")
    run_recovery(runtime.async_start())
    assert runtime.status == "startup_evidence_error"
    assert journal.data["phase"] == "removed"
    assert not runtime.is_discovery_excluded(MAC)


def test_startup_checks_orphan_conflicts_in_existing_exclusions():
    runtime, _ = recovery_setup(state={"offline_seconds": {}, "suppressed": [MAC], "cleaned": [MAC]})
    runtime.exclusions_clear.return_value = False
    run_recovery(runtime.async_start())
    assert runtime.status == "exclusion_registry_review"


def test_discovery_gate_requires_qualification_and_durable_exclusion():
    runtime, _ = recovery_setup("removed")
    run_recovery(runtime.async_start())
    assert not runtime.is_discovery_excluded(MAC)
    runtime.qualification = CleanupQualification(discovery=True)
    assert runtime.is_discovery_excluded("02-11-22-33-44-55")
    assert not runtime.is_discovery_excluded(OTHER)
    runtime.engine.record_confirmed_removal(OTHER)
    assert not runtime.is_discovery_excluded(OTHER)


def test_discovery_policy_allows_release_only_after_durable_update():
    runtime, _ = recovery_setup("removed")
    run_recovery(runtime.async_start())
    runtime.qualification = CleanupQualification(discovery=True)
    runtime.engine.observe(Observation(online=[MAC], reliable=True), now=1)
    assert not runtime.engine.is_suppressed(MAC)
    assert runtime.is_discovery_excluded(MAC)
    runtime._saved_exclusions = runtime._exclusions()
    assert not runtime.is_discovery_excluded(MAC)


def test_switch_off_does_not_release_on_reconnection():
    runtime, _ = recovery_setup("removed")
    run_recovery(runtime.async_start())
    runtime.qualification = CleanupQualification(discovery=True)
    runtime.engine.set_rediscovery_allowed(False)
    runtime.engine.observe(Observation(online=[MAC], reliable=True), now=1)
    assert runtime.is_discovery_excluded(MAC)
    assert runtime.engine.is_suppressed(MAC)


def coordinator():
    runtime, _ = recovery_setup("removed")
    run_recovery(runtime.async_start())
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
    runtime, _ = recovery_setup("removed")
    run_recovery(runtime.async_start())
    runtime.qualification = CleanupQualification(discovery=True)
    runtime._block("observation_or_storage_error")
    assert runtime.is_discovery_excluded(MAC)


def test_positive_reference_uses_device_entity_and_registry_ids():
    from custom_components.tplink_router.cleanup_registry import positive_reference

    device = SimpleNamespace(id="device", composite_device_id="legacy")
    entry = SimpleNamespace(entity_id="device_tracker.renamed", id="registry-uuid")
    for key in (device.id, device.composite_device_id):
        assert positive_reference(device, [entry], [lambda x: [1] if x == key else []], []) is True
    for key in (entry.entity_id, entry.id):
        assert positive_reference(device, [entry], [], [lambda x: [1] if x == key else []]) is True


def test_missing_or_failed_static_reference_checks_are_not_clearance():
    from custom_components.tplink_router.cleanup_registry import positive_reference

    device = SimpleNamespace(id="device")
    entry = SimpleNamespace(entity_id="sensor.client")
    failed = Mock(side_effect=RuntimeError("not available"))
    assert positive_reference(device, [entry], [failed], [lambda _: []]) is None
    assert positive_reference(device, [entry], [], [failed, lambda _: [1]]) is True


def test_cache_eviction_matches_normalized_mac_only_and_unregisters():
    caches = CleanupPlatformCaches()
    trackers = {MAC.replace(':', '-'): object(), OTHER: object()}
    switches = {MAC: object(), OTHER: object()}
    sensors = {(MAC, 'rssi'), (MAC, 'band'), (OTHER, 'band')}
    caches.register(trackers)
    unregister = caches.register(switches)
    caches.register(sensors)
    unregister()
    caches.forget(MAC)
    assert list(trackers) == [OTHER]
    assert set(switches) == {MAC, OTHER}
    assert sensors == {(OTHER, 'band')}


def test_registration_is_entry_local_and_unload_unregisters():
    one = SimpleNamespace(cleanup_platform_caches=CleanupPlatformCaches())
    two = SimpleNamespace(cleanup_platform_caches=CleanupPlatformCaches())
    a, b = {MAC}, {MAC}
    entry = Mock()
    register_client_cache(one, entry, a)
    register_client_cache(two, Mock(), b)
    one.cleanup_platform_caches.forget(MAC)
    assert not a and b == {MAC}
    a.add(MAC)
    entry.async_on_unload.call_args.args[0]()
    one.cleanup_platform_caches.forget(MAC)
    assert a == {MAC}


def test_platform_and_state_must_both_be_absent():
    entity_id = PLAN.entity_ids[0]
    platform = SimpleNamespace(entities={entity_id: object()})
    assert not platform_entities_absent(PLAN, [platform], {})
    platform.entities.clear()
    assert not platform_entities_absent(PLAN, [platform], {entity_id: object()})
    assert platform_entities_absent(PLAN, [platform], {})


def test_two_clients_cleaned_in_successive_polls_without_resetting_age():
    rt, journal, poll, exists, clock = setup()
    other = replace(CLIENT, mac=OTHER, device_id='other', entity_ids=('device_tracker.other',))
    exists.append(other)
    source = replace(SOURCE, offline=(MAC, OTHER))
    poll.evidence.return_value = source
    rt.refresh_evidence.return_value = source
    rt.registry_remove.side_effect = lambda plan: exists.remove(next(c for c in exists if c.mac == plan.mac))
    rt.receipt_absent.side_effect = lambda plan: all(c.mac != plan.mac for c in exists)
    clock.return_value = 1
    run(rt.async_observe(poll))
    clock.return_value = 12
    run(rt.async_observe(poll))
    assert rt.engine.snapshot()['offline_seconds'][OTHER] == 11
    assert rt.engine.is_suppressed(MAC) and len(exists) == 1
    clock.return_value = 13
    run(rt.async_observe(poll))
    assert not exists and journal.data == {}
    assert rt.engine.diagnostics.cleaned_clients == 2
    assert rt.after_removal.call_count == 2


def test_retirement_blocks_recreation_even_on_positive_protection():
    rt, _, poll, _, _ = setup()
    rt.platform_absent.return_value = False
    run(rt.async_observe(poll))
    coord = SimpleNamespace(cleanup_runtime=rt, status=SimpleNamespace(lan_macaddr=SOURCE.router_mac),
                            blocked_devices=[SimpleNamespace(macaddr=MAC)])
    assert not client_discovery_allowed(coord, MAC)
    rt.platform_absent.return_value = True
    assert client_discovery_allowed(coord, MAC)


def test_cache_failure_keeps_hold_and_suspends_cleanup():
    rt, _, poll, _, _ = setup()
    rt.after_removal.side_effect = RuntimeError('cache failure')
    run(rt.async_observe(poll))
    assert rt.is_discovery_held(MAC)
    assert rt.status == 'observation_or_storage_error'


def test_bad_protection_row_does_not_release_all_exclusions():
    coord = coordinator()
    coord.mesh_nodes = [SimpleNamespace(macaddr='bad')]
    assert not client_discovery_allowed(coord, MAC)
    coord.mesh_nodes.append(SimpleNamespace(macaddr=MAC))
    assert client_discovery_allowed(coord, MAC)


def test_durable_exclusions_survive_startup_conflict():
    coord = coordinator()
    coord.cleanup_runtime._discovery_ready = False
    coord.cleanup_runtime._block('exclusion_registry_review')
    assert not client_discovery_allowed(coord, MAC)
    assert client_discovery_allowed(coord, OTHER)
