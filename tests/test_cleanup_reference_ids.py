"""Core 2026.12 reference helper input contracts."""
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.tplink_router.cleanup_references import create_reference_reader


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
