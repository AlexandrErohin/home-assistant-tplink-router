import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from homeassistant.const import EntityCategory
from homeassistant.helpers.entity import UNDEFINED
from tplinkrouterc6u import Connection

from custom_components.tplink_router.const import DOMAIN
from custom_components.tplink_router.switch import (
    DHCP_SERVER_SWITCH_TYPES,
    LED_SWITCH_TYPES,
    MLO_SWITCH_TYPES,
    STATUS_SWITCH_TYPES,
    WAN_SWITCH_TYPES,
    TPLinkRouterSwitch,
    _mlo_switch_types,
    _status_switch_types,
    async_setup_entry,
)


def test_dhcp_server_switch_config():
    assert len(DHCP_SERVER_SWITCH_TYPES) == 1
    switch = DHCP_SERVER_SWITCH_TYPES[0]
    assert switch.property == "lan_ipv4_dhcp_enable"
    assert switch.coordinator_key == "status"
    assert switch.description.key == "lan_ipv4_dhcp_enable"
    assert switch.description.translation_key == "lan_ipv4_dhcp_enable"
    assert switch.description.name is UNDEFINED


def test_ewan_connect_switch_config():
    assert len(WAN_SWITCH_TYPES) == 1
    switch = WAN_SWITCH_TYPES[0]
    assert switch.property == "ewan_connected"
    assert switch.coordinator_key == "status"
    assert switch.description.key == "ewan_connect"
    assert switch.description.translation_key == "ewan_connect"
    assert switch.description.name is UNDEFINED
    assert switch.description.icon == "mdi:ethernet"


def test_led_switch_config():
    assert len(LED_SWITCH_TYPES) == 1
    switch = LED_SWITCH_TYPES[0]
    assert switch.property == ""
    assert switch.coordinator_key == "led_status"
    assert switch.description.key == "led"
    assert switch.description.translation_key == "led"
    assert switch.description.name is UNDEFINED
    assert switch.description.entity_category == EntityCategory.CONFIG


def test_mlo_2g_stays_in_status_switches():
    by_key = {s.description.key: s for s in STATUS_SWITCH_TYPES}
    switch = by_key["wifi_mlo_24g"]
    assert switch.property == "wifi_mlo_2g_enable"
    assert switch.description.translation_key == "wifi_mlo_24g"
    assert switch.description.name is UNDEFINED
    assert Connection.HOST_MLO_2G.is_mlo_switch()
    assert "wifi_mlo_5g" not in by_key
    assert "wifi_mlo_6g" not in by_key


def test_mlo_5g_6g_switch_config():
    """5G/6G MLO switches are gated on status.wifi_mlo_{5,6}g_enable is not None."""
    assert len(MLO_SWITCH_TYPES) == 2
    expected = [
        ("wifi_mlo_5g_enable", "wifi_mlo_5g", Connection.HOST_MLO_5G),
        ("wifi_mlo_6g_enable", "wifi_mlo_6g", Connection.HOST_MLO_6G),
    ]
    for switch, (prop, key, conn) in zip(MLO_SWITCH_TYPES, expected):
        assert switch.property == prop
        assert switch.coordinator_key == "status"
        assert switch.description.key == key
        assert switch.description.translation_key == key
        assert switch.description.name is UNDEFINED
        assert conn.is_mlo_switch()
        assert not conn.is_host_wifi()


def test_status_switches_include_only_non_none_properties():
    status = SimpleNamespace(
        guest_2g_enable=True,
        guest_5g_enable=None,
        guest_6g_enable=None,
        wifi_2g_enable=False,
        wifi_5g_enable=None,
        wifi_6g_enable=None,
        wifi_mlo_2g_enable=None,
        iot_2g_enable=None,
        iot_5g_enable=None,
        iot_6g_enable=None,
    )
    switches = _status_switch_types(status)
    assert [s.description.key for s in switches] == ["wifi_guest_24g", "wifi_24g"]


def test_status_switches_empty_when_all_none():
    status = SimpleNamespace(
        **{switch.property: None for switch in STATUS_SWITCH_TYPES}
    )
    assert _status_switch_types(status) == ()


def test_mlo_switches_include_each_non_none_band():
    only_5g = SimpleNamespace(wifi_mlo_5g_enable=True, wifi_mlo_6g_enable=None)
    only_6g = SimpleNamespace(wifi_mlo_5g_enable=None, wifi_mlo_6g_enable=False)
    both = SimpleNamespace(wifi_mlo_5g_enable=True, wifi_mlo_6g_enable=False)
    neither = SimpleNamespace(wifi_mlo_5g_enable=None, wifi_mlo_6g_enable=None)

    assert [s.description.key for s in _mlo_switch_types(only_5g)] == ["wifi_mlo_5g"]
    assert [s.description.key for s in _mlo_switch_types(only_6g)] == ["wifi_mlo_6g"]
    assert [s.description.key for s in _mlo_switch_types(both)] == [
        "wifi_mlo_5g",
        "wifi_mlo_6g",
    ]
    assert _mlo_switch_types(neither) == ()


def _led_coordinator(led_status=True):
    coordinator = Mock()
    coordinator.unique_id = "entry-1"
    coordinator.device_info = {"identifiers": {(DOMAIN, "aa:bb")}}
    coordinator.led_status = led_status
    coordinator.last_update_success = True
    coordinator.set_led = AsyncMock()
    coordinator.router = object()
    coordinator.status = SimpleNamespace(
        **{switch.property: None for switch in STATUS_SWITCH_TYPES},
        ewan_connected=None,
    )
    coordinator.vpn_server_status = None
    coordinator.vpn_client_status = None
    coordinator.access_control = None
    coordinator.blocked_devices = None
    return coordinator


def _led_entity(coordinator=None):
    coordinator = coordinator or _led_coordinator()
    return TPLinkRouterSwitch(coordinator, LED_SWITCH_TYPES[0]), coordinator


def test_led_switch_key_name_category_availability_is_on():
    entity, coordinator = _led_entity()

    assert entity.entity_description.key == "led"
    assert entity.entity_description.translation_key == "led"
    assert entity.entity_description.name is UNDEFINED
    assert entity.suggested_object_id == "LED"
    assert entity.entity_description.entity_category == EntityCategory.CONFIG
    assert entity.unique_id == f"entry-1_{DOMAIN}_led"
    assert entity.is_on is True
    assert entity.available is True

    coordinator.led_status = False
    assert entity.is_on is False
    assert entity.available is True

    coordinator.led_status = None
    assert entity.is_on is None
    assert entity.available is False


def test_led_switch_turn_on_off_optimistic_local_update():
    """Like VPN/Wi‑Fi: set_led only talks to the device; switch updates local state."""
    entity, coordinator = _led_entity(_led_coordinator(led_status=False))
    entity.async_write_ha_state = Mock()

    asyncio.run(entity.async_turn_on())
    coordinator.set_led.assert_awaited_once_with(True)
    assert coordinator.led_status is True
    entity.async_write_ha_state.assert_called_once()

    coordinator.set_led.reset_mock()
    entity.async_write_ha_state.reset_mock()
    asyncio.run(entity.async_turn_off())
    coordinator.set_led.assert_awaited_once_with(False)
    assert coordinator.led_status is False
    entity.async_write_ha_state.assert_called_once()


def test_async_setup_entry_adds_led_when_true_or_false():
    for value in (True, False):
        coordinator = _led_coordinator(led_status=value)
        hass = Mock()
        hass.data = {DOMAIN: {"entry-1": coordinator}}
        entry = Mock()
        entry.entry_id = "entry-1"
        added = []

        asyncio.run(
            async_setup_entry(hass, entry, lambda entities, update: added.extend(entities))
        )

        led_entities = [
            e for e in added
            if isinstance(e, TPLinkRouterSwitch) and e.entity_description.key == "led"
        ]
        assert len(led_entities) == 1
        assert led_entities[0].is_on is value


def test_async_setup_entry_skips_led_when_unsupported():
    coordinator = _led_coordinator(led_status=None)
    hass = Mock()
    hass.data = {DOMAIN: {"entry-1": coordinator}}
    entry = Mock()
    entry.entry_id = "entry-1"
    added = []

    asyncio.run(async_setup_entry(hass, entry, lambda entities, update: added.extend(entities)))

    assert not any(
        isinstance(e, TPLinkRouterSwitch) and e.entity_description.key == "led"
        for e in added
    )


def test_optimistic_switch_updates_local_state():
    coordinator = Mock()
    coordinator.unique_id = "entry-1"
    coordinator.device_info = {"identifiers": {(DOMAIN, "aa:bb")}}
    coordinator.last_update_success = True
    coordinator.status = SimpleNamespace(wifi_2g_enable=False)
    coordinator.set_wifi = AsyncMock()

    switch = next(s for s in STATUS_SWITCH_TYPES if s.description.key == "wifi_24g")
    entity = TPLinkRouterSwitch(coordinator, switch)
    entity.async_write_ha_state = Mock()

    asyncio.run(entity.async_turn_on())
    assert coordinator.status.wifi_2g_enable is True
    entity.async_write_ha_state.assert_called_once()
