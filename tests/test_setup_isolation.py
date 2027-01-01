import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.exceptions import ConfigEntryNotReady

import requests
from tplinkrouterc6u import AuthorizeError, ClientException, TPLinkSG108EClient, WifiStatus

from custom_components.tplink_router import async_setup_entry, async_unload_entry
from custom_components.tplink_router.const import DOMAIN
from custom_components.tplink_router.coordinator import TPLinkRouterCoordinator


class FakeHass:
    def __init__(self):
        self.data = {}
        self.config_entries = Mock()
        self.config_entries.async_forward_entry_setups = AsyncMock()
        self.bus = Mock()

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


def _entry(**overrides):
    entry = Mock()
    entry.entry_id = "entry-1"
    entry.options = {}
    entry.pref_disable_polling = False
    entry.pref_disable_new_entities = False
    entry.title = "Test router"
    entry.unique_id = None
    entry.version = 1
    entry.minor_version = 1
    entry.data = {
        "host": "192.168.1.254",
        "password": "pass",
        "username": "admin",
        "verify_ssl": False,
        "client_class": "TPLinkSG108EClient",
        "scan_interval": 60,
        "support_tracker": True,
        "support_vpn": True,
    }
    entry.data.update(overrides)
    entry.async_on_unload = Mock()
    entry.add_update_listener = Mock(return_value=Mock())
    return entry


def _firmware_status():
    firmware = Mock()
    firmware.model = "TL-SG108E"
    firmware.firmware_version = "1.0.0"
    firmware.hardware_version = "6.0"
    status = Mock()
    status.lan_macaddr = "00:11:22:33:44:55"
    return firmware, status


class PlainClient:
    """Client without LED set API (led_status alone must not enable LED)."""

    def __init__(self):
        firmware, status = _firmware_status()
        self.host = "http://192.168.1.254"
        self.get_firmware = Mock(return_value=firmware)
        self.get_status = Mock(return_value=status)
        self.authorize = Mock()
        self.logout = Mock()
        self.led_status = Mock(return_value=True)


def _sg108e_client(*, led_status):
    client = TPLinkSG108EClient.__new__(TPLinkSG108EClient)
    firmware, status = _firmware_status()
    client.host = "http://192.168.1.254"
    client.get_firmware = Mock(return_value=firmware)
    client.get_status = Mock(return_value=status)
    client.led_status = led_status
    client.set_led = Mock()
    client.authorize = Mock()
    client.logout = Mock()
    return client


def _unreachable_error():
    """Build the error the C6U client raises when the router does not answer."""
    try:
        try:
            raise requests.exceptions.ConnectionError(
                OSError(113, "Host is unreachable")
            )
        except Exception as error:
            raise ClientException(
                f"TplinkRouter - TplinkRouterProvider - Cannot authorize! Error - {error}; Response - None"
            )
    except ClientException as wrapped:
        return wrapped


def _setup_with_request_error(error):
    hass = FakeHass()
    entry = _entry()
    with patch.object(
        TPLinkRouterCoordinator, "get_client_by_class", return_value=Mock(return_value=Mock())
    ), patch.object(TPLinkRouterCoordinator, "request", side_effect=error):
        return asyncio.run(async_setup_entry(hass, entry))


def test_async_setup_entry_retries_when_router_is_unreachable():
    """An unreachable router fails only this entry, and Home Assistant retries it."""
    with pytest.raises(ConfigEntryNotReady, match="TPLink Router setup failed for"):
        _setup_with_request_error(_unreachable_error())


def test_async_setup_entry_fails_without_retry_on_wrong_password(caplog):
    """Bad credentials must not retry, or the router may lock the account."""
    with caplog.at_level(logging.ERROR):
        assert _setup_with_request_error(AuthorizeError("Login failed: wrong password")) is False
    assert "TPLink Router setup failed for" in caplog.text


def test_async_setup_entry_retries_when_client_init_fails():
    """An unreachable router fails only this entry, and Home Assistant retries it."""
    hass = FakeHass()
    entry = _entry()
    del entry.data["client_class"]
    with patch.object(
        TPLinkRouterCoordinator,
        "get_client",
        side_effect=Exception("connection timed out"),
    ):
        with pytest.raises(ConfigEntryNotReady, match="TPLink Router setup failed for"):
            asyncio.run(async_setup_entry(hass, entry))


def _setup_success_patches(get_client=None, get_client_by_class=None):
    patches = [
        patch(
            "custom_components.tplink_router.collect_mesh_nodes", return_value=None
        ),
        patch("custom_components.tplink_router.register_services"),
        patch("custom_components.tplink_router._async_add_listeners"),
        patch(
            "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__",
            return_value=None,
        ),
        patch("custom_components.tplink_router.device_registry.async_get", return_value=Mock()),
    ]
    if get_client is not None:
        patches.append(patch.object(TPLinkRouterCoordinator, "get_client", get_client))
    if get_client_by_class is not None:
        patches.append(
            patch.object(TPLinkRouterCoordinator, "get_client_by_class", get_client_by_class)
        )
    return patches


def test_async_setup_entry_redetects_unknown_client_class():
    """A stored class that left the library registry re-runs full detection."""
    hass = FakeHass()
    entry = _entry(client_class="TplinkRemovedRouter")
    client = _sg108e_client(led_status=Mock(return_value=True))
    get_client = AsyncMock(return_value=client)
    get_client_by_class = Mock()

    patches = _setup_success_patches(get_client=get_client, get_client_by_class=get_client_by_class)
    for item in patches:
        item.start()
    try:
        assert asyncio.run(async_setup_entry(hass, entry)) is True
    finally:
        for item in patches:
            item.stop()

    get_client.assert_awaited_once()
    get_client_by_class.assert_not_called()
    hass.config_entries.async_update_entry.assert_called_once()
    updated = hass.config_entries.async_update_entry.call_args.kwargs["data"]
    assert updated["client_class"] == "TPLinkSG108EClient"


def test_async_setup_entry_keeps_registered_client_class():
    """A stored class that is still registered does not re-run detection."""
    hass = FakeHass()
    entry = _entry(client_class="TPLinkSG108EClient")
    client = _sg108e_client(led_status=Mock(return_value=True))
    get_client = AsyncMock()
    get_client_by_class = Mock(return_value=Mock(return_value=client))

    patches = _setup_success_patches(get_client=get_client, get_client_by_class=get_client_by_class)
    for item in patches:
        item.start()
    try:
        assert asyncio.run(async_setup_entry(hass, entry)) is True
    finally:
        for item in patches:
            item.stop()

    get_client.assert_not_called()
    get_client_by_class.assert_called_once_with("TPLinkSG108EClient")
    hass.config_entries.async_update_entry.assert_not_called()


def test_async_setup_entry_reads_sg108e_led_successfully():
    hass = FakeHass()
    entry = _entry(client_class="TPLinkSG108EClient")
    client = _sg108e_client(led_status=Mock(return_value=True))

    with patch.object(
        TPLinkRouterCoordinator, "get_client_by_class", return_value=Mock(return_value=client)
    ), patch(
        "custom_components.tplink_router.collect_mesh_nodes", return_value=None
    ), patch(
        "custom_components.tplink_router.register_services"
    ), patch(
        "custom_components.tplink_router._async_add_listeners"
    ), patch(
        "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__",
        return_value=None,
    ), patch(
        "custom_components.tplink_router.device_registry.async_get",
        return_value=Mock(),
    ):
        assert asyncio.run(async_setup_entry(hass, entry)) is True

    client.led_status.assert_called_once()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.led_status is True


def test_async_setup_entry_led_failure_does_not_fail_setup(caplog):
    hass = FakeHass()
    entry = _entry(client_class="TPLinkSG108EClient")
    client = _sg108e_client(
        led_status=Mock(side_effect=RuntimeError("led page unavailable"))
    )

    with patch.object(
        TPLinkRouterCoordinator, "get_client_by_class", return_value=Mock(return_value=client)
    ), patch(
        "custom_components.tplink_router.collect_mesh_nodes", return_value=None
    ), patch(
        "custom_components.tplink_router.register_services"
    ), patch(
        "custom_components.tplink_router._async_add_listeners"
    ), patch(
        "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__",
        return_value=None,
    ), patch(
        "custom_components.tplink_router.device_registry.async_get",
        return_value=Mock(),
    ), caplog.at_level(logging.DEBUG):
        assert asyncio.run(async_setup_entry(hass, entry)) is True

    client.led_status.assert_called_once()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.led_status is None
    assert "led_status failed" in caplog.text


def test_async_setup_entry_skips_led_without_set_led():
    hass = FakeHass()
    entry = _entry()
    client = PlainClient()

    with patch.object(
        TPLinkRouterCoordinator, "get_client_by_class", return_value=Mock(return_value=client)
    ), patch(
        "custom_components.tplink_router.collect_mesh_nodes", return_value=None
    ), patch(
        "custom_components.tplink_router.register_services"
    ), patch(
        "custom_components.tplink_router._async_add_listeners"
    ), patch(
        "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__",
        return_value=None,
    ), patch(
        "custom_components.tplink_router.device_registry.async_get",
        return_value=Mock(),
    ):
        assert asyncio.run(async_setup_entry(hass, entry)) is True

    client.led_status.assert_not_called()
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.led_status is None


class _WifiProbeClient:
    """Minimal client so hasattr(get_wifi) is real, unlike a bare Mock."""

    def __init__(self, get_wifi):
        self.host = "http://192.168.1.254"
        self.get_wifi = get_wifi
        self.authorize = Mock()
        self.logout = Mock()

    def get_firmware(self):
        firmware, _status = _firmware_status()
        return firmware

    def get_status(self):
        return SimpleNamespace(lan_macaddr="00:11:22:33:44:55", wifi_2g_enable=True)


def _setup_wifi_probe(entry, client, caplog=None):
    hass = FakeHass()
    patches = [
        patch.object(
            TPLinkRouterCoordinator, "get_client_by_class", return_value=Mock(return_value=client)
        ),
        patch("custom_components.tplink_router.collect_mesh_nodes", return_value=None),
        patch("custom_components.tplink_router.register_services"),
        patch("custom_components.tplink_router._async_add_listeners"),
        patch(
            "homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__",
            return_value=None,
        ),
        patch("custom_components.tplink_router.device_registry.async_get", return_value=Mock()),
    ]
    for item in patches:
        item.start()
    try:
        if caplog is not None:
            with caplog.at_level(logging.DEBUG):
                assert asyncio.run(async_setup_entry(hass, entry)) is True
        else:
            assert asyncio.run(async_setup_entry(hass, entry)) is True
    finally:
        for item in patches:
            item.stop()
    return hass.data[DOMAIN][entry.entry_id]


def test_async_setup_entry_does_not_call_get_wifi_when_option_is_off():
    get_wifi = Mock(return_value=WifiStatus(True, "Home", False, "psk", "secret"))
    coordinator = _setup_wifi_probe(_entry(), _WifiProbeClient(get_wifi))
    get_wifi.assert_not_called()
    assert coordinator.wifi_passwords is None


def test_async_setup_entry_disables_wifi_passwords_when_get_wifi_raises(caplog):
    get_wifi = Mock(side_effect=RuntimeError("no wifi page"))
    entry = _entry(support_wifi_passwords=True)
    coordinator = _setup_wifi_probe(entry, _WifiProbeClient(get_wifi), caplog)
    get_wifi.assert_called_once()
    assert coordinator.wifi_passwords is None
    assert coordinator._wifi_password_unsupported == {"host_2g"}
    assert "get_wifi failed, Wi-Fi password sensors disabled" in caplog.text


def test_async_setup_entry_keeps_wifi_passwords_when_get_wifi_works():
    get_wifi = Mock(return_value=WifiStatus(True, "Home", False, "psk", "secret"))
    entry = _entry(support_wifi_passwords=True)
    coordinator = _setup_wifi_probe(entry, _WifiProbeClient(get_wifi))
    get_wifi.assert_called_once()
    assert coordinator.wifi_passwords["host_2g"]["ssid"] == "Home"
    assert coordinator.wifi_passwords["host_2g"]["password"] == "secret"


def test_async_setup_entry_passes_keep_session_option():
    get_wifi = Mock()
    assert _setup_wifi_probe(_entry(), _WifiProbeClient(get_wifi)).keep_session is False
    assert _setup_wifi_probe(_entry(keep_session=True), _WifiProbeClient(get_wifi)).keep_session is True


def test_async_unload_entry_stops_coordinator_before_platforms():
    call_order: list[str] = []

    async def _stop():
        call_order.append("stop")

    async def _unload_platforms(*_args, **_kwargs):
        call_order.append("unload_platforms")
        return True

    coordinator = Mock()
    coordinator.async_stop = AsyncMock(side_effect=_stop)
    hass = FakeHass()
    hass.data = {DOMAIN: {"entry-1": coordinator}}
    hass.config_entries.async_unload_platforms = AsyncMock(side_effect=_unload_platforms)
    hass.services = Mock()
    hass.services.has_service.return_value = False
    entry = _entry()

    assert asyncio.run(async_unload_entry(hass, entry)) is True
    assert call_order == ["stop", "unload_platforms"]
    assert "entry-1" not in hass.data[DOMAIN]
