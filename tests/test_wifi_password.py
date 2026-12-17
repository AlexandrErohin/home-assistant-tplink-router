import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from homeassistant.helpers.restore_state import RestoreEntity
import homeassistant.util.dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory
from tplinkrouterc6u import Connection, WifiStatus

from custom_components.tplink_router.coordinator import TPLinkRouterCoordinator
from custom_components.tplink_router.sensor import TPLinkWifiPasswordSensor
from custom_components.tplink_router import async_remove_entry
from custom_components.tplink_router.wifi_password import (
    FINGERPRINT_ROUNDS,
    WIFI_PASSWORD_POLL_EVERY,
    WifiChangeStore,
    async_remove_change_store,
    band_channels,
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


def test_collect_keeps_last_password_when_encrypted_key_is_blank():
    previous = {"host_2g": {"ssid": "Home", "password": "old", "encryption": "psk"}}
    router = WifiRouter({Connection.HOST_2G: _wifi("Home", key="", encryption="psk")})
    result = collect_wifi_passwords(router, _status(wifi_2g_enable=True), LOG, default=previous)
    assert result == previous
    first = collect_wifi_passwords(router, _status(wifi_2g_enable=True), LOG)
    assert first == {}


def test_collect_drops_network_gone_from_status():
    previous = {"iot_5g": {"ssid": "IoT", "password": "x"}}
    result = collect_wifi_passwords(WifiRouter({}), _status(), LOG, default=previous)
    assert result == {}


def test_wifi_qr_escapes_and_handles_open_and_hidden():
    assert wifi_qr("My;Net", 'p:a,s"s\\') == 'WIFI:T:WPA;S:My\\;Net;P:p\\:a\\,s\\"s\\\\;;'
    assert wifi_qr("Open", None) == "WIFI:T:nopass;S:Open;;"
    assert wifi_qr("Hid", "pw", hidden=True) == "WIFI:T:WPA;S:Hid;P:pw;H:true;;"
    assert wifi_qr("Six", "pw", encryption="wpa3_sae") == "WIFI:T:SAE;S:Six;P:pw;;"
    assert wifi_qr("Mix", "pw", encryption="wpa2_psk/wpa3_sae") == "WIFI:T:WPA;S:Mix;P:pw;;"
    assert wifi_qr("Old", "pw", encryption="wep") == "WIFI:T:WEP;S:Old;P:pw;;"


def test_supports_wifi_passwords():
    assert supports_wifi_passwords(WifiRouter({}))
    assert not supports_wifi_passwords(object())


def test_collect_returns_none_when_get_wifi_is_missing():
    assert collect_wifi_passwords(object(), _status(wifi_2g_enable=True), LOG) is None


def test_collect_returns_none_when_every_get_wifi_raises_and_is_not_called_again():
    router = WifiRouter({
        Connection.HOST_2G: RuntimeError("no form"),
        Connection.GUEST_2G: RuntimeError("no form"),
    })
    skip: set[str] = set()
    status = _status(wifi_2g_enable=True, guest_2g_enable=True)
    assert collect_wifi_passwords(router, status, LOG, skip=skip) is None
    assert skip == {"host_2g", "guest_2g"}
    router.calls.clear()
    assert collect_wifi_passwords(router, status, LOG, skip=skip) is None
    assert router.calls == []


def test_collect_skips_only_the_connection_that_raises():
    router = WifiRouter({
        Connection.HOST_2G: _wifi("Home"),
        Connection.HOST_5G: ValueError("no form"),
    })
    skip: set[str] = set()
    status = _status(wifi_2g_enable=True, wifi_5g_enable=True)
    result = collect_wifi_passwords(router, status, LOG, skip=skip)
    assert set(result) == {"host_2g"}
    assert result["host_2g"]["ssid"] == "Home"
    assert skip == {"host_5g"}
    router.calls.clear()
    again = collect_wifi_passwords(router, status, LOG, default=result, skip=skip)
    assert router.calls == [Connection.HOST_2G]
    assert "host_5g" not in again
    assert again["host_2g"]["ssid"] == "Home"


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


def test_coordinator_counts_a_password_poll_once_when_the_first_attempt_fails():
    router = WifiRouter({Connection.HOST_2G: _wifi("Home")})
    router.authorize = Mock()
    router.logout = Mock()
    attempts = {"n": 0}

    def get_status():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise TimeoutError("timeout")
        return _status(wifi_2g_enable=True)

    router.get_status = get_status
    coord = _coordinator(router, {})
    coord.retries = 3
    asyncio.run(coord._async_update_data())
    assert coord._wifi_password_poll_count == 1
    assert len(router.calls) == 1
    assert coord.wifi_passwords["host_2g"]["ssid"] == "Home"


def test_coordinator_stops_polling_when_get_wifi_raises():
    router = WifiRouter({Connection.HOST_2G: RuntimeError("no form")})
    router.authorize = Mock()
    router.logout = Mock()
    router.get_status = Mock(return_value=_status(wifi_2g_enable=True))
    coord = _coordinator(router, {})
    asyncio.run(coord._async_update_data())
    assert coord.wifi_passwords is None
    assert len(router.calls) == 1
    for _ in range(WIFI_PASSWORD_POLL_EVERY):
        asyncio.run(coord._async_update_data())
    assert len(router.calls) == 1
    assert coord.wifi_passwords is None


def test_coordinator_does_not_poll_a_connection_that_raised():
    router = WifiRouter({
        Connection.HOST_2G: _wifi("Home"),
        Connection.HOST_5G: ValueError("no form"),
    })
    router.authorize = Mock()
    router.logout = Mock()
    router.get_status = Mock(return_value=_status(wifi_2g_enable=True, wifi_5g_enable=True))
    coord = _coordinator(router, {})
    asyncio.run(coord._async_update_data())
    assert set(coord.wifi_passwords) == {"host_2g"}
    assert coord._wifi_password_unsupported == {"host_5g"}
    router.calls.clear()
    for _ in range(WIFI_PASSWORD_POLL_EVERY):
        asyncio.run(coord._async_update_data())
    assert router.calls == [Connection.HOST_2G]


def test_coordinator_skips_passwords_when_disabled():
    router = WifiRouter({Connection.HOST_2G: _wifi("Home")})
    router.authorize = Mock()
    router.logout = Mock()
    router.get_status = Mock(return_value=_status(wifi_2g_enable=True))
    coord = _coordinator(router, None)
    asyncio.run(coord._async_update_data())
    assert router.calls == []
    assert coord.wifi_passwords is None


def _sensor(networks, key="guest_2g", store=None):
    coordinator = SimpleNamespace(
        wifi_passwords=networks,
        unique_id="entry1",
        device_info={"identifiers": {("tplink_router", "aa")}},
        last_update_success=True,
        async_add_listener=Mock(return_value=Mock()),
    )
    return TPLinkWifiPasswordSensor(coordinator, key, store), coordinator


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


SALT = bytes.fromhex("00112233445566778899aabbccddeeff")
STORE_KEY = "tplink_router.wifi_password_changes.entry_1"
UNIQUE_ID = "entry1_tplink_router_wifi_password_guest_2g"


def test_sensor_is_not_a_restore_entity():
    # A restore entity would persist the password with its attributes.
    assert not issubclass(TPLinkWifiPasswordSensor, RestoreEntity)


def test_fingerprint_is_salted_pbkdf2():
    expected = hashlib.pbkdf2_hmac("sha256", b"Guest\x00one", SALT, 100_000).hex()
    assert FINGERPRINT_ROUNDS == 100_000
    assert password_fingerprint(SALT, "Guest", "one") == expected
    assert password_fingerprint(SALT, "Guest", "two") != expected
    assert password_fingerprint(b"\x01" * 16, "Guest", "one") != expected
    assert password_fingerprint(SALT, None, None) == hashlib.pbkdf2_hmac(
        "sha256", b"\x00", SALT, 100_000
    ).hex()


async def _added(hass, networks, store):
    sensor, coordinator = _sensor(networks, store=store)
    sensor.hass = hass
    sensor.entity_id = "sensor.guest_2_4ghz_wi_fi_password"
    sensor.async_write_ha_state = Mock()
    await sensor.async_added_to_hass()
    return sensor, coordinator


async def _update(hass, sensor):
    sensor._handle_coordinator_update()
    await hass.async_block_till_done()


async def test_sensor_state_moves_only_when_password_or_name_changes(hass):
    store = WifiChangeStore(hass, "entry_1")
    sensor, coordinator = await _added(hass, {"guest_2g": {"ssid": "Guest", "password": "one"}}, store)
    first = sensor.native_value
    assert isinstance(first, datetime)
    assert store.get(UNIQUE_ID) == (password_fingerprint(store.salt, "Guest", "one"), first)

    await _update(hass, sensor)
    assert sensor.native_value == first
    assert sensor.async_write_ha_state.call_count == 1

    coordinator.wifi_passwords = {"guest_2g": {"ssid": "Guest", "password": "two"}}
    await _update(hass, sensor)
    second = sensor.native_value
    assert second > first
    assert store.get(UNIQUE_ID) == (password_fingerprint(store.salt, "Guest", "two"), second)

    coordinator.wifi_passwords = {"guest_2g": {"ssid": "Visitors", "password": "two"}}
    await _update(hass, sensor)
    assert sensor.native_value > second


@pytest.mark.parametrize(("stored_password", "keeps_time"), [("one", True), ("old", False)])
async def test_sensor_restart_is_not_a_change(hass, hass_storage, stored_password, keeps_time):
    stored_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": {
        "salt": SALT.hex(),
        "sensors": {UNIQUE_ID: {
            "fingerprint": password_fingerprint(SALT, "Guest", stored_password),
            "changed_at": stored_at.isoformat(),
        }},
    }}
    store = WifiChangeStore(hass, "entry_1")
    sensor, _ = await _added(hass, {"guest_2g": {"ssid": "Guest", "password": "one"}}, store)
    assert (sensor.native_value == stored_at) is keeps_time
    assert store.get(UNIQUE_ID)[0] == password_fingerprint(SALT, "Guest", "one")


async def test_sensor_without_store_and_late_first_read(hass):
    sensor, _ = await _added(hass, {"guest_2g": {"ssid": "Guest", "password": "one"}}, None)
    assert isinstance(sensor.native_value, datetime)

    store = WifiChangeStore(hass, "entry_1")
    late, coordinator = await _added(hass, {}, store)
    assert late.native_value is None
    coordinator.wifi_passwords = {"guest_2g": {"ssid": "Guest", "password": "one"}}
    await _update(hass, late)
    assert late.native_value is not None
    assert store.get(UNIQUE_ID)[1] == late.native_value
    assert late.async_write_ha_state.call_count == 2


@pytest.mark.parametrize("stored", [{"salt": "short"}, {"salt": 5}, ["not", "a", "dict"]])
async def test_store_with_bad_salt_starts_over(hass, hass_storage, stored):
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": stored}
    store = WifiChangeStore(hass, "entry_1")
    await store.async_load()
    await store.async_load()
    assert len(store.salt) == 16
    assert store.get(UNIQUE_ID) == (None, None)


async def test_store_reads_records_and_ignores_bad_ones(hass, hass_storage):
    when = datetime(2026, 1, 1, tzinfo=timezone.utc)
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": {
        "salt": SALT.hex(),
        "sensors": {
            UNIQUE_ID: {"fingerprint": "abc", "changed_at": when.isoformat()},
            "broken": "nope",
            "no_time": {"fingerprint": "abc"},
        },
    }}
    store = WifiChangeStore(hass, "entry_1")
    await store.async_load()
    assert store.salt == SALT
    assert store.get(UNIQUE_ID) == ("abc", when)
    assert store.get("broken") == (None, None)
    assert store.get("no_time") == ("abc", None)


async def test_store_must_be_loaded_first(hass):
    store = WifiChangeStore(hass, "entry_1")
    with pytest.raises(RuntimeError, match=r"^Wi-Fi change store used before async_load$"):
        _ = store.salt
    with pytest.raises(RuntimeError):
        store.get(UNIQUE_ID)
    with pytest.raises(RuntimeError):
        store.set(UNIQUE_ID, "abc", datetime.now(timezone.utc))


async def test_store_saves_only_time_and_fingerprint(hass, hass_storage):
    store = WifiChangeStore(hass, "entry_1")
    await store.async_load()
    when = datetime(2026, 2, 3, 4, 5, 6, tzinfo=timezone.utc)
    fingerprint = password_fingerprint(store.salt, "Guest", "guestpass")
    store.set(UNIQUE_ID, fingerprint, when)
    # Home Assistant 2026.11 moved the private flag from the store to its file IO.
    io = getattr(store._store, "_io", store._store)
    assert io._private is True
    start = dt_util.utcnow()
    async_fire_time_changed(hass, start + timedelta(seconds=5))
    await hass.async_block_till_done()
    assert STORE_KEY not in hass_storage
    async_fire_time_changed(hass, start + timedelta(seconds=11))
    await hass.async_block_till_done()
    saved = hass_storage[STORE_KEY]
    assert saved["data"] == {
        "salt": store.salt.hex(),
        "sensors": {UNIQUE_ID: {"fingerprint": fingerprint, "changed_at": when.isoformat()}},
    }
    assert "guestpass" not in json.dumps(saved)


async def test_remove_entry_deletes_store(hass, hass_storage):
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": {}}
    await async_remove_entry(hass, SimpleNamespace(entry_id="entry_1"))
    assert STORE_KEY not in hass_storage
    await async_remove_change_store(hass, "entry_1")
    assert STORE_KEY not in hass_storage


def test_sensor_unavailable_without_network():
    sensor, _ = _sensor({})
    assert sensor.extra_state_attributes is None


def test_collect_keeps_a_fixed_channel_and_drops_auto():
    """get_wifi reports the configured channel; Auto (None / 0) is not a channel."""
    fixed = _wifi("Home")
    fixed.channel = 6
    auto = _wifi("Home-5G")
    auto.channel = None
    zero = _wifi("Home-IoT", key="iotpass1")
    zero.channel = 0
    router = WifiRouter({
        Connection.HOST_2G: fixed,
        Connection.HOST_5G: auto,
        Connection.IOT_2G: zero,
    })
    status = _status(wifi_2g_enable=True, wifi_5g_enable=True, iot_2g_enable=True)
    result = collect_wifi_passwords(router, status, LOG)
    assert result["host_2g"]["channel"] == 6
    assert result["host_5g"]["channel"] is None
    assert result["iot_2g"]["channel"] is None


def test_band_channels_reads_the_main_network_of_each_band():
    networks = {
        "host_2g": {"channel": 6},
        "host_5g": {"channel": 149},
        "host_6g": {"channel": None},
        # Guest / IoT share the band's radio; their own field is never used.
        "guest_2g": {"channel": 11},
    }
    assert band_channels(networks) == {"2G": 6, "5G": 149}
    assert band_channels(None) == {}
    assert band_channels({"host_2g": {"channel": True}}) == {}


def test_sensor_shows_the_channel():
    sensor, _ = _sensor({"host_2g": {"ssid": "Home", "password": "secret123", "hidden": False,
                                     "enabled": True, "channel": 6}}, key="host_2g")
    assert sensor.extra_state_attributes["channel"] == 6


def test_guest_and_iot_sensors_use_the_main_network_channel():
    """Guest / IoT forms often omit channel; the attribute is the band's main radio."""
    networks = {
        "host_2g": {"ssid": "Home", "password": "secret123", "hidden": False,
                    "enabled": True, "channel": 6},
        "guest_2g": {"ssid": "Guest", "password": "guestpass", "hidden": False,
                     "enabled": True, "channel": 11},
        "iot_2g": {"ssid": "IoT", "password": "iotpass12", "hidden": False,
                   "enabled": True, "channel": None},
    }
    guest, _ = _sensor(networks, key="guest_2g")
    iot, _ = _sensor(networks, key="iot_2g")
    assert guest.extra_state_attributes["channel"] == 6
    assert iot.extra_state_attributes["channel"] == 6
