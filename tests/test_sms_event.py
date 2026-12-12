from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC

from custom_components.tplink_router import _fire_sms_event
from custom_components.tplink_router.const import DOMAIN, EVENT_NEW_SMS

MAC = "AA:BB:CC:DD:EE:FF"
ENTRY_ID = "entry-1"


def _sms(content="hello", received_at=datetime(2026, 12, 8, 12, 0)):
    return SimpleNamespace(sender="+1234567890", content=content, received_at=received_at)


def _coordinator(sms_list=None, mac=MAC):
    return SimpleNamespace(
        unique_id=ENTRY_ID,
        status=SimpleNamespace(lan_macaddr=mac),
        new_sms=list(sms_list) if sms_list is not None else [_sms()],
    )


def _registry(identifier=None, connection=None):
    registry = Mock()
    registry.async_get_device_by_identifier = Mock(return_value=identifier)
    registry.async_get_device_by_connection = Mock(return_value=connection)
    return registry


def _fire(coord, registry):
    hass = Mock()
    with patch(
        "custom_components.tplink_router.device_tracker.dr.async_get",
        return_value=registry,
    ):
        _fire_sms_event(hass, coord)
    return hass


def _payload(hass):
    return hass.bus.fire.call_args.args[1]


def test_sms_event_names_the_router_that_received_it():
    registry = _registry(identifier=SimpleNamespace(id="device-1"))
    coord = _coordinator()

    hass = _fire(coord, registry)

    registry.async_get_device_by_identifier.assert_called_once_with((DOMAIN, MAC), ENTRY_ID)
    registry.async_get_device_by_connection.assert_not_called()
    hass.bus.fire.assert_called_once_with(
        EVENT_NEW_SMS,
        {
            "sender": "+1234567890",
            "content": "hello",
            "received_at": "2026-12-08T12:00:00",
            "device_id": "device-1",
            "config_entry_id": ENTRY_ID,
        },
    )
    assert coord.new_sms == []


def test_sms_event_falls_back_to_the_mac_connection():
    registry = _registry(connection=SimpleNamespace(id="device-1"))
    coord = _coordinator()

    hass = _fire(coord, registry)

    registry.async_get_device_by_identifier.assert_called_once_with((DOMAIN, MAC), ENTRY_ID)
    registry.async_get_device_by_connection.assert_called_once_with(
        (CONNECTION_NETWORK_MAC, MAC), ENTRY_ID
    )
    assert _payload(hass)["device_id"] == "device-1"
    assert _payload(hass)["config_entry_id"] == ENTRY_ID
    assert coord.new_sms == []


def test_sms_event_without_a_registered_device_still_carries_the_entry():
    registry = _registry()
    coord = _coordinator()

    hass = _fire(coord, registry)

    hass.bus.fire.assert_called_once_with(
        EVENT_NEW_SMS,
        {
            "sender": "+1234567890",
            "content": "hello",
            "received_at": "2026-12-08T12:00:00",
            "device_id": None,
            "config_entry_id": ENTRY_ID,
        },
    )
    assert coord.new_sms == []


def test_sms_event_uses_one_device_id_for_every_message_in_the_batch():
    registry = _registry(identifier=SimpleNamespace(id="device-1"))
    coord = _coordinator(sms_list=[
        _sms("hello"),
        _sms("second", datetime(2026, 12, 8, 12, 5)),
    ])

    hass = _fire(coord, registry)

    registry.async_get_device_by_identifier.assert_called_once_with((DOMAIN, MAC), ENTRY_ID)
    payloads = [call.args[1] for call in hass.bus.fire.call_args_list]
    assert [item["content"] for item in payloads] == ["hello", "second"]
    assert [item["received_at"] for item in payloads] == [
        "2026-12-08T12:00:00",
        "2026-12-08T12:05:00",
    ]
    assert all(item["device_id"] == "device-1" and item["config_entry_id"] == ENTRY_ID for item in payloads)
    assert coord.new_sms == []


def test_sms_event_does_nothing_when_there_is_no_new_sms():
    coord = _coordinator(sms_list=[])
    hass = Mock()

    with patch("custom_components.tplink_router.device_tracker.dr.async_get") as get_registry:
        _fire_sms_event(hass, coord)

    get_registry.assert_not_called()
    hass.bus.fire.assert_not_called()
    assert coord.new_sms == []


def test_sms_event_without_a_lan_mac_still_carries_the_entry():
    coord = _coordinator()
    coord.status = SimpleNamespace()
    hass = Mock()

    with patch("custom_components.tplink_router.device_tracker.dr.async_get") as get_registry:
        _fire_sms_event(hass, coord)

    get_registry.assert_not_called()
    hass.bus.fire.assert_called_once_with(
        EVENT_NEW_SMS,
        {
            "sender": "+1234567890",
            "content": "hello",
            "received_at": "2026-12-08T12:00:00",
            "device_id": None,
            "config_entry_id": ENTRY_ID,
        },
    )
    assert coord.new_sms == []
