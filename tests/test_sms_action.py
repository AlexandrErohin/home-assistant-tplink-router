import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import voluptuous as vol

from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError

from custom_components.tplink_router import GET_SMS_SCHEMA, register_services
from custom_components.tplink_router.coordinator import TPLinkRouterCoordinator


class FakeHass:
    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


def _sms(unread=True, content="hello", sender="+1234567890", received_at=None, sms_id=1):
    return SimpleNamespace(
        id=sms_id,
        sender=sender,
        content=content,
        received_at=received_at or datetime(2026, 12, 8, 12, 0),
        unread=unread,
    )


def _message_id(router_scope, sms):
    received_at = sms.received_at.isoformat()
    return hashlib.sha256(
        f"{router_scope}|{sms.sender}|{received_at}|{sms.content}".encode("utf-8")
    ).hexdigest()


def _service_coordinator(**overrides):
    coordinator = SimpleNamespace(
        router=SimpleNamespace(get_sms=Mock()),
        unique_id="entry-router-1",
        get_sms=AsyncMock(return_value=[_sms()]),
        support_dhcp_reservations=False,
        blocked_devices=None,
        lte_status=object(),
    )
    for key, value in overrides.items():
        setattr(coordinator, key, value)
    return coordinator


def _register(coordinator):
    services = Mock()
    services.has_service.return_value = False
    hass = SimpleNamespace(services=services)
    register_services(hass, coordinator)
    return hass, services


def test_get_sms_requires_router_and_allows_optional_unread_filter():
    with pytest.raises(vol.Invalid):
        GET_SMS_SCHEMA({"unread_only": True})

    assert GET_SMS_SCHEMA({"device": "router-1"}) == {
        "device": "router-1",
        "unread_only": False,
    }
    assert GET_SMS_SCHEMA({"device": "router-1", "unread_only": True})["unread_only"]


def test_get_sms_is_in_every_locale():
    root = Path("custom_components/tplink_router/translations")
    locales = sorted(root.glob("*.json"))
    assert [path.name for path in locales] == [
        "ar.json", "bg.json", "cs.json", "en.json", "es.json", "eu.json",
        "fr.json", "it.json", "ja.json", "nl.json", "pl.json", "pt.json",
        "sk.json", "sv.json", "tr.json",
    ]
    for path in locales:
        data = json.loads(path.read_text(encoding="utf-8"))
        get_sms = data["services"]["get_sms"]
        assert get_sms["name"]
        assert get_sms["description"]
        assert get_sms["fields"]["device"]["name"]
        assert get_sms["fields"]["unread_only"]["name"]


def test_coordinator_get_sms_uses_authenticated_request_and_filters_unread():
    router = Mock()
    router.get_sms.return_value = [_sms(unread=True), _sms(unread=False, content="read")]
    coordinator = TPLinkRouterCoordinator.__new__(TPLinkRouterCoordinator)
    coordinator.router = router
    coordinator.hass = FakeHass()
    coordinator._lock = asyncio.Lock()

    messages = asyncio.run(coordinator.get_sms(unread_only=True))
    all_messages = asyncio.run(coordinator.get_sms(unread_only=False))

    assert [sms.content for sms in messages] == ["hello"]
    assert [sms.content for sms in all_messages] == ["hello", "read"]
    assert router.authorize.call_count == 2
    assert router.get_sms.call_count == 2
    assert router.logout.call_count == 2


def test_get_sms_service_is_registered_only_with_lte():
    hass, services = _register(_service_coordinator(lte_status=None))
    registered = [call.args[1] for call in services.async_register.call_args_list]
    assert "get_sms" not in registered

    hass, services = _register(_service_coordinator())
    registered = {call.args[1]: call for call in services.async_register.call_args_list}
    assert registered["get_sms"].kwargs["supports_response"] is SupportsResponse.ONLY
    assert registered["get_sms"].kwargs["schema"] is GET_SMS_SCHEMA


def test_get_sms_service_returns_router_scoped_stable_records():
    first_sms = _sms()
    second_sms = _sms(content="second", received_at=datetime(2026, 12, 8, 12, 1), sms_id=2)
    coordinator = _service_coordinator(get_sms=AsyncMock(return_value=[first_sms, second_sms]))
    hass, services = _register(coordinator)
    handler = {call.args[1]: call for call in services.async_register.call_args_list}["get_sms"].args[2]

    service_call = SimpleNamespace(data={"device": "device-1", "unread_only": False})
    with patch(
        "custom_components.tplink_router.get_coordinator_for_device",
        return_value=coordinator,
    ) as get_coordinator:
        first = asyncio.run(handler(service_call))
        second = asyncio.run(handler(service_call))
        first_sms.unread = False
        after_read = asyncio.run(handler(service_call))
        coordinator.unique_id = "entry-router-2"
        other_router = asyncio.run(handler(service_call))

    get_coordinator.assert_called_with(hass, "device-1", "get_sms")
    coordinator.get_sms.assert_any_await(False)
    assert first == second
    assert first["messages"] == [
        {
            "message_id": _message_id("entry-router-1", first_sms),
            "sender": "+1234567890",
            "content": "hello",
            "received_at": "2026-12-08T12:00:00",
            "unread": True,
        },
        {
            "message_id": _message_id("entry-router-1", second_sms),
            "sender": "+1234567890",
            "content": "second",
            "received_at": "2026-12-08T12:01:00",
            "unread": True,
        },
    ]
    assert first["messages"][0]["message_id"] != first["messages"][1]["message_id"]
    assert after_read["messages"][0]["message_id"] == first["messages"][0]["message_id"]
    assert after_read["messages"][0]["unread"] is False
    assert other_router["messages"][0]["message_id"] == _message_id("entry-router-2", first_sms)
    assert first["messages"][0]["message_id"] != other_router["messages"][0]["message_id"]


def test_get_sms_service_raises_when_router_cannot_be_read():
    coordinator = _service_coordinator()
    hass, services = _register(coordinator)
    handler = {call.args[1]: call for call in services.async_register.call_args_list}["get_sms"].args[2]

    with patch(
        "custom_components.tplink_router.get_coordinator_for_device",
        return_value=None,
    ):
        with pytest.raises(ServiceValidationError):
            asyncio.run(handler(SimpleNamespace(data={"device": "missing", "unread_only": False})))
    coordinator.get_sms.assert_not_awaited()


def test_get_sms_service_returns_empty_list_after_successful_empty_read():
    coordinator = _service_coordinator(get_sms=AsyncMock(return_value=[]))
    hass, services = _register(coordinator)
    handler = {call.args[1]: call for call in services.async_register.call_args_list}["get_sms"].args[2]

    with patch(
        "custom_components.tplink_router.get_coordinator_for_device",
        return_value=coordinator,
    ):
        result = asyncio.run(
            handler(SimpleNamespace(data={"device": "device-1", "unread_only": True}))
        )

    assert result == {"messages": []}
    coordinator.get_sms.assert_awaited_once_with(True)
