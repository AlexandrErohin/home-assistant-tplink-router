import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import voluptuous as vol

from homeassistant.core import SupportsResponse

from custom_components.tplink_router import GET_SMS_SCHEMA, register_services
from custom_components.tplink_router.const import DOMAIN
from custom_components.tplink_router.coordinator import TPLinkRouterCoordinator


class FakeHass:
    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


def _sms(unread=True, content="hello"):
    return SimpleNamespace(
        id=1,
        sender="+1234567890",
        content=content,
        received_at=datetime(2026, 12, 8, 12, 0),
        unread=unread,
    )


def test_get_sms_requires_router_and_allows_optional_unread_filter():
    with pytest.raises(vol.Invalid):
        GET_SMS_SCHEMA({"unread_only": True})

    assert GET_SMS_SCHEMA({"device": "router-1"}) == {
        "device": "router-1",
        "unread_only": False,
    }
    assert GET_SMS_SCHEMA({"device": "router-1", "unread_only": True})["unread_only"]


@pytest.mark.asyncio
async def test_coordinator_get_sms_uses_authenticated_request_and_filters_unread():
    router = Mock()
    router.get_sms.return_value = [_sms(unread=True), _sms(unread=False, content="read")]
    coordinator = TPLinkRouterCoordinator.__new__(TPLinkRouterCoordinator)
    coordinator.router = router
    coordinator.hass = FakeHass()
    coordinator._lock = asyncio.Lock()

    messages = await coordinator.get_sms(unread_only=True)

    assert [sms.content for sms in messages] == ["hello"]
    router.authorize.assert_called_once_with()
    router.get_sms.assert_called_once_with()
    router.logout.assert_called_once_with()


@pytest.mark.asyncio
async def test_get_sms_service_returns_router_scoped_stable_records():
    services = Mock()
    services.has_service.return_value = False
    hass = SimpleNamespace(services=services)
    router = SimpleNamespace(get_sms=Mock())
    coordinator = SimpleNamespace(
        router=router,
        unique_id="entry-router-1",
        get_sms=AsyncMock(return_value=[_sms()]),
        support_dhcp_reservations=False,
        blocked_devices=None,
    )

    register_services(hass, coordinator)
    kwargs = services.async_register.call_args.kwargs
    assert services.async_register.call_args.args[:2] == (DOMAIN, "get_sms")
    assert kwargs["supports_response"] is SupportsResponse.ONLY

    service_call = SimpleNamespace(data={"device": "device-1", "unread_only": True})
    with patch(
        "custom_components.tplink_router.get_coordinator_for_device",
        return_value=coordinator,
    ) as get_coordinator:
        handler = services.async_register.call_args.args[2]
        first = await handler(service_call)
        second = await handler(service_call)
        coordinator.unique_id = "entry-router-2"
        other_router = await handler(service_call)

    get_coordinator.assert_called_with(hass, "device-1", "get_sms")
    coordinator.get_sms.assert_any_await(True)
    assert first == second
    assert first["messages"] == [
        {
            "message_id": first["messages"][0]["message_id"],
            "sender": "+1234567890",
            "content": "hello",
            "received_at": "2026-12-08T12:00:00",
            "unread": True,
        }
    ]
    assert first["messages"][0]["message_id"] != "entry-router-1"
    assert first["messages"][0]["message_id"] != other_router["messages"][0]["message_id"]
