import asyncio
from copy import deepcopy
from dataclasses import replace
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.tplink_router.cleanup_registry_delete import RegistryDeletion
from custom_components.tplink_router.cleanup_removal import RemovalPlan
from custom_components.tplink_router.cleanup_transaction import PendingRemoval, RemovalTransaction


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
    entities = {item: SimpleNamespace(entity_id=item, config_entry_id=PLAN.entry_id, platform="tplink_router",
                                     disabled_by="integration" if item.startswith("sensor.") else None)
                for item in PLAN.entity_ids}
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
