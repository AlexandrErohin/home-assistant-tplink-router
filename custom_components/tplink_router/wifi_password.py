"""Wi-Fi network password readout (opt-in).

The router is asked for each network's settings (``get_wifi``) every
``WIFI_PASSWORD_POLL_EVERY`` polls. Only networks the router reports in
``get_status()`` (the same ones that get an on/off switch) are asked for.

The password is held in memory only: the sensor does not restore its state,
because Home Assistant would persist the attributes (password and QR payload)
in ``.storage/core.restore_state`` and every backup. To tell a restart from a
change, a private store keeps per sensor only the change time and a salted
PBKDF2 fingerprint of name and password.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime
from logging import Logger
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
import homeassistant.util.dt as dt_util
from tplinkrouterc6u import AbstractRouter, Connection, Status

from .const import DOMAIN
from .utils import safe_call

# Default scan interval is 30 s, so this is roughly every 5 minutes.
WIFI_PASSWORD_POLL_EVERY = 10


@dataclass(frozen=True)
class WifiNetworkDef:
    key: str
    connection: Connection
    status_property: str
    network: str
    band: str


WIFI_NETWORKS: tuple[WifiNetworkDef, ...] = (
    WifiNetworkDef("host_2g", Connection.HOST_2G, "wifi_2g_enable", "host", "2.4GHz"),
    WifiNetworkDef("host_5g", Connection.HOST_5G, "wifi_5g_enable", "host", "5GHz"),
    WifiNetworkDef("host_6g", Connection.HOST_6G, "wifi_6g_enable", "host", "6GHz"),
    WifiNetworkDef("guest_2g", Connection.GUEST_2G, "guest_2g_enable", "guest", "2.4GHz"),
    WifiNetworkDef("guest_5g", Connection.GUEST_5G, "guest_5g_enable", "guest", "5GHz"),
    WifiNetworkDef("guest_6g", Connection.GUEST_6G, "guest_6g_enable", "guest", "6GHz"),
    WifiNetworkDef("iot_2g", Connection.IOT_2G, "iot_2g_enable", "iot", "2.4GHz"),
    WifiNetworkDef("iot_5g", Connection.IOT_5G, "iot_5g_enable", "iot", "5GHz"),
    WifiNetworkDef("iot_6g", Connection.IOT_6G, "iot_6g_enable", "iot", "6GHz"),
)
WIFI_NETWORK_BY_KEY = {n.key: n for n in WIFI_NETWORKS}


def supports_wifi_passwords(router: AbstractRouter) -> bool:
    return callable(getattr(router, "get_wifi", None))


def _is_open(encryption: Any) -> bool:
    return str(encryption or "").strip().lower() in ("none", "open", "off", "0")


def wifi_qr(ssid: str, password: str | None, hidden: bool | None = None) -> str:
    """Return the standard Wi-Fi QR payload (``WIFI:T:WPA;S:..;P:..;;``)."""

    def esc(value: str) -> str:
        for ch in ("\\", ";", ",", ":", '"'):
            value = value.replace(ch, "\\" + ch)
        return value

    if not password:
        payload = f"WIFI:T:nopass;S:{esc(ssid)};"
    else:
        payload = f"WIFI:T:WPA;S:{esc(ssid)};P:{esc(password)};"
    if hidden:
        payload += "H:true;"
    return payload + ";"


# PBKDF2 rounds: slow enough that a copied store does not make guessing a weak
# password cheap; computed in the executor and only when name or password change.
FINGERPRINT_ROUNDS = 100_000
_STORE_VERSION = 1
_STORE_SAVE_DELAY = 10


def password_fingerprint(salt: bytes, ssid: str | None, password: str | None) -> str:
    """Salted PBKDF2 hash of name and password that detects a change."""
    raw = f"{ssid or ''}\x00{password or ''}".encode()
    return hashlib.pbkdf2_hmac("sha256", raw, salt, FINGERPRINT_ROUNDS).hex()


def _store_key(entry_id: str) -> str:
    return f"{DOMAIN}.wifi_password_changes.{entry_id}"


class WifiChangeStore:
    """Change time and salted fingerprint per sensor; never the password."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass, _STORE_VERSION, _store_key(entry_id), private=True
        )
        self._data: dict[str, Any] | None = None
        self._lock = asyncio.Lock()

    async def async_load(self) -> None:
        """Load the store once; a missing or broken one starts empty."""
        async with self._lock:
            if self._data is not None:
                return
            loaded = await self._store.async_load()
            data = loaded if isinstance(loaded, dict) else {}
            salt = data.get("salt")
            sensors = data.get("sensors")
            if not isinstance(salt, str) or len(salt) != 32:
                salt, sensors = secrets.token_hex(16), {}
            self._data = {
                "salt": salt,
                "sensors": dict(sensors) if isinstance(sensors, dict) else {},
            }

    def _loaded(self) -> dict[str, Any]:
        if self._data is None:
            raise RuntimeError("Wi-Fi change store used before async_load")
        return self._data

    @property
    def salt(self) -> bytes:
        return bytes.fromhex(self._loaded()["salt"])

    def get(self, unique_id: str) -> tuple[str | None, datetime | None]:
        """Stored fingerprint and change time of a sensor."""
        record = self._loaded()["sensors"].get(unique_id)
        if not isinstance(record, dict):
            return None, None
        return record.get("fingerprint"), dt_util.parse_datetime(str(record.get("changed_at", "")))

    def set(self, unique_id: str, fingerprint: str, changed_at: datetime) -> None:
        """Remember a sensor's fingerprint and change time."""
        self._loaded()["sensors"][unique_id] = {
            "fingerprint": fingerprint,
            "changed_at": changed_at.isoformat(),
        }
        self._store.async_delay_save(lambda: self._data or {}, _STORE_SAVE_DELAY)


async def async_remove_change_store(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the store of a config entry that is being removed."""
    await Store[dict[str, Any]](hass, _STORE_VERSION, _store_key(entry_id), private=True).async_remove()


def collect_wifi_passwords(
    router: AbstractRouter,
    status: Status,
    logger: Logger,
    default: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Read every network the router has; keep the last value when a read fails."""
    result: dict[str, dict[str, Any]] = dict(default or {})
    for net in WIFI_NETWORKS:
        if getattr(status, net.status_property, None) is None:
            result.pop(net.key, None)
            continue
        wifi = safe_call(
            lambda c=net.connection: router.get_wifi(c),
            logger,
            f"read Wi-Fi settings ({net.key})",
            level=logging.DEBUG,
        )
        if wifi is None or not getattr(wifi, "ssid", None):
            continue
        password = None if _is_open(wifi.encryption) else (wifi.psk_key or None)
        result[net.key] = {
            "ssid": wifi.ssid,
            "password": password,
            "hidden": wifi.hidden,
            "encryption": wifi.encryption,
            "enabled": wifi.enable,
        }
    return result
