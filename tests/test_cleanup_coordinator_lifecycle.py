import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.tplink_router import coordinator as module
from custom_components.tplink_router.cleanup_poll import CleanupPollState


ROUTER = "00:00:5e:00:53:01"
MAC = "02:11:22:33:44:55"


class FakeHass:
    async def async_add_executor_job(self, callback, *args):
        result = callback(*args)
        if self.after is not None:
            await self.after()
        return result

    after = None
    is_stopping = False


@pytest.fixture
def coordinator(monkeypatch):
    coord = module.TPLinkRouterCoordinator.__new__(module.TPLinkRouterCoordinator)
    coord.hass = FakeHass()
    coord.router = Mock()
    coord._lock = asyncio.Lock()
    coord._shutting_down = False
    coord.cleanup_poll = CleanupPollState()
    coord.scan_stopped_at = None
    coord.scan_pause_minutes = 0
    coord.retries = 2
    coord.backoff_seconds = 0
    coord._access_control_poll_count = 0
    coord.logger = logging.getLogger(__name__)
    coord.async_shutdown = AsyncMock()
    for key in (
        "status", "lte_status", "serving_cells", "vpn_server_status", "vpn_client_status",
        "port_status", "reservations", "mesh_nodes", "mesh_ap_list", "led_status",
        "access_control", "blocked_devices", "repeater_status", "wifi_passwords",
    ):
        setattr(coord, key, None)
    status = SimpleNamespace(lan_macaddr=ROUTER, devices=[SimpleNamespace(macaddr=MAC, active=False)])

    def collect(*args, cleanup_capture=None, **kwargs):
        if cleanup_capture is not None:
            cleanup_capture.complete(status)
        return (status,) + (None,) * 13

    collector = Mock(side_effect=collect)
    monkeypatch.setattr(module, "collect_status", collector)
    return coord, collector


def evidence(coord):
    return coord.cleanup_poll.evidence(qualified=True)


def test_successful_poll_publishes_capture_without_extra_request(coordinator):
    coord, collector = coordinator
    asyncio.run(coord._async_update_data())
    assert evidence(coord).offline == (MAC,)
    assert not coord.cleanup_poll.evidence().status_reliable
    assert collector.call_count == coord.router.authorize.call_count == coord.router.logout.call_count == 1


def test_failed_logout_keeps_normal_status_but_discards_cleanup(coordinator):
    coord, _ = coordinator
    coord.router.logout.side_effect = OSError("logout failed")
    asyncio.run(coord._async_update_data())
    assert coord.status.lan_macaddr == ROUTER
    assert not evidence(coord).status_reliable
    assert coord.cleanup_poll.continuity == 1


def test_retry_breaks_continuity_then_publishes_only_new_capture(coordinator):
    coord, collector = coordinator
    successful = collector.side_effect

    def retry(*args, **kwargs):
        if collector.call_count == 1:
            raise OSError("poll failed")
        return successful(*args, **kwargs)

    collector.side_effect = retry
    asyncio.run(coord._async_update_data())
    assert collector.call_count == 2
    assert coord.cleanup_poll.continuity == 1
    assert evidence(coord).offline == (MAC,)


def test_failed_poll_cannot_reuse_previous_capture(coordinator):
    coord, collector = coordinator
    asyncio.run(coord._async_update_data())
    collector.side_effect = OSError("poll failed")
    with pytest.raises(OSError):
        asyncio.run(coord._async_update_data())
    assert not evidence(coord).status_reliable


def test_pause_invalidates_immediately_and_blocks_late_poll(coordinator):
    coord, _ = coordinator
    asyncio.run(coord._async_update_data())
    coord.scan_stopped_at = datetime.now()
    assert not evidence(coord).status_reliable
    coord.scan_stopped_at = None

    async def pause():
        coord.scan_stopped_at = datetime.now()

    coord.hass.after = pause
    asyncio.run(coord._async_update_data())
    assert not evidence(coord).status_reliable
    assert coord.scan_stopped_at is not None


def test_unload_during_poll_rejects_late_evidence(coordinator):
    coord, _ = coordinator
    coord.hass.after = coord.async_stop
    asyncio.run(coord._async_update_data())
    assert not evidence(coord).status_reliable
    assert coord._shutting_down
    coord.async_shutdown.assert_awaited_once()


def test_cancelled_poll_invalidates(coordinator):
    coord, _ = coordinator
    asyncio.run(coord._async_update_data())

    async def cancel():
        raise asyncio.CancelledError

    coord.hass.after = cancel
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(coord._async_update_data())
    assert not evidence(coord).status_reliable


def test_router_control_request_invalidates_capture(coordinator):
    coord, _ = coordinator
    asyncio.run(coord._async_update_data())
    assert evidence(coord).status_reliable
    assert asyncio.run(coord._run_router_request(lambda: "ok")) == "ok"
    assert not evidence(coord).status_reliable
