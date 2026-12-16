"""Wi-Fi network password readout (opt-in).

Setup probes ``get_wifi`` once, the same way LTE status is probed. Sensors are
added and the method is polled only when it exists and that probe does not
raise. If every attempted call raises, polling stops and no sensors are added.
A single band that raises before any successful read is skipped the same way
(no sensor, no further calls). A later failure of a band that already worked
keeps the last password and is tried again.

While enabled, each network ``get_status()`` reports is read every
``WIFI_PASSWORD_POLL_EVERY`` polls: main, guest and IoT, per band. Per-band
MLO switches have no ``get_wifi`` form, so they are not separate password
sensors.

The password and QR payload sit in the live entity state (dashboards and
``state_changed`` see them). They are left out of the recorder, and the sensor
is not restored, so they are not written to ``.storage/core.restore_state`` or
backups. A private store keeps per sensor only the change time and a salted
PBKDF2 fingerprint, so a restart still shows the original time. A state trigger
still sees the sensor appear with no previous state; automations should ignore
``from_state is none``.
"""
from __future__ import annotations

import asyncio
import hashlib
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


def _fixed_channel(value: Any) -> int | None:
    """The radio channel the router reports, or None for Auto / no value.

    ``get_wifi`` returns the configured channel; with Auto selection the router
    sends ``auto`` or ``0`` and the library gives ``None`` or ``0``.
    """
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def band_channels(networks: dict[str, dict[str, Any]] | None) -> dict[str, int]:
    """Channel per band (``2G`` / ``5G`` / ``6G``) of the router's own radios.

    Guest and IoT networks share the radio of their band, and the radio
    settings belong to the main network, so only the main networks are read.
    A band whose channel is Auto or unknown is left out.
    """
    channels: dict[str, int] = {}
    for key, band in (("host_2g", "2G"), ("host_5g", "5G"), ("host_6g", "6G")):
        channel = (networks or {}).get(key, {}).get("channel")
        if isinstance(channel, int) and not isinstance(channel, bool) and channel > 0:
            channels[band] = channel
    return channels


def supports_wifi_passwords(router: AbstractRouter) -> bool:
    return callable(getattr(router, "get_wifi", None))


def _is_open(encryption: Any) -> bool:
    return str(encryption or "").strip().lower() in ("none", "open", "off", "0")


def _qr_auth(encryption: Any) -> str:
    """ZXing auth token. WPA3-only is SAE; WPA2 and mixed WPA2/WPA3 stay WPA."""
    text = str(encryption or "").strip().lower()
    if "wep" in text:
        return "WEP"
    compact = text.replace("-", "").replace("_", "").replace("/", "").replace(" ", "")
    wpa3 = "wpa3" in compact or "sae" in compact
    older = "wpa2" in compact or "psk" in compact or compact in {"wpa", "wpa1"}
    if wpa3 and not older:
        return "SAE"
    return "WPA"


def wifi_qr(
    ssid: str,
    password: str | None,
    hidden: bool | None = None,
    encryption: Any = None,
) -> str:
    """Return the standard Wi-Fi QR payload (``WIFI:T:WPA;S:..;P:..;;``)."""

    def esc(value: str) -> str:
        for ch in ("\\", ";", ",", ":", '"'):
            value = value.replace(ch, "\\" + ch)
        return value

    auth = "nopass" if not password else _qr_auth(encryption)
    payload = f"WIFI:T:{auth};S:{esc(ssid)};"
    if password:
        payload += f"P:{esc(password)};"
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
    skip: set[str] | None = None,
) -> dict[str, dict[str, Any]] | None:
    """Read networks ``get_status`` reports.

    ``None`` means stop: ``get_wifi`` is missing, or every attempted call raised
    and nothing was kept. A dict (possibly empty) means the method works.
    Keys added to *skip* raised before any successful read and are not called
    again. A later failure of a network already in *default* keeps that value.
    """
    getter = getattr(router, "get_wifi", None)
    if not callable(getter):
        return None
    result: dict[str, dict[str, Any]] = dict(default or {})
    unsupported = skip if skip is not None else set()
    for net in WIFI_NETWORKS:
        if getattr(status, net.status_property, None) is None:
            result.pop(net.key, None)
            continue
        if net.key in unsupported:
            result.pop(net.key, None)
            continue
        try:
            wifi = getter(net.connection)
        except Exception as err:
            logger.debug(
                "TP-Link router %s: get_wifi(%s) failed: %s",
                router.__class__.__name__,
                net.key,
                err,
            )
            # No previous reading: this connection does not work. Stop asking.
            if net.key not in (default or {}):
                unsupported.add(net.key)
                result.pop(net.key, None)
            continue
        if wifi is None or not getattr(wifi, "ssid", None):
            continue
        # An encrypted network that answered without a key is a failed read.
        # Overwriting the last password would look like a rotation.
        if not _is_open(wifi.encryption) and not (getattr(wifi, "psk_key", None) or None):
            continue
        password = None if _is_open(wifi.encryption) else wifi.psk_key
        result[net.key] = {
            "ssid": wifi.ssid,
            "password": password,
            "hidden": wifi.hidden,
            "encryption": wifi.encryption,
            "enabled": wifi.enable,
            "channel": _fixed_channel(getattr(wifi, "channel", None)),
        }
    # Every network this status reports is unreadable and nothing was kept.
    reported = [
        net for net in WIFI_NETWORKS
        if getattr(status, net.status_property, None) is not None
    ]
    if reported and not result and all(net.key in unsupported for net in reported):
        return None
    return result
