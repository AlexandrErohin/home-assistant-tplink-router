"""Run in the project's HA test environment (Python 3.14)."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import probatio
import voluptuous as vol
import pytest
from homeassistant.const import EntityCategory
from homeassistant.helpers import config_validation as cv

from custom_components.tplink_router.cleanup_entities import (
    CLEANUP_SENSOR_DESCRIPTIONS, CleanupAutomaticSwitch, CleanupDiagnosticSensor, CleanupRediscoverySwitch,
    CleanupRunButton,
)
from custom_components.tplink_router.client_cleanup import CleanupDiagnostics, CleanupOptions
from custom_components.tplink_router.config_flow import _cleanup_fields
from custom_components.tplink_router.entity_ids import STABLE_ENTITY_OBJECT_IDS


def test_cleanup_form_defaults_and_serialization():
    schema = vol.Schema(_cleanup_fields({}))
    assert schema({}) == {
        "cleanup_rule1": False, "cleanup_simulation": True,
        "cleanup_offline_seconds": 86400, "cleanup_observed_absence": False,
    }
    fields = probatio.to_field_list(schema, custom_serializer=cv.custom_serializer)
    assert {field["name"] for field in fields} == set(schema({}))
    with pytest.raises(vol.Invalid):
        schema({"cleanup_offline_seconds": 0})
    assert vol.Schema(_cleanup_fields({"cleanup_simulation": False}))({})["cleanup_simulation"] is True


def test_cleanup_entities_have_stable_ids_and_unknown_online_count():
    coordinator = Mock()
    coordinator.unique_id = "entry"
    coordinator.cleanup_runtime = SimpleNamespace(
        diagnostics=CleanupDiagnostics(2, 1, None), status="unqualified_observation",
        engine=SimpleNamespace(options=CleanupOptions(rule2=True)),
        requested_simulation=False, qualification=SimpleNamespace(live=False), automatic_enabled=False,
    )
    sensors = [CleanupDiagnosticSensor(coordinator, desc) for desc in CLEANUP_SENSOR_DESCRIPTIONS]
    assert [sensor.native_value for sensor in sensors] == [2, 1, None]
    assert [sensor.available for sensor in sensors] == [True, True, False]
    assert sensors[0].extra_state_attributes["simulation_effective"] is True
    assert "rule2_status" not in sensors[0].extra_state_attributes
    assert sensors[0].extra_state_attributes["observed_absence_policy"] is False
    switch = CleanupRediscoverySwitch(coordinator, Mock())
    assert switch.is_on is True
    button = CleanupRunButton(coordinator)
    assert button.available is True
    automatic = CleanupAutomaticSwitch(coordinator, Mock())
    assert automatic.is_on is False
    assert sensors[0].extra_state_attributes['automatic_enabled'] is False
    for entity in [*sensors, switch, button, automatic]:
        assert entity.entity_description.entity_category == EntityCategory.DIAGNOSTIC
        assert entity.unique_id == f"entry_tplink_router_{entity.translation_key}"
        assert entity.suggested_object_id == STABLE_ENTITY_OBJECT_IDS[entity.translation_key]


def test_cleanup_labels_in_every_locale():
    root = Path(__file__).parents[1] / "custom_components/tplink_router/translations"
    for path in root.glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        for step in (data["config"]["step"]["custom"], data["options"]["step"]["init"]):
            assert "cleanup_rule2" not in step["data"]
        for key in ("cleanup_rule1", "cleanup_simulation", "cleanup_offline_seconds", "cleanup_observed_absence"):
            assert data["config"]["step"]["custom"]["data"][key]
            assert data["options"]["step"]["init"]["data"][key] == data["config"]["step"]["custom"]["data"][key]
        for desc in CLEANUP_SENSOR_DESCRIPTIONS:
            assert data["entity"]["sensor"][desc.key]["name"]
        assert data["entity"]["switch"]["cleanup_rediscovery_allowed"]["name"]
        assert data["entity"]["button"]["cleanup_run"]["name"]
        assert data["entity"]["switch"]["cleanup_automatic_enabled"]["name"]
        assert "{count}" in data["common"]["cleanup_feedback_simulation"]
        assert "{status}" in data["common"]["cleanup_feedback_incomplete"]
        assert "{waiting}" in data["common"]["cleanup_feedback_indicative"]
