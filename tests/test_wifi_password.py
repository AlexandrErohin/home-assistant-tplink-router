import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory
from tplinkrouterc6u import Connection, WifiStatus

from custom_components.tplink_router.coordinator import TPLinkRouterCoordinator
from custom_components.tplink_router.sensor import TPLinkWifiPasswordSensor
from custom_components.tplink_router.wifi_password import (
    WIFI_PASSWORD_POLL_EVERY,
    collect_wifi_passwords,
    password_fingerprint,
    supports_wifi_passwords,
    wifi_qr,
)

LOG = logging.getLogger("test")


def _status(**enabled):
    fields = {
        "wifi_2g_enable": None, "wifi_5g_enable": None, "wifi_6g_enable": None,
        "guest_2g_enable": None, "guest_5g_enable": None, "guest_6g_enable": None,
        "iot_2g_enable": None, "iot_5g_enable": None, "iot_6g_enable": None,
    }
    fields.update(enabled)
    return SimpleNamespace(**fields)


class WifiRouter:
    def __init__(self, networks):
        self.networks = networks
        self.calls = []

    def get_wifi(self, connection):
        self.calls.append(connection)
        value = self.networks[connection]
        if isinstance(value, Exception):
            raise value
        return value


def _wifi(ssid, key="secret123", encryption="psk", enable=True, hidden=False):
    return WifiStatus(enable=enable, ssid=ssid, hidden=hidden, encryption=encryption, psk_key=key)


def test_collect_reads_only_networks_in_status():
    router = WifiRouter({
        Connection.HOST_2G: _wifi("Home"),
        Connection.GUEST_5G: _wifi("Home-Guest", key="guestpass", enable=False),
        Connection.IOT_2G: _wifi("Home-IoT", key="iotpass1"),
    })
    status = _status(wifi_2g_enable=True, guest_5g_enable=False, iot_2g_enable=True)
    result = collect_wifi_passwords(router, status, LOG)
    assert set(result) == {"host_2g", "guest_5g", "iot_2g"}
    assert result["guest_5g"]["password"] == "guestpass"
    assert result["guest_5g"]["enabled"] is False
    assert set(router.calls) == {Connection.HOST_2G, Connection.GUEST_5G, Connection.IOT_2G}


def test_collect_open_network_has_no_password():
    router = WifiRouter({Connection.GUEST_2G: _wifi("Open", key="leftover", encryption="none")})
    result = collect_wifi_passwords(router, _status(guest_2g_enable=True), LOG)
    assert result["guest_2g"]["password"] is None


def test_collect_keeps_last_value_when_read_fails():
    previous = {"host_2g": {"ssid": "Home", "password": "old"}}
    router = WifiRouter({Connection.HOST_2G: RuntimeError("timeout")})
    result = collect_wifi_passwords(router, _status(wifi_2g_enable=True), LOG, default=previous)
    assert result == previous


def test_collect_drops_network_gone_from_status():
    previous = {"iot_5g": {"ssid": "IoT", "password": "x"}}
    result = collect_wifi_passwords(WifiRouter({}), _status(), LOG, default=previous)
    assert result == {}


def test_wifi_qr_escapes_and_handles_open_and_hidden():
    assert wifi_qr("My;Net", 'p:a,s"s\\') == 'WIFI:T:WPA;S:My\\;Net;P:p\\:a\\,s\\"s\\\\;;'
    assert wifi_qr("Open", None) == "WIFI:T:nopass;S:Open;;"
    assert wifi_qr("Hid", "pw", hidden=True) == "WIFI:T:WPA;S:Hid;P:pw;H:true;;"


def test_supports_wifi_passwords():
    assert supports_wifi_passwords(WifiRouter({}))
    assert not supports_wifi_passwords(object())


def _coordinator(router, wifi_passwords):
    coord = TPLinkRouterCoordinator.__new__(TPLinkRouterCoordinator)
    coord.hass = SimpleNamespace(async_add_executor_job=None)

    async def run(fn, *args):
        return fn(*args)

    coord.hass.async_add_executor_job = run
    coord.router = router
    coord.retries = 1
    coord.backoff_seconds = 0
    coord._lock = asyncio.Lock()
    coord.scan_stopped_at = None
    coord._shutting_down = False
    for name in ("lte_status", "serving_cells", "vpn_server_status", "vpn_client_status", "port_status",
                 "reservations", "mesh_nodes", "mesh_ap_list", "repeater_status", "led_status",
                 "access_control", "blocked_devices"):
        setattr(coord, name, None)
    coord._access_control_poll_count = 0
    coord.wifi_passwords = wifi_passwords
    coord._wifi_password_poll_count = 0
    coord.logger = LOG
    coord._sms_hashes = set()
    coord.new_sms = []
    return coord


def test_coordinator_polls_passwords_every_nth_cycle_in_same_session():
    router = WifiRouter({Connection.HOST_2G: _wifi("Home")})
    router.authorize = Mock()
    router.logout = Mock()
    router.get_status = Mock(return_value=_status(wifi_2g_enable=True))
    coord = _coordinator(router, {})

    for _ in range(WIFI_PASSWORD_POLL_EVERY + 1):
        asyncio.run(coord._async_update_data())

    assert len(router.calls) == 2  # first poll and poll N+1
    assert router.authorize.call_count == WIFI_PASSWORD_POLL_EVERY + 1
    assert coord.wifi_passwords["host_2g"]["ssid"] == "Home"


def test_coordinator_skips_passwords_when_disabled():
    router = WifiRouter({Connection.HOST_2G: _wifi("Home")})
    router.authorize = Mock()
    router.logout = Mock()
    router.get_status = Mock(return_value=_status(wifi_2g_enable=True))
    coord = _coordinator(router, None)
    asyncio.run(coord._async_update_data())
    assert router.calls == []
    assert coord.wifi_passwords is None


def _sensor(networks, key="guest_2g"):
    coordinator = SimpleNamespace(
        wifi_passwords=networks,
        unique_id="entry1",
        device_info={"identifiers": {("tplink_router", "aa")}},
        last_update_success=True,
    )
    return TPLinkWifiPasswordSensor(coordinator, key), coordinator


def test_sensor_attributes_and_metadata():
    sensor, _ = _sensor({"guest_2g": {"ssid": "Guest", "password": "guestpass", "hidden": False,
                                      "enabled": True}})
    assert sensor.unique_id == "entry1_tplink_router_wifi_password_guest_2g"
    assert sensor.translation_key == "wifi_password"
    assert sensor.translation_placeholders == {"network": "Guest 2.4GHz"}
    assert sensor.suggested_object_id == "Guest 2.4GHz Wi-Fi password"
    assert sensor.device_class is SensorDeviceClass.TIMESTAMP
    assert sensor.entity_category is EntityCategory.DIAGNOSTIC
    assert {"password", "wifi_qr"} <= sensor._unrecorded_attributes
    attrs = sensor.extra_state_attributes
    assert attrs["ssid"] == "Guest"
    assert attrs["password"] == "guestpass"
    assert attrs["wifi_qr"] == "WIFI:T:WPA;S:Guest;P:guestpass;;"
    assert attrs["network"] == "guest"


def test_sensor_state_moves_only_when_password_or_name_changes():
    sensor, coordinator = _sensor({"guest_2g": {"ssid": "Guest", "password": "one"}})
    sensor._check_change()
    first = sensor.native_value
    assert isinstance(first, datetime)

    sensor._check_change()
    assert sensor.native_value == first

    coordinator.wifi_passwords = {"guest_2g": {"ssid": "Guest", "password": "two"}}
    sensor._check_change()
    assert sensor.native_value > first


def test_sensor_keeps_restored_time_when_password_unchanged():
    sensor, _ = _sensor({"guest_2g": {"ssid": "Guest", "password": "one"}})
    restored = datetime(2026, 1, 1, tzinfo=datetime.now().astimezone().tzinfo)
    sensor._changed_at = restored
    sensor._fingerprint = password_fingerprint("Guest", "one")
    sensor._check_change()
    assert sensor.native_value == restored
    stored = sensor.extra_restore_state_data.as_dict()
    assert stored["fingerprint"] == password_fingerprint("Guest", "one")
    assert stored["native_value"]["isoformat"] == restored.isoformat()


def test_sensor_unavailable_without_network():
    sensor, _ = _sensor({})
    assert sensor.extra_state_attributes is None
