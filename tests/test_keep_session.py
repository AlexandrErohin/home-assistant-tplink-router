import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import requests

from custom_components.tplink_router.const import DEFAULT_SCAN_PAUSE
from custom_components.tplink_router.coordinator import TPLinkRouterCoordinator
from custom_components.tplink_router.switch import TPLinkRouterScanEntity


class FakeHass:
    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


class FakeRouter:
    """Router that answers only while its session is alive."""

    def __init__(self):
        self.calls = []
        self.alive = False
        self.sent = []

    def authorize(self):
        self.calls.append("authorize")
        self.alive = True

    def logout(self):
        self.calls.append("logout")
        if not self.alive:
            raise ValueError("no session")
        self.alive = False

    def get_status(self):
        self.calls.append("get_status")
        if not self.alive:
            raise ValueError("login page instead of data")
        return "STATUS_OK"

    def send_sms(self, number, text):
        self.calls.append("send_sms")
        self.sent.append(text)


def _coordinator(router, **overrides):
    coord = TPLinkRouterCoordinator.__new__(TPLinkRouterCoordinator)
    coord.hass = FakeHass()
    coord.router = router
    coord.keep_session = True
    coord.retries = 3
    coord.backoff_seconds = 0
    coord.scan_pause_minutes = DEFAULT_SCAN_PAUSE
    coord.scan_stopped_at = None
    coord._lock = asyncio.Lock()
    coord._shutting_down = False
    coord._access_control_poll_count = 0
    coord.logger = logging.getLogger("test_keep_session")
    for name in (
        "status", "lte_status", "serving_cells", "vpn_server_status", "vpn_client_status", "port_status",
        "reservations", "mesh_nodes", "mesh_ap_list", "repeater_status", "led_status", "access_control",
        "blocked_devices",
    ):
        setattr(coord, name, None)
    for key, value in overrides.items():
        setattr(coord, key, value)
    return coord


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]


def _poll(coord, times=1):
    for _ in range(times):
        asyncio.run(coord._async_update_data())


def test_session_is_not_kept_by_default():
    router = FakeRouter()
    coord = _coordinator(router)
    del coord.keep_session
    _poll(coord, 2)
    assert router.calls == ["authorize", "get_status", "logout"] * 2


def test_kept_session_logs_in_once():
    router = FakeRouter()
    coord = _coordinator(router)
    _poll(coord, 3)
    assert router.calls == ["authorize", "get_status", "get_status", "get_status"]
    assert coord.status == "STATUS_OK"


def test_lost_session_is_replaced_within_the_same_poll(caplog):
    router = FakeRouter()
    coord = _coordinator(router)
    _poll(coord)
    router.alive = False
    router.calls.clear()

    _poll(coord)

    assert router.calls == ["get_status", "logout", "authorize", "get_status"]
    assert coord.status == "STATUS_OK"
    assert not _warnings(caplog)


def test_network_error_is_left_to_the_retry_loop(caplog):
    router = FakeRouter()
    coord = _coordinator(router)
    _poll(coord)
    router.calls.clear()
    read = router.get_status
    router.get_status = Mock(side_effect=[requests.exceptions.ConnectTimeout("unreachable"), "STATUS_OK"])

    _poll(coord)

    assert router.calls == ["logout", "authorize"]
    assert _warnings(caplog) == ["TPLink Router request attempt 1/3 failed: unreachable"]

    router.get_status = read
    _poll(coord)
    assert router.calls == ["logout", "authorize", "get_status"]


def test_failed_poll_does_not_keep_the_session():
    router = FakeRouter()
    coord = _coordinator(router)
    router.get_status = Mock(side_effect=ValueError("bad payload"))
    with pytest.raises(ValueError, match="bad payload"):
        _poll(coord)
    assert router.calls == ["authorize", "logout"] * 3
    assert router.alive is False


def test_action_uses_a_new_login_and_leaves_the_session_to_the_poll():
    router = FakeRouter()
    coord = _coordinator(router)
    _poll(coord)
    router.calls.clear()

    asyncio.run(coord.send_sms("1", "hi"))
    _poll(coord)

    assert router.calls == ["logout", "authorize", "send_sms", "get_status"]


def test_failed_action_is_never_repeated():
    """The router may have sent the SMS before the answer failed to parse."""
    router = FakeRouter()
    coord = _coordinator(router)
    _poll(coord)

    def send_then_fail(number, text):
        router.sent.append(text)
        raise ValueError("unreadable answer")

    router.send_sms = send_then_fail
    with pytest.raises(ValueError, match="unreadable answer"):
        asyncio.run(coord.send_sms("1", "hi"))
    assert router.sent == ["hi"]
    assert router.alive is False


def test_pausing_data_fetching_logs_out():
    """The switch exists so the user can open the web interface."""
    router = FakeRouter()
    coord = _coordinator(router)
    _poll(coord)
    router.calls.clear()
    switch = SimpleNamespace(coordinator=coord, async_write_ha_state=Mock())

    asyncio.run(TPLinkRouterScanEntity.async_turn_off(switch))
    assert router.calls == ["logout"]

    asyncio.run(coord.send_sms("1", "hi"))
    assert router.calls == ["logout", "authorize", "send_sms", "logout"]

    router.calls.clear()
    asyncio.run(TPLinkRouterScanEntity.async_turn_on(switch))
    _poll(coord, 2)
    assert router.calls == ["authorize", "get_status", "get_status"]


def test_pause_waits_for_the_poll_in_progress():
    router = FakeRouter()
    coord = _coordinator(router)

    async def pause_during_poll():
        async with coord._lock:
            release = asyncio.create_task(coord.async_release_session())
            await asyncio.sleep(0)
            coord._request(router.get_status, replay=True)
            assert router.calls == ["authorize", "get_status"]
        await release

    asyncio.run(pause_during_poll())
    assert router.calls == ["authorize", "get_status", "logout"]


def test_unload_logs_out():
    router = FakeRouter()
    coord = _coordinator(router, async_shutdown=AsyncMock())
    _poll(coord)
    asyncio.run(coord.async_stop())
    assert router.calls == ["authorize", "get_status", "logout"]


def test_unload_survives_a_failed_logout():
    router = FakeRouter()
    coord = _coordinator(router, async_shutdown=AsyncMock())
    _poll(coord)
    router.alive = False
    asyncio.run(coord.async_stop())
    assert router.calls[-1] == "logout"


def test_unload_retries_a_logout_that_failed():
    """The router was unreachable during the poll but may still hold the session."""
    router = FakeRouter()
    coord = _coordinator(router, async_shutdown=AsyncMock(), retries=1)
    _poll(coord)
    logout = router.logout
    router.logout = Mock(side_effect=requests.exceptions.ConnectTimeout("unreachable"))
    router.get_status = Mock(side_effect=requests.exceptions.ConnectTimeout("unreachable"))
    with pytest.raises(requests.exceptions.ConnectTimeout):
        _poll(coord)
    assert router.alive is True

    router.logout = logout
    router.calls.clear()
    asyncio.run(coord.async_stop())
    asyncio.run(coord.async_release_session())
    assert router.calls == ["logout"]
    assert router.alive is False


def test_new_login_replaces_a_failed_logout():
    router = FakeRouter()
    coord = _coordinator(router)
    _poll(coord)
    router.alive = False
    _poll(coord)
    assert coord._logout_pending is False


def test_action_queued_behind_unload_does_not_keep_a_session():
    router = FakeRouter()
    coord = _coordinator(router, async_shutdown=AsyncMock())
    _poll(coord)
    router.calls.clear()

    async def unload_then_action():
        async with coord._lock:
            stop = asyncio.create_task(coord.async_stop())
            await asyncio.sleep(0)
            action = asyncio.create_task(coord.send_sms("1", "hi"))
            await asyncio.sleep(0)
        await asyncio.gather(stop, action)

    asyncio.run(unload_then_action())
    assert router.calls == ["logout", "authorize", "send_sms", "logout"]
    assert router.alive is False


def test_keep_session_label_is_in_every_locale():
    locales = sorted(Path("custom_components/tplink_router/translations").glob("*.json"))
    assert locales
    for path in locales:
        data = json.loads(path.read_text(encoding="utf-8"))
        custom = data["config"]["step"]["custom"]["data"]["keep_session"]
        assert custom
        assert custom == data["options"]["step"]["init"]["data"]["keep_session"]
