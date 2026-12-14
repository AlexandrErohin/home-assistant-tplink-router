# tests/test_utils.py
from unittest.mock import Mock

import pytest
import requests

from tplinkrouterc6u import AuthorizeError

from custom_components.tplink_router.const import CONF_TRACKER_ALLOWLIST
from custom_components.tplink_router.utils import (
    allowlist_macs,
    blocked_switch_allowed,
    is_retryable_error,
    mac_allowed,
    parse_tracker_allowlist,
    prefer,
    run_with_retry,
    safe_call,
    validate_ipv4_address,
    validate_mac_address,
)


def test_run_with_retry_with_zero_retries_still_runs_once():
    calls = []

    def cb():
        calls.append(1)
        return "ok"

    assert run_with_retry(cb, retries=0, backoff_seconds=0) == "ok"
    assert calls == [1]


def test_run_with_retry_succeeds_immediately():
    calls = []

    def cb():
        calls.append(1)
        return "ok"

    assert run_with_retry(cb, retries=3, backoff_seconds=0) == "ok"
    assert calls == [1]


def test_run_with_retry_retries_then_succeeds():
    calls = []

    def cb():
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError("boom")
        return "ok"

    assert run_with_retry(cb, retries=5, backoff_seconds=0) == "ok"
    assert len(calls) == 3


def test_run_with_retry_gives_up_and_raises_last_error():
    def cb():
        raise TimeoutError("boom")

    with pytest.raises(TimeoutError):
        run_with_retry(cb, retries=2, backoff_seconds=0)


def test_run_with_retry_logs_warning():
    logger = Mock()
    calls = []

    def cb():
        calls.append(1)
        raise ValueError("nope")

    with pytest.raises(ValueError):
        run_with_retry(cb, retries=2, backoff_seconds=0, logger=logger)
    assert logger.warning.call_count == 2


def test_run_with_retry_does_not_retry_non_retryable_error():
    calls = []

    def cb():
        calls.append(1)
        raise AuthorizeError("Login failed")

    with pytest.raises(AuthorizeError):
        run_with_retry(cb, retries=5, backoff_seconds=0, is_retryable=is_retryable_error)
    assert calls == [1]


def test_is_retryable_error_rejects_authorize_error():
    assert not is_retryable_error(AuthorizeError("Login failed"))


def test_is_retryable_error_retries_session_timeout_authorize_error():
    assert is_retryable_error(AuthorizeError("Session timed out"))


def test_is_retryable_error_rejects_cannot_authorize_message():
    assert not is_retryable_error(ValueError("TplinkRouter - Cannot authorize! Error - 'data'"))


def test_is_retryable_error_rejects_401():
    assert not is_retryable_error(RuntimeError("Network error: 401 Client Error: OK"))


def test_is_retryable_error_does_not_treat_port_401_as_auth_failure():
    assert is_retryable_error(RuntimeError("Failed to connect to host:4010"))


def test_is_retryable_error_retries_wrapped_unreachable_host():
    try:
        try:
            raise requests.exceptions.ConnectionError(OSError(113, "Host is unreachable"))
        except Exception as error:
            raise ValueError(f"TplinkRouter - Cannot authorize! Error - {error}")
    except ValueError as wrapped:
        assert is_retryable_error(wrapped)


def test_is_retryable_error_rejects_wrapped_401():
    try:
        try:
            raise requests.exceptions.HTTPError("401 Client Error: Unauthorized")
        except Exception as error:
            raise ValueError(f"TplinkRouter - Cannot authorize! Error - {error}")
    except ValueError as wrapped:
        assert not is_retryable_error(wrapped)


def test_is_retryable_error_accepts_transient_errors():
    assert is_retryable_error(TimeoutError("Read timed out"))


def test_safe_call_returns_value():
    assert safe_call(lambda: 42, None, "fetch") == 42


def test_safe_call_returns_default_on_error():
    def cb():
        raise RuntimeError("inbox too big")

    assert safe_call(cb, Mock(), "fetch SMS") is None


def test_safe_call_respects_log_level():
    import logging

    logger = Mock()

    def cb():
        raise RuntimeError("led page down")

    assert safe_call(cb, logger, "fetch LED status", level=logging.DEBUG) is None
    logger.log.assert_called_once()
    assert logger.log.call_args.args[0] == logging.DEBUG
    assert logger.log.call_args.args[2] == "fetch LED status"


def test_prefer_current_when_meaningful():
    assert prefer("10.0.0.5", "192.168.1.1") == "10.0.0.5"


def test_prefer_falls_back_to_last_known_for_zero_ip():
    assert prefer("0.0.0.0", "192.168.1.1") == "192.168.1.1"


def test_prefer_falls_back_to_last_known_for_none():
    assert prefer(None, "192.168.1.1") == "192.168.1.1"


def test_prefer_uses_fallback_when_nothing_known():
    assert prefer(None, "") == ""


@pytest.mark.parametrize(
    "mac",
    [
        "AA:BB:CC:DD:EE:FF",
        "aa-bb-cc-dd-ee-ff",
        "AABBCCDDEEFF",
    ],
)
def test_validate_mac_address_accepts_common_formats(mac):
    assert validate_mac_address(mac) == mac.strip()


@pytest.mark.parametrize("mac", ["", "GG:HH:II:JJ:KK:LL", "aa:bb:cc", "not-a-mac"])
def test_validate_mac_address_rejects_invalid(mac):
    with pytest.raises(ValueError):
        validate_mac_address(mac)


def test_validate_ipv4_address_accepts_valid():
    assert validate_ipv4_address("192.168.1.10") == "192.168.1.10"


@pytest.mark.parametrize("ip", ["", "999.1.1.1", "192.168.1", "not-an-ip"])
def test_validate_ipv4_address_rejects_invalid(ip):
    with pytest.raises(ValueError):
        validate_ipv4_address(ip)


def test_parse_tracker_allowlist_normalizes_and_dedupes():
    assert parse_tracker_allowlist(
        "AA-BB-CC-DD-EE-FF, aa:bb:cc:dd:ee:ff; 11.22.33.44.55.66\nAABBCCDDEE00"
    ) == [
        "aa:bb:cc:dd:ee:ff",
        "11:22:33:44:55:66",
        "aa:bb:cc:dd:ee:00",
    ]
    assert parse_tracker_allowlist("  ") == []
    assert parse_tracker_allowlist(None) == []
    assert parse_tracker_allowlist(["AA:BB:CC:DD:EE:FF"]) == ["aa:bb:cc:dd:ee:ff"]
    with pytest.raises(ValueError):
        parse_tracker_allowlist("aa:bb:cc:dd:ee:ff, not-a-mac")


def test_allowlist_macs_missing_or_empty_means_every_client():
    assert allowlist_macs({}) is None
    assert allowlist_macs(None) is None
    assert allowlist_macs({CONF_TRACKER_ALLOWLIST: []}) is None
    assert allowlist_macs({CONF_TRACKER_ALLOWLIST: ""}) is None
    assert allowlist_macs({CONF_TRACKER_ALLOWLIST: ["AA-BB-CC-DD-EE-FF"]}) == {
        "aa:bb:cc:dd:ee:ff"
    }


def test_mac_allowed_and_blocked_switch():
    allow = {"aa:bb:cc:dd:ee:ff"}
    assert mac_allowed(None, "11-22-33-44-55-66")
    assert mac_allowed(allow, "AA:BB:CC:DD:EE:FF")
    assert not mac_allowed(allow, "11:22:33:44:55:66")
    assert not mac_allowed(allow, "")
    assert blocked_switch_allowed(allow, "11:22:33:44:55:66", {"11:22:33:44:55:66"})
    assert not blocked_switch_allowed(allow, "11:22:33:44:55:67", {"11:22:33:44:55:66"})
    assert blocked_switch_allowed(None, "11:22:33:44:55:67", set())
