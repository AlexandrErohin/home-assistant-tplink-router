from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from logging import Logger
from typing import Any, TypeVar

from homeassistant.helpers.device_registry import format_mac
from requests import exceptions as requests_exceptions
from tplinkrouterc6u import AuthorizeError

from .const import CONF_TRACKER_ALLOWLIST

T = TypeVar("T")


_AUTH_FAILURE_RE = re.compile(
    r"(?i)(?:cannot\s+authorize|\b401\b(?:\s+client\s+error)?|unauthorized|login\s+failed)"
)
_TRANSIENT_RE = re.compile(
    r"(?i)(?:session\s+timed?\s*out|timed?\s*out|timeout|temporarily|connection\s+reset|"
    r"connection\s+aborted|remote\s+end\s+closed)"
)


def run_with_retry(
        callback: Callable[[], T],
        retries: int = 3,
        backoff_seconds: float = 1.0,
        logger: Logger | None = None,
        is_retryable: Callable[[Exception], bool] | None = None,
) -> T:
    """Run a blocking callback, retrying transient errors with a growing backoff.

    Used by unit tests and any sync callers. Live coordinator polling does not
    use this helper: ``TPLinkRouterCoordinator._async_update_data`` retries with
    ``asyncio.sleep`` between attempts so the router lock is not held during backoff.
    """
    retries = max(1, retries)
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            return callback()
        except Exception as error:
            if is_retryable is not None and not is_retryable(error):
                raise
            last_error = error
            if logger is not None:
                logger.warning(
                    "TPLink Router request attempt %s/%s failed: %s",
                    attempt + 1,
                    retries,
                    error,
                )
            if attempt < retries - 1:
                time.sleep(backoff_seconds * (attempt + 1))
    if last_error is not None:
        raise last_error
    raise RuntimeError("unreachable")


def is_retryable_error(error: Exception) -> bool:
    """Return whether a polling error should be retried.

    Transient failures (timeouts, dropped connections, session expiry) are
    retried because each attempt re-authorizes. Permanent auth failures
    (bad credentials / HTTP 401) are not retried — that only delays failure
    and may trigger the router's login attempt limit.
    """
    if _is_network_error(error):
        return True
    message = str(error)
    if _TRANSIENT_RE.search(message):
        return True
    if isinstance(error, AuthorizeError):
        return False
    if _AUTH_FAILURE_RE.search(message):
        return False
    return True


def _is_network_error(error: BaseException | None) -> bool:
    """Return whether the router could not be reached, even when a client wrapped the error."""
    while error is not None:
        if isinstance(error, OSError) and not isinstance(error, requests_exceptions.RequestException):
            return True
        if isinstance(error, (requests_exceptions.ConnectionError, requests_exceptions.Timeout)):
            return True
        error = error.__cause__ or error.__context__
    return False


def safe_call(
        callback: Callable[[], T],
        logger: Logger | None,
        label: str,
        default: Any = None,
        level: int = logging.WARNING,
) -> Any:
    """Run a blocking callback, returning default instead of raising on failure."""
    try:
        return callback()
    except Exception:
        if logger is not None:
            logger.log(level, "TPLink Router failed to %s", label, exc_info=True)
        return default


def prefer(current: Any, last_known: Any, fallback: Any = "") -> Any:
    """Return current when meaningful, else last known, else fallback."""
    if current is not None and current != "" and str(current) != "0.0.0.0":
        return current
    if last_known:
        return last_known
    return fallback


_MAC_HEX_RE = re.compile(r"^[0-9A-Fa-f]{12}$")


def validate_mac_address(value: str) -> str:
    """Validate a MAC address in common colon/dash/plain formats."""
    cleaned = value.strip().replace("-", "").replace(":", "").replace(".", "")
    if not _MAC_HEX_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid MAC address: {value}")
    return value.strip()


def normalize_mac(value: str) -> str:
    """Return a MAC as lowercase colon-separated form, or raise ValueError."""
    cleaned = value.strip().replace("-", "").replace(":", "").replace(".", "")
    if not _MAC_HEX_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid MAC address: {value}")
    return format_mac(cleaned)


_ALLOWLIST_SPLIT_RE = re.compile(r"[\s,;]+")


def parse_tracker_allowlist(value: Any) -> list[str]:
    """Parse a MAC allowlist into unique normalized addresses.

    Empty input is an empty list, which means every client is tracked.
    An invalid address raises ValueError.
    """
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        parts = [part for part in _ALLOWLIST_SPLIT_RE.split(text) if part]
    elif isinstance(value, (list, tuple, set)):
        parts = []
        for item in value:
            if item is None:
                continue
            text = str(item).strip()
            if text:
                parts.append(text)
    else:
        raise ValueError(f"Invalid MAC allowlist: {value}")

    seen: set[str] = set()
    parsed: list[str] = []
    for part in parts:
        mac = normalize_mac(part)
        if mac not in seen:
            seen.add(mac)
            parsed.append(mac)
    return parsed


def allowlist_macs(data: dict | None) -> set[str] | None:
    """Return configured client MACs, or None when every client is tracked."""
    if not data:
        return None
    raw = data.get(CONF_TRACKER_ALLOWLIST)
    if not raw:
        return None
    macs = parse_tracker_allowlist(raw)
    if not macs:
        return None
    return set(macs)


def mac_allowed(allowlist: set[str] | None, mac: str | None) -> bool:
    """True when this MAC may get a client device. None allows every MAC."""
    if allowlist is None:
        return True
    if not mac:
        return False
    try:
        return normalize_mac(mac) in allowlist
    except ValueError:
        return False


def blocked_switch_allowed(
        allowlist: set[str] | None,
        mac: str | None,
        blocked_macs: set[str],
) -> bool:
    """Keep a Blocked switch for an allowed client or one currently on the blacklist."""
    if mac_allowed(allowlist, mac):
        return True
    if not mac:
        return False
    try:
        return normalize_mac(mac) in blocked_macs
    except ValueError:
        return False


def normalized_macs(devices: Any) -> set[str]:
    """Normalized MACs from device objects. Invalid addresses are skipped."""
    found: set[str] = set()
    for device in devices or []:
        mac = device if isinstance(device, str) else getattr(device, "macaddr", None)
        if not mac:
            continue
        try:
            found.add(normalize_mac(str(mac)))
        except ValueError:
            continue
    return found


def validate_ipv4_address(value: str) -> str:
    """Validate an IPv4 address string."""
    import ipaddress

    try:
        return str(ipaddress.IPv4Address(value.strip()))
    except ipaddress.AddressValueError as err:
        raise ValueError(f"Invalid IPv4 address: {value}") from err
