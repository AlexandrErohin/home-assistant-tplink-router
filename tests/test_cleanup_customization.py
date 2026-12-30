from enum import Enum
from types import SimpleNamespace

import pytest

from custom_components.tplink_router.cleanup_customization import _customized, entity_id_customization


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
