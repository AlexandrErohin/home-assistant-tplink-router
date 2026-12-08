"""Wi-Fi network password readout (opt-in).

The router is asked for each network's settings (``get_wifi``) every
``WIFI_PASSWORD_POLL_EVERY`` polls. Only networks the router reports in
``get_status()`` (the same ones that get an on/off switch) are asked for.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from logging import Logger
from typing import Any

from tplinkrouterc6u import AbstractRouter, Connection, Status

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


def password_fingerprint(ssid: str | None, password: str | None) -> str:
    """Short hash kept in restored state to detect a change across restarts."""
    raw = f"{ssid or ''}\x00{password or ''}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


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
