import asyncio
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from tplinkrouterc6u import TPLinkSG108EClient

from custom_components.tplink_router.const import DEFAULT_SCAN_PAUSE
from custom_components.tplink_router.coordinator import (
    TPLinkRouterCoordinator,
    collect_mesh_clients,
    collect_mesh_nodes,
    collect_status,
    enrich_status_with_mesh_clients,
)


class FakeHass:
    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


class FakeRouter:
    def __init__(self):
        self.status = "STATUS_OK"
        self.lte = "LTE_OK"
        self.ports = ["PORT_OK"]
        self.port_calls = 0

    def get_status(self):
        return self.status

    def get_lte_status(self):
        return self.lte

    def get_port_status(self):
        self.port_calls += 1
        return self.ports

    def get_sms(self):
        raise RuntimeError("inbox too big")


class FakeSG108ERouter(TPLinkSG108EClient):
    """Minimal SG108E stand-in that skips real client construction."""

    def __init__(self):
        self.status = "STATUS_OK"
        self.ports = ["PORT_OK"]
        self.port_calls = 0
        self.led = True
        self.led_calls = 0
        self.set_led_calls = []

    def get_status(self):
        return self.status

    def get_port_status(self):
        self.port_calls += 1
        return self.ports

    def led_status(self):
        self.led_calls += 1
        if isinstance(self.led, Exception):
            raise self.led
        return self.led

    def set_led(self, enable: bool):
        self.set_led_calls.append(enable)
        if isinstance(self.led, Exception):
            raise self.led
        self.led = enable
        return enable


def _bare_coordinator(**overrides):
    router = Mock()
    router.authorize.side_effect = Exception(
        "TplinkRouter - Cannot authorize! Error - 'data'"
    )
    router.logout.side_effect = None

    coord = TPLinkRouterCoordinator.__new__(TPLinkRouterCoordinator)
    coord.hass = FakeHass()
    coord.router = router
    coord.retries = 3
    coord.backoff_seconds = 0
    coord.scan_pause_minutes = DEFAULT_SCAN_PAUSE
    coord._lock = asyncio.Lock()
    coord.scan_stopped_at = None
    coord._shutting_down = False
    coord.status = Mock()
    coord.lte_status = None
    coord.serving_cells = None
    coord.vpn_server_status = None
    coord.vpn_client_status = None
    coord.port_status = None
    coord.reservations = None
    coord.mesh_nodes = None
    coord.mesh_ap_list = None
    coord.repeater_status = None
    coord.led_status = None
    coord.access_control = None
    coord.blocked_devices = None
    coord._access_control_poll_count = 0
    coord.support_dhcp_reservations = True
    coord.logger = logging.getLogger("test")
    coord.async_update_listeners = Mock()
    for key, value in overrides.items():
        setattr(coord, key, value)
    return coord, router


def test_collect_status_ignores_sms_failure():
    router = FakeRouter()
    result = collect_status(
        router, object(), None, None, None, None, None, logging.getLogger("test")
    )
    assert result[0] == "STATUS_OK"
    assert result[5] is None
    assert result[6] is None
    assert result[9] is None  # mesh_ap_list
    assert result[10] is None  # led_status


def test_collect_status_does_not_call_get_sms_without_lte():
    router = FakeRouter()
    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test")
    )
    assert result[0] == "STATUS_OK"
    assert result[1] is None
    assert result[6] is None


def test_collect_status_refreshes_port_status_when_enabled():
    router = FakeRouter()
    result = collect_status(
        router, None, None, None, None, [], None, logging.getLogger("test")
    )
    assert result[5] == ["PORT_OK"]
    assert router.port_calls == 1


def test_collect_status_skips_port_status_when_disabled():
    router = FakeRouter()
    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test")
    )
    assert result[5] is None
    assert router.port_calls == 0


def test_scan_pause_default_is_twenty_minutes():
    assert DEFAULT_SCAN_PAUSE == 20


def test_coordinator_retries_but_does_not_retry_auth_errors():
    """The retry loop must not retry permanent auth failures."""
    coord, router = _bare_coordinator()
    with pytest.raises(Exception, match="Cannot authorize"):
        asyncio.run(coord._async_update_data())
    assert router.authorize.call_count == 1


def test_scan_pause_zero_keeps_fetching_disabled():
    """scan_pause=0 must not auto-clear scan_stopped_at."""
    coord, router = _bare_coordinator(
        scan_pause_minutes=0,
        scan_stopped_at=datetime.now() - timedelta(days=1),
    )
    assert asyncio.run(coord._async_update_data()) is None
    assert router.authorize.call_count == 0
    assert coord.scan_stopped_at is not None


def test_scan_pause_expires_and_resumes_fetching():
    coord, router = _bare_coordinator(
        scan_pause_minutes=20,
        scan_stopped_at=datetime.now() - timedelta(minutes=21),
    )
    with pytest.raises(Exception, match="Cannot authorize"):
        asyncio.run(coord._async_update_data())
    assert router.authorize.call_count == 1
    assert coord.scan_stopped_at is None


def test_async_stop_skips_further_polls():
    coord, router = _bare_coordinator()
    coord.async_shutdown = AsyncMock()
    asyncio.run(coord.async_stop())
    assert coord._shutting_down is True
    coord.async_shutdown.assert_awaited_once()
    assert asyncio.run(coord._async_update_data()) is None
    assert router.authorize.call_count == 0


def test_async_update_skips_when_hass_is_stopping():
    coord, router = _bare_coordinator()
    coord.hass.is_stopping = True
    assert asyncio.run(coord._async_update_data()) is None
    assert router.authorize.call_count == 0


def test_collect_status_reads_reservations():
    router = FakeRouter()
    router.get_ipv4_reservations = Mock(return_value=["RESV"])
    result = collect_status(
        router, None, None, None, None, None, [], logging.getLogger("test")
    )
    assert result[7] == ["RESV"]


def test_collect_status_skips_reservations_when_disabled():
    router = FakeRouter()
    router.get_ipv4_reservations = Mock(return_value=["RESV"])
    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test")
    )
    assert result[7] is None
    router.get_ipv4_reservations.assert_not_called()


def test_coordinator_add_and_delete_reservation():
    coord, router = _bare_coordinator()
    router.add_ipv4_reservation = Mock()
    router.delete_ipv4_reservation = Mock()

    async def fake_run(cb):
        cb()

    coord._run_router_request = fake_run

    async def fake_refresh():
        pass

    coord.async_request_refresh = fake_refresh

    async def run():
        await coord.add_ipv4_reservation("02:00:00:00:00:16", "192.168.1.100", "test", True)
        await coord.delete_ipv4_reservation("02:00:00:00:00:16")

    asyncio.run(run())
    router.add_ipv4_reservation.assert_called_once_with(
        "02:00:00:00:00:16", "192.168.1.100", "test", True
    )
    router.delete_ipv4_reservation.assert_called_once_with("02:00:00:00:00:16")


def test_coordinator_init_stores_reservations():
    hass = FakeHass()
    router = Mock()
    router.host = "http://192.168.1.1"
    firmware = Mock()
    firmware.model = "AXE95"
    firmware.firmware_version = "1.0.0"
    firmware.hardware_version = "1.0"
    status = Mock()
    status.lan_macaddr = "00:11:22:33:44:55"
    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", return_value=None):
        coord = TPLinkRouterCoordinator(
            hass=hass,
            router=router,
            update_interval=300,
            firmware=firmware,
            status=status,
            lte_status=None,
            logger=logging.getLogger("test"),
            unique_id="test_id",
            reservations=["RESV_1"],
            mesh_nodes=["NODE_1"],
            led_status=True,
        )
    assert coord.reservations == ["RESV_1"]
    assert coord.mesh_nodes == ["NODE_1"]
    assert coord.led_status is True


def test_coordinator_init_defaults_mesh_nodes_to_none():
    """Without a setup probe, mesh polling stays off until mesh_nodes is a list."""
    hass = FakeHass()
    router = Mock()
    router.host = "http://192.168.1.1"
    firmware = Mock()
    firmware.model = "AXE95"
    firmware.firmware_version = "1.0.0"
    firmware.hardware_version = "1.0"
    status = Mock()
    status.lan_macaddr = "00:11:22:33:44:55"
    with patch("homeassistant.helpers.update_coordinator.DataUpdateCoordinator.__init__", return_value=None):
        coord = TPLinkRouterCoordinator(
            hass=hass,
            router=router,
            update_interval=300,
            firmware=firmware,
            status=status,
            lte_status=None,
            logger=logging.getLogger("test"),
            unique_id="test_id",
        )
    assert coord.mesh_nodes is None
    assert coord.led_status is None


def test_collect_mesh_nodes_returns_none_when_the_client_lacks_the_method():
    """An older tplinkrouterc6u has no get_mesh_nodes; asking again is pointless."""
    class OldRouter:
        pass

    assert collect_mesh_nodes(OldRouter(), logging.getLogger("test")) is None


def test_collect_mesh_nodes_returns_none_on_not_implemented():
    """Clients using the AbstractRouter default must not be polled every cycle."""
    class Unsupported:
        def get_mesh_nodes(self):
            raise NotImplementedError("nope")

    assert collect_mesh_nodes(Unsupported(), logging.getLogger("test")) is None


def test_collect_mesh_nodes_returns_empty_list_on_transient_failure():
    """A transient error must not permanently disable the node list."""
    class Flaky:
        def get_mesh_nodes(self):
            raise TimeoutError("boom")

    assert collect_mesh_nodes(Flaky(), logging.getLogger("test")) == []


def test_collect_mesh_nodes_passes_the_node_list_through():
    class MeshRouter:
        def get_mesh_nodes(self):
            return ["NODE"]

    assert collect_mesh_nodes(MeshRouter(), logging.getLogger("test")) == ["NODE"]


def test_collect_status_skips_mesh_when_disabled():
    router = FakeRouter()
    router.get_mesh_nodes = lambda: ["NODE"]

    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test")
    )

    assert result[8] is None


def test_collect_status_fetches_mesh_when_enabled():
    router = FakeRouter()
    router.get_mesh_nodes = lambda: ["NODE"]

    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test"),
        mesh_nodes=[],
    )

    assert result[8] == ["NODE"]


def test_collect_mesh_clients_returns_none_when_the_client_lacks_the_method():
    class OldRouter:
        pass

    assert collect_mesh_clients(OldRouter(), logging.getLogger("test")) is None


def test_collect_mesh_clients_returns_none_on_not_implemented():
    class Unsupported:
        def get_mesh_clients(self):
            raise NotImplementedError("nope")

    assert collect_mesh_clients(Unsupported(), logging.getLogger("test")) is None


def test_collect_mesh_clients_returns_empty_list_on_transient_failure():
    class Flaky:
        def get_mesh_clients(self):
            raise TimeoutError("boom")

    assert collect_mesh_clients(Flaky(), logging.getLogger("test")) == []


def test_enrich_status_with_mesh_clients_sets_ap_name_and_signal():
    device = SimpleNamespace(macaddr="AA-BB-CC-DD-EE-FF", ap_name=None, signal=None)
    other = SimpleNamespace(macaddr="11-22-33-44-55-66", ap_name=None, signal=None)
    status = SimpleNamespace(devices=[device, other])
    client = SimpleNamespace(macaddr="AA-BB-CC-DD-EE-FF", signal=-42)
    ap = SimpleNamespace(name="Living Room", clients=[client])

    enrich_status_with_mesh_clients(status, [ap])

    assert device.ap_name == "Living Room"
    assert device.signal == -42
    assert other.ap_name is None
    assert other.signal is None


def test_collect_status_skips_mesh_clients_when_disabled():
    router = FakeRouter()
    router.get_mesh_clients = Mock(return_value=["AP"])
    router.get_status = Mock(return_value=SimpleNamespace(devices=[]))

    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test")
    )

    assert result[9] is None
    router.get_mesh_clients.assert_not_called()


def test_collect_status_fetches_mesh_clients_without_mesh_nodes():
    """Mesh client enrichment must not depend on mesh_nodes being enabled."""
    device = SimpleNamespace(macaddr="AA-BB-CC-DD-EE-FF", ap_name=None, signal=None)
    status = SimpleNamespace(devices=[device])
    client = SimpleNamespace(macaddr="AA-BB-CC-DD-EE-FF", signal=-50)
    ap = SimpleNamespace(name="Kitchen", clients=[client])

    router = FakeRouter()
    router.get_status = Mock(return_value=status)
    router.get_mesh_clients = Mock(return_value=[ap])
    router.get_mesh_nodes = Mock(return_value=["NODE"])

    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test"),
        mesh_ap_list=[],
    )

    assert result[8] is None
    assert result[9] == [ap]
    assert device.ap_name == "Kitchen"
    assert device.signal == -50
    router.get_mesh_nodes.assert_not_called()
    router.get_mesh_clients.assert_called_once()


def test_collect_status_mesh_clients_failure_does_not_fail_status():
    router = FakeRouter()
    router.get_status = Mock(return_value=SimpleNamespace(devices=[]))
    router.get_mesh_clients = Mock(side_effect=TimeoutError("mesh down"))

    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test"),
        mesh_ap_list=[],
    )

    assert result[0].devices == []
    assert result[9] == []


def test_collect_status_reads_sg108e_led_true_and_false():
    router = FakeSG108ERouter()
    router.led = True
    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test"),
        led_status=False,
    )
    assert result[10] is True
    assert router.led_calls == 1

    router.led = False
    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test"),
        led_status=True,
    )
    assert result[10] is False
    assert router.led_calls == 2


def test_collect_status_skips_led_when_disabled():
    """None led_status means unsupported — do not call the router LED API."""
    router = FakeRouter()
    router.led_status = Mock(return_value=True)
    router.set_led = Mock()
    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test")
    )
    assert result[10] is None
    router.led_status.assert_not_called()


def test_collect_status_reads_led_when_enabled():
    router = FakeRouter()
    router.led_status = Mock(return_value=False)
    router.set_led = Mock()
    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test"),
        led_status=True,
    )
    assert result[10] is False
    router.led_status.assert_called_once()


def test_collect_status_led_failure_logs_at_debug(caplog):
    router = FakeSG108ERouter()
    router.led = RuntimeError("led page down")
    with caplog.at_level(logging.DEBUG):
        result = collect_status(
            router, None, None, None, None, None, None, logging.getLogger("test"),
            led_status=True,
        )
    assert result[0] == "STATUS_OK"
    assert result[10] is None
    assert "fetch LED status" in caplog.text
    assert not any(r.levelno >= logging.WARNING for r in caplog.records)


def test_collect_status_led_failure_does_not_fail_status():
    router = FakeSG108ERouter()
    router.led = RuntimeError("led page down")
    result = collect_status(
        router, None, None, None, None, None, None, logging.getLogger("test"),
        led_status=True,
    )
    assert result[0] == "STATUS_OK"
    assert result[10] is None


def test_coordinator_poll_led_failure_stops_further_led_polls():
    """Like reservations: safe_call None disables the optional payload."""
    router = FakeSG108ERouter()
    router.authorize = Mock()
    router.logout = Mock()
    router.led = RuntimeError("temporary")
    coord, _ = _bare_coordinator(router=router, led_status=True, port_status=None)

    asyncio.run(coord._async_update_data())
    assert coord.status == "STATUS_OK"
    assert coord.led_status is None

    router.led = False
    asyncio.run(coord._async_update_data())
    assert coord.led_status is None
    assert router.led_calls == 1


def test_coordinator_set_led_calls_api_without_updating_local_state():
    """Like set_vpn_client: write API only; led_status changes on the next poll."""
    router = FakeSG108ERouter()
    router.led = False
    coord, _ = _bare_coordinator(router=router, led_status=False)

    async def fake_run(cb):
        return cb()

    coord._run_router_request = fake_run
    asyncio.run(coord.set_led(True))
    assert router.set_led_calls == [True]
    assert router.led_calls == 0
    assert coord.led_status is False

    asyncio.run(coord.set_led(False))
    assert router.set_led_calls == [True, False]
    assert coord.led_status is False


def test_collect_status_reads_repeater_backhaul_in_existing_session():
    router = FakeRouter()
    calls = Mock()
    router.authorize = calls.authorize
    router.get_repeater_status = calls.get_repeater_status
    router.logout = calls.logout
    logger = logging.getLogger("test")

    def update(repeater_status=None):
        return collect_status(
            router, None, None, None, None, None, None, logger, repeater_status=repeater_status
        )

    last = TPLinkRouterCoordinator.request(router, update)[-1]
    assert last is calls.get_repeater_status.return_value
    assert [call[0] for call in calls.mock_calls] == ["authorize", "get_repeater_status", "logout"]

    router.get_repeater_status.side_effect = OSError("transient connection failure")
    status = TPLinkRouterCoordinator.request(router, lambda: update(repeater_status=last))
    assert status[0] == "STATUS_OK"
    assert status[-1] is last

    status = TPLinkRouterCoordinator.request(router, update)
    assert status[-1] is None
