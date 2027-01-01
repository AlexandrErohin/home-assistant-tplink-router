import asyncio
import json
import logging
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import requests
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from pytest_homeassistant.common import MockConfigEntry

from custom_components.tplink_router import coordinator as coordinator_module
from custom_components.tplink_router.const import DEFAULT_SCAN_PAUSE, DOMAIN
from custom_components.tplink_router.coordinator import TPLinkRouterCoordinator
from custom_components.tplink_router.switch import TPLinkRouterScanEntity


class FakeHass:
    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


TIMEOUT = requests.exceptions.ConnectTimeout("unreachable")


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


class SingleSessionRouter(FakeRouter):
    """Router that refuses a login while somebody is logged in."""

    def authorize(self):
        if self.alive:
            self.calls.append("refused")
            raise ValueError("somebody else is logged in")
        super().authorize()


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


def test_failed_logout_is_retried_before_every_login():
    """A router with one session refuses the login until the old session is gone."""
    router = SingleSessionRouter()
    coord = _coordinator(router, retries=1)
    _poll(coord)
    logout = router.logout
    router.logout = Mock(side_effect=TIMEOUT)
    with patch.object(router, "get_status", side_effect=TIMEOUT), pytest.raises(requests.exceptions.ConnectTimeout):
        _poll(coord)
    with pytest.raises(ValueError, match="somebody else is logged in"):
        _poll(coord)
    assert router.logout.call_count == 2

    router.logout = logout
    router.calls.clear()
    _poll(coord, 2)
    assert router.calls == ["logout", "authorize", "get_status", "get_status"]


def test_failed_logout_while_paused_is_retried():
    router = SingleSessionRouter()
    coord = _coordinator(router, scan_stopped_at=datetime.now())
    with patch.object(router, "logout", side_effect=TIMEOUT):
        asyncio.run(coord.send_sms("1", "hi"))
    router.calls.clear()

    asyncio.run(coord.send_sms("1", "again"))
    assert router.calls == ["logout", "authorize", "send_sms", "logout"]
    asyncio.run(coord.async_release_session())
    assert router.calls[-1] == "logout"
    assert len(router.calls) == 4


def test_failed_logout_is_not_retried_by_default():
    router = FakeRouter()
    coord = _coordinator(router, keep_session=False)
    with patch.object(router, "logout", side_effect=TIMEOUT):
        _poll(coord)
    router.calls.clear()
    _poll(coord)
    assert router.calls == ["authorize", "get_status", "logout"]


def test_cleanup_refresh_does_not_overlap_the_kept_session():
    router = SingleSessionRouter()
    coord = _coordinator(router)
    _poll(coord)
    router.calls.clear()

    with patch.object(
        coordinator_module, "capture_removal_evidence", lambda client, request: request(client, client.get_status)
    ):
        assert asyncio.run(coord._async_cleanup_refresh()) == "STATUS_OK"
    _poll(coord)
    assert router.calls == ["logout", "authorize", "get_status", "logout", "authorize", "get_status"]


def test_requests_wait_while_another_client_uses_the_router():
    router = FakeRouter()
    coord = _coordinator(router)
    _poll(coord)
    router.calls.clear()

    async def poll_during_another_login():
        async with coord.async_session_released():
            poll = asyncio.create_task(coord._async_update_data())
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert router.calls == ["logout"]
        await poll

    asyncio.run(poll_during_another_login())
    assert router.calls == ["logout", "authorize", "get_status"]


def test_another_login_does_not_hold_back_requests_by_default():
    router = FakeRouter()
    coord = _coordinator(router, keep_session=False)

    async def poll_during_another_login():
        async with coord.async_session_released():
            await coord._async_update_data()

    asyncio.run(poll_during_another_login())
    assert router.calls == ["authorize", "get_status", "logout"]


@pytest.mark.parametrize("kept", [False, True])
def test_request_cancelled_by_shutdown_does_not_leave_a_session(kept):
    router = FakeRouter()
    started, resume = threading.Event(), threading.Event()
    # Without a kept session the thread hangs in the login, otherwise in the read.
    slow_call = "get_status" if kept else "authorize"
    call = getattr(router, slow_call)

    def hang_once():
        if not started.is_set():
            started.set()
            assert resume.wait(10)
        return call()

    class ThreadedHass:
        async def async_add_executor_job(self, fn, *args):
            return await asyncio.get_running_loop().run_in_executor(None, fn, *args)

    async def scenario():
        coord = _coordinator(router, hass=ThreadedHass(), async_shutdown=AsyncMock())
        if kept:
            await coord._async_update_data()
        setattr(router, slow_call, hang_once)
        poll = asyncio.create_task(coord._async_update_data())
        await asyncio.to_thread(started.wait, 10)
        poll.cancel()
        await asyncio.gather(poll, return_exceptions=True)
        await coord.async_stop()
        resume.set()
        await asyncio.get_running_loop().shutdown_default_executor()

    asyncio.run(scenario())

    assert router.calls[-1] == "logout"
    assert router.alive is False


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


@pytest.fixture
async def loaded_entry(hass, enable_custom_integrations):
    """Entry set up in Home Assistant with a kept session, and its router."""
    router = SingleSessionRouter()
    router.host = "http://192.168.0.1"
    router.get_firmware = lambda: SimpleNamespace(model="EX530v", firmware_version="1", hardware_version="1")
    status = SimpleNamespace(lan_macaddr="00:11:22:33:44:55", devices=[])
    read = router.get_status
    router.get_status = lambda: read() and status
    entry = MockConfigEntry(domain=DOMAIN, data={
        "host": "192.168.0.1", "username": "admin", "password": "pass", "verify_ssl": False,
        "scan_interval": 30, "client_class": "FakeRouter", "keep_session": True,
    })
    entry.add_to_hass(hass)
    with patch("custom_components.tplink_router.PLATFORMS", []), patch.object(
        TPLinkRouterCoordinator, "has_client_class", return_value=True
    ), patch.object(
        TPLinkRouterCoordinator, "get_client_by_class", return_value=Mock(return_value=router)
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.data[DOMAIN][entry.entry_id].async_refresh()
        assert router.alive
        router.calls.clear()
        yield entry, router


async def test_stopping_home_assistant_logs_out(hass, loaded_entry):
    _, router = loaded_entry
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert router.calls == ["logout"]
    assert router.alive is False


@pytest.mark.parametrize("error", [None, ValueError("wrong password")])
async def test_configure_logs_in_after_the_kept_session_is_released(hass, loaded_entry, error):
    entry, router = loaded_entry

    async def detect(**kwargs):
        # EX clients log in during detection.
        router.authorize()
        router.logout()
        if error is not None:
            raise error
        return router

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    with patch.object(TPLinkRouterCoordinator, "get_client", side_effect=detect):
        result = await hass.config_entries.options.async_configure(
            flow["flow_id"], {**entry.data, "scan_interval": 60}
        )
        await hass.async_block_till_done()

    assert router.calls[:3] == ["logout", "authorize", "logout"]
    assert "refused" not in router.calls
    if error is None:
        assert result["type"] == "create_entry"
        assert entry.data["scan_interval"] == 60
    else:
        assert result["errors"] == {"base": "wrong password"}
    await hass.data[DOMAIN][entry.entry_id].async_refresh()
    assert router.alive


def test_keep_session_label_is_in_every_locale():
    locales = sorted(Path("custom_components/tplink_router/translations").glob("*.json"))
    assert locales
    for path in locales:
        data = json.loads(path.read_text(encoding="utf-8"))
        custom = data["config"]["step"]["custom"]["data"]["keep_session"]
        assert custom
        assert custom == data["options"]["step"]["init"]["data"]["keep_session"]
