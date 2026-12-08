from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from custom_components.tplink_router import _fire_sms_event
from custom_components.tplink_router.const import DOMAIN, EVENT_NEW_SMS


def _coordinator(entry_id="entry-1", mac="AA:BB:CC:DD:EE:FF"):
    sms = SimpleNamespace(sender="+1234567890", content="hello", received_at=datetime(2026, 12, 8, 12, 0))
    return SimpleNamespace(
        unique_id=entry_id,
        status=SimpleNamespace(lan_macaddr=mac),
        new_sms=[sms],
    )


def test_sms_event_names_the_router_that_received_it():
    hass = Mock()
    registry = Mock()
    registry.async_get_device.return_value = SimpleNamespace(id="device-1")
    coord = _coordinator()

    with patch("custom_components.tplink_router.device_registry.async_get", return_value=registry):
        _fire_sms_event(hass, coord)

    registry.async_get_device.assert_called_once_with(identifiers={(DOMAIN, "AA:BB:CC:DD:EE:FF")})
    hass.bus.fire.assert_called_once_with(
        EVENT_NEW_SMS,
        {
            "sender": "+1234567890",
            "content": "hello",
            "received_at": "2026-12-08T12:00:00",
            "device_id": "device-1",
            "config_entry_id": "entry-1",
        },
    )
    assert coord.new_sms == []


def test_sms_event_without_a_registered_device_still_carries_the_entry():
    hass = Mock()
    registry = Mock()
    registry.async_get_device.return_value = None

    with patch("custom_components.tplink_router.device_registry.async_get", return_value=registry):
        _fire_sms_event(hass, _coordinator())

    data = hass.bus.fire.call_args.args[1]
    assert data["device_id"] is None
    assert data["config_entry_id"] == "entry-1"
