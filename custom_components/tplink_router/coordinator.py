from __future__ import annotations
import hashlib
import asyncio
import logging
from functools import partial
from datetime import timedelta, datetime
from logging import Logger
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, Type
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from tplinkrouterc6u import (
    VPN,
    TplinkRouterProvider,
    AbstractRouter,
    Firmware,
    Status,
    RepeaterStatus,
    Connection,
    LTEStatus,
    SMS,
    ServingCell,
    VpnClientStatus,
    VPNStatus,
    PortStatus,
    RouterPortStatus,
    IPv4Reservation,
    MeshNode,
    MeshApClients,
    AccessControlStatus,
    BlockedDevice,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from .const import (
    DOMAIN,
    DEFAULT_NAME,
    DEFAULT_SCAN_PAUSE,
    DEFAULT_OFFLINE_TIMEOUT,
)
from .utils import safe_call, is_network_error, is_retryable_error
from .cleanup_observation import (
    CleanupPollState, PollCapture, capture_removal_evidence, fill_skipped_cleanup_protections,
)
from .cleanup_registry import CleanupPlatformCaches
from .wifi_password import (
    WIFI_PASSWORD_POLL_EVERY,
    collect_wifi_passwords,
)


def supports_led_control(router: AbstractRouter) -> bool:
    """Return True when the client exposes LED get/set methods (e.g. TL-SG108E)."""
    return hasattr(router, "led_status") and hasattr(router, "set_led")


# get_access_control() is two HTTP reads; refresh enable/mode less often than the blacklist.
ACCESS_CONTROL_STATUS_POLL_EVERY = 3


def supports_access_control(router: AbstractRouter) -> bool:
    """Return True when the client exposes the full Access Control blacklist API."""
    return all(
        hasattr(router, name)
        for name in (
            "get_blocked_devices",
            "block_device",
            "unblock_device",
            "get_access_control",
            "set_access_control",
        )
    )


def collect_mesh_nodes(
    router: AbstractRouter, logger: Logger, cleanup_capture: PollCapture | None = None,
) -> list[MeshNode] | None:
    """Return the EasyMesh node list, or None when this client can never provide one.

    None is the "stop asking" signal, matching how the other optional payloads in
    collect_status are gated. It covers both an older tplinkrouterc6u without the
    method and a client that implements the abstract default, so neither case logs
    a warning on every poll. A transient failure returns an empty list instead, so
    polling resumes on the next cycle.
    """
    getter = getattr(router, "get_mesh_nodes", None)
    if getter is None:
        if cleanup_capture is not None:
            cleanup_capture.mark_empty("mesh")
        return None
    try:
        return getter() if cleanup_capture is None else cleanup_capture.read("mesh", getter)
    except NotImplementedError:
        if cleanup_capture is not None:
            cleanup_capture.mark_empty("mesh")
        return None
    except Exception:
        logger.warning("TPLink Router failed to fetch mesh nodes", exc_info=True)
        return []


def collect_mesh_clients(
    router: AbstractRouter, logger: Logger
) -> list[MeshApClients] | None:
    """Return EasyMesh AP client lists, or None when this client can never provide them.

    Same None / list contract as collect_mesh_nodes: unsupported (missing method or
    abstract NotImplementedError) stops polling; a transient failure returns [] so
    the next cycle retries. Each successful call may hit the router once per AP.
    """
    getter = getattr(router, "get_mesh_clients", None)
    if getter is None:
        return None
    try:
        return getter()
    except NotImplementedError:
        return None
    except Exception:
        logger.warning("TPLink Router failed to fetch mesh clients", exc_info=True)
        return []


def enrich_status_with_mesh_clients(
    status: Status, mesh_ap_list: list[MeshApClients] | None
) -> None:
    """get_status() no longer carries ap_name/signal on tplinkrouterc6u 5.44+."""
    if not mesh_ap_list:
        return
    devices_by_mac = {device.macaddr: device for device in status.devices}
    for ap in mesh_ap_list:
        for client in ap.clients:
            mesh_client_device = devices_by_mac.get(client.macaddr)
            if not mesh_client_device:
                continue
            mesh_client_device.ap_name = ap.name
            if client.signal is not None:
                mesh_client_device.signal = client.signal


def collect_repeater_status(
    router: AbstractRouter,
    logger: Logger,
    default: RepeaterStatus | None = None,
) -> RepeaterStatus | None:
    """Read extender backhaul; keep *default* when a transient poll fails."""
    getter = getattr(router, "get_repeater_status", None)
    if getter is None:
        return None
    return safe_call(
        getter,
        logger,
        "fetch repeater backhaul",
        default=default,
        level=logging.DEBUG,
    )


def collect_status(
        router: AbstractRouter,
        lte_status: LTEStatus | None,
        serving_cells: list[ServingCell] | None,
        vpn_server_status: VPNStatus | None,
        vpn_client_status: VpnClientStatus | None,
        port_status: list[PortStatus | RouterPortStatus] | None,
        reservations: list[IPv4Reservation] | None,
        logger: Logger,
        mesh_nodes: list[MeshNode] | None = None,
        mesh_ap_list: list[MeshApClients] | None = None,
        led_status: bool | None = None,
        access_control: AccessControlStatus | None = None,
        blocked_devices: list[BlockedDevice] | None = None,
        poll_access_control_status: bool = True,
        repeater_status: RepeaterStatus | None = None,
        cleanup_capture: PollCapture | None = None,
        support_dhcp_reservations: bool = True,
) -> tuple[Status, LTEStatus | None, list[ServingCell] | None, VPNStatus | None,
           VpnClientStatus | None, list[PortStatus | RouterPortStatus] | None, list[SMS] | None,
           list[IPv4Reservation] | None, list[MeshNode] | None, list[MeshApClients] | None, bool | None,
           AccessControlStatus | None, list[BlockedDevice] | None, RepeaterStatus | None]:
    """Gather all status data from the router; a failing SMS fetch must not break the update."""
    if cleanup_capture is not None:
        cleanup_capture.reset()
    # None still means stop asking; cleanup may probe a skipped source for evidence only.
    mesh_polled = mesh_nodes is not None
    reservations_polled = reservations is not None
    blocked_polled = blocked_devices is not None
    status = router.get_status()
    sms_list = None
    if lte_status is not None:
        lte_status = router.get_lte_status()
    if serving_cells is not None:
        serving_cells = router.get_lte_serving_cells()
    if vpn_server_status is not None:
        vpn_server_status = router.get_vpn_status()
    if vpn_client_status is not None:
        vpn_client_status = router.get_vpn_client_status()
    if port_status is not None:
        port_status = router.get_port_status()
    if mesh_polled:
        mesh_nodes = collect_mesh_nodes(router, logger, cleanup_capture)
    # Independent of mesh_nodes: tplinkrouterc6u 5.44+ no longer fills ap_name/signal
    # in get_status(); merge from get_mesh_clients when the user opted in at setup.
    if mesh_ap_list is not None:
        mesh_ap_list = collect_mesh_clients(router, logger)
        enrich_status_with_mesh_clients(status, mesh_ap_list)
    if hasattr(router, "get_sms") and lte_status is not None:
        sms_list = safe_call(router.get_sms, logger, "fetch SMS")
    if reservations_polled:
        getter = router.get_ipv4_reservations
        if cleanup_capture is not None:
            getter = partial(cleanup_capture.read, "reservations", getter)
        reservations = safe_call(getter, logger, "fetch IPv4 reservations", default=reservations)
    if led_status is not None:
        led_status = safe_call(
            router.led_status, logger, "fetch LED status", level=logging.DEBUG
        )
    # Keep the last known Access Control state when one poll fails, so the
    # switches stay in place; None (unsupported) is never asked for.
    # Blacklist is polled every cycle (Blocked switches); enable/mode less often
    # because get_access_control() is two HTTP reads on the router.
    if access_control is not None and poll_access_control_status:
        access_control = safe_call(
            router.get_access_control, logger, "fetch Access Control status", default=access_control
        )
    if blocked_polled:
        getter = router.get_blocked_devices
        if cleanup_capture is not None:
            getter = partial(cleanup_capture.read, "blocked", getter)
        blocked_devices = safe_call(getter, logger, "fetch blocked devices", default=blocked_devices)
    repeater_status = collect_repeater_status(
        router, logger, default=repeater_status
    )
    if cleanup_capture is not None:
        fill_skipped_cleanup_protections(
            router, cleanup_capture, logger,
            mesh_polled=mesh_polled,
            reservations_polled=reservations_polled,
            blocked_polled=blocked_polled,
            support_dhcp_reservations=support_dhcp_reservations,
        )
        cleanup_capture.complete(status)
    return (
        status,
        lte_status,
        serving_cells,
        vpn_server_status,
        vpn_client_status,
        port_status,
        sms_list,
        reservations,
        mesh_nodes,
        mesh_ap_list,
        led_status,
        access_control,
        blocked_devices,
        repeater_status,
    )


class TPLinkRouterCoordinator(DataUpdateCoordinator):
    # Class defaults: tests construct coordinators without calling __init__.
    keep_session: bool = False
    _session_open: bool = False
    # A session whose logout failed. Polls must not reuse it, but the router may still hold it.
    # A new login clears this: the client then only knows the new session.
    _logout_pending: bool = False

    def __init__(
            self,
            hass: HomeAssistant,
            router: AbstractRouter,
            update_interval: int,
            firmware: Firmware,
            status: Status,
            lte_status: LTEStatus | None,
            logger: Logger,
            unique_id: str,
            vpn_server_status: VPNStatus | None = None,
            vpn_client_status: VpnClientStatus | None = None,
            serving_cells: list[ServingCell] | None = None,
            port_status: list[PortStatus | RouterPortStatus] | None = None,
            retries: int = 3,
            backoff_seconds: float = 1.0,
            scan_pause_minutes: int = DEFAULT_SCAN_PAUSE,
            offline_timeout_seconds: int = DEFAULT_OFFLINE_TIMEOUT,
            reservations: list[IPv4Reservation] | None = None,
            support_dhcp_reservations: bool = True,
            mesh_nodes: list[MeshNode] | None = None,
            mesh_ap_list: list[MeshApClients] | None = None,
            led_status: bool | None = None,
            access_control: AccessControlStatus | None = None,
            blocked_devices: list[BlockedDevice] | None = None,
            repeater_status: RepeaterStatus | None = None,
            wifi_passwords: dict[str, dict[str, Any]] | None = None,
            wifi_password_unsupported: set[str] | None = None,
            keep_session: bool = False,
    ) -> None:
        self.router = router
        self.keep_session = keep_session
        # ConfigEntry.entry_id, not the flow unique_id (LAN MAC). Entity unique_ids
        # and device-registry lookups are scoped to this value.
        self.unique_id = unique_id
        self.status = status
        self.tracked = {}
        self.lte_status = lte_status
        self.serving_cells = serving_cells
        self.port_status = port_status
        self.retries = retries
        self.backoff_seconds = backoff_seconds
        self.scan_pause_minutes = scan_pause_minutes
        self.offline_timeout_seconds = offline_timeout_seconds
        # A list (including []) means poll each cycle; None means the client cannot
        # provide a node list. Setup probes once so entities exist before the first interval.
        self.mesh_nodes: list[MeshNode] | None = mesh_nodes
        # Same None/list contract as mesh_nodes.
        self.mesh_ap_list: list[MeshApClients] | None = mesh_ap_list
        # None when the client has no repeater API; otherwise the last successful reading.
        self.repeater_status = repeater_status
        self.led_status: bool | None = led_status
        # None means Access Control is unsupported: no entities and no polling.
        self.access_control: AccessControlStatus | None = access_control
        self.blocked_devices: list[BlockedDevice] | None = blocked_devices
        self._access_control_poll_count = 0
        # Setup probe. None means do not poll and do not add password sensors.
        # A dict (even empty) keeps polling. Keys in _wifi_password_unsupported
        # raised before any successful read and are not called again.
        self.wifi_passwords = wifi_passwords
        self._wifi_password_unsupported: set[str] = set(wifi_password_unsupported or ())
        self._wifi_password_poll_count = 0
        # async_get_or_create takes these keywords; iterating DeviceInfo as a dict
        # is deprecated since it became a dataclass.
        self.device_info_kwargs: dict[str, Any] = {
            "configuration_url": router.host,
            "connections": {(CONNECTION_NETWORK_MAC, self.status.lan_macaddr)},
            "identifiers": {(DOMAIN, self.status.lan_macaddr)},
            "manufacturer": "TPLink",
            "model": firmware.model,
            "name": DEFAULT_NAME,
            "sw_version": firmware.firmware_version,
            "hw_version": firmware.hardware_version,
        }
        self.device_info = DeviceInfo(**self.device_info_kwargs)

        self.vpn_server_status = vpn_server_status
        self.vpn_client_status = vpn_client_status
        self.reservations: list[IPv4Reservation] | None = reservations
        self.support_dhcp_reservations = support_dhcp_reservations

        self.cleanup_poll = CleanupPollState()
        self.cleanup_platform_caches = CleanupPlatformCaches()
        self.cleanup_runtime = None
        self._scan_stopped_at: datetime | None = None
        self.removal_reload_unsub: CALLBACK_TYPE | None = None
        self._last_update_time: datetime | None = None
        self._sms_hashes: set[str] = set()
        self.new_sms: list[SMS] = []
        self._lock = asyncio.Lock()
        # async_stop sets this so an in-flight poll skips further authorize/request
        # cycles and retries instead of holding unload or shutdown.
        self._shutting_down = False

        super().__init__(
            hass,
            logger,
            name=DOMAIN,
            update_interval=timedelta(seconds=update_interval),
        )

    def _should_stop_polling(self) -> bool:
        return self._shutting_down or bool(getattr(self.hass, "is_stopping", False))

    @property
    def scan_stopped_at(self) -> datetime | None:
        return self._scan_stopped_at

    @scan_stopped_at.setter
    def scan_stopped_at(self, value: datetime | None) -> None:
        self._scan_stopped_at = value
        if value is not None:
            self._invalidate_cleanup_poll()

    def _invalidate_cleanup_poll(self) -> None:
        state = getattr(self, "cleanup_poll", None)
        if state is not None:
            state.invalidate()
        runtime = getattr(self, "cleanup_runtime", None)
        if runtime is not None:
            runtime.invalidate()

    async def async_stop(self) -> None:
        """Stop scheduled polls and skip further router requests (unload/reload)."""
        self._shutting_down = True
        self._invalidate_cleanup_poll()
        await self.async_shutdown()
        await self.async_release_session()

    @staticmethod
    async def get_client(hass: HomeAssistant, host: str, password: str, username: str, logger: Logger,
                         verify_ssl: bool) -> AbstractRouter:
        return await hass.async_add_executor_job(TplinkRouterProvider.get_client, host, password, username,
                                                 logger, verify_ssl)

    @staticmethod
    def get_client_by_class(client_class: str) -> Type[AbstractRouter]:
        return TplinkRouterProvider.get_clients()[client_class]

    @staticmethod
    def has_client_class(client_class: str) -> bool:
        return client_class in TplinkRouterProvider.get_clients()

    @staticmethod
    def request(router: AbstractRouter, callback: Callable, logout_failed: Callable | None = None):
        router.authorize()
        try:
            return callback()
        finally:
            try:
                router.logout()
            except Exception:
                # Keep normal status behavior, but discard cleanup evidence.
                if logout_failed is not None:
                    logout_failed()

    async def _async_cleanup_refresh(self):
        """Strict read-only session; take the router lock only for this login."""
        async with self._lock:
            if self._should_stop_polling() or self.scan_stopped_at is not None:
                raise RuntimeError("Cleanup refresh interrupted")
            return await self.hass.async_add_executor_job(
                capture_removal_evidence, self.router, self._request_once
            )

    def _request_once(
        self, router: AbstractRouter, callback: Callable, logout_failed: Callable | None = None
    ) -> Any:
        """Log out of a kept session, then use a login of its own. The caller holds ``_lock``."""
        self._release_session()

        def logged_in() -> Any:
            self._logout_pending = False
            return callback()

        def on_logout_failed() -> None:
            self._logout_pending = self.keep_session
            if logout_failed is not None:
                logout_failed()

        return TPLinkRouterCoordinator.request(router, logged_in, on_logout_failed)

    def _request(
        self, callback: Callable, *, replay: bool = False, logout_failed: Callable | None = None
    ) -> Any:
        """Run *callback* logged in to the router. The caller holds ``_lock``.

        With ``keep_session`` the login is reused by later polls. *replay* allows a second
        call after a new login when the kept session turns out to be dead, so only reads may
        set it: an action can raise after the router carried it out, and a repeat would send
        the SMS twice. Actions start with a new login instead.
        """
        # While fetching is paused the user is expected to be in the web interface. After
        # async_stop nothing would log out of a session opened by an action still in the queue.
        if not self.keep_session or self._shutting_down or self.scan_stopped_at is not None:
            return self._request_once(self.router, callback, logout_failed)

        try:
            if self._session_open and replay:
                try:
                    return callback()
                except Exception as error:
                    self._release_session()
                    if is_network_error(error):
                        raise
                    self.logger.debug("TPLink Router session was lost, logging in again: %s", error)
            else:
                self._release_session()

            self.router.authorize()
            self._session_open = True
            self._logout_pending = False
            try:
                return callback()
            except Exception:
                self._release_session()
                raise
        finally:
            # Home Assistant cancels a slow request when it stops, but this thread runs on and
            # can log in after async_stop has released the session.
            if self._shutting_down and self._session_open:
                self._release_session()

    def _release_session(self) -> None:
        """Log out of a kept session, or retry a logout that failed before."""
        if not self._session_open and not self._logout_pending:
            return
        self._session_open = False
        try:
            self.router.logout()
        except Exception as error:
            # The router may still hold the session, and a single-session router would refuse
            # the next login, so every later request tries again before it logs in.
            self._logout_pending = True
            self.logger.debug("TPLink Router logout failed, will retry: %s", error)
        else:
            self._logout_pending = False

    async def async_release_session(self) -> None:
        """Log out of a kept session, after the request in progress if there is one."""
        if not self.keep_session:
            return
        async with self._lock:
            await self.hass.async_add_executor_job(self._release_session)

    @asynccontextmanager
    async def async_session_released(self) -> AsyncIterator[None]:
        """Log out of a kept session and hold back requests while another client logs in."""
        if not self.keep_session:
            yield
            return
        async with self._lock:
            await self.hass.async_add_executor_job(self._release_session)
            yield

    async def _run_router_request(self, callback: Callable) -> Any:
        async with self._lock:
            self._invalidate_cleanup_poll()
            return await self.hass.async_add_executor_job(self._request, callback)

    async def reboot(self) -> None:
        await self._run_router_request(self.router.reboot)

    async def set_wifi(self, wifi: Connection, enable: bool) -> None:
        def callback():
            self.router.set_wifi(wifi, enable)

        await self._run_router_request(callback)

    async def set_vpn_server(self, kind: VPN, enable: bool) -> None:
        def callback():
            self.router.set_vpn(kind, enable)

        await self._run_router_request(callback)

    async def set_vpn_client(self, enable: bool) -> None:
        def callback():
            self.router.set_vpn_client(enable)

        await self._run_router_request(callback)

    async def set_vpn_client_server(self, server_id, enable: bool) -> None:
        def callback():
            self.router.set_vpn_client_server(server_id, enable)

        await self._run_router_request(callback)

    async def set_vpn_client_device(self, mac: str, enable: bool) -> None:
        def callback():
            self.router.set_vpn_client_device(mac, enable)

        await self._run_router_request(callback)

    async def set_ipv4_dhcps(self, enable: bool) -> None:
        def callback():
            self.router.set_ipv4_dhcps(enable)

        await self._run_router_request(callback)

    async def set_ewan_connect(self, enable: bool) -> None:
        def callback():
            self.router.set_ewan_connect(enable)

        await self._run_router_request(callback)

    async def set_led(self, enable: bool) -> None:
        def callback():
            self.router.set_led(enable)

        await self._run_router_request(callback)

    async def add_ipv4_reservation(
        self, mac: str, ip: str, comment: str = "", enable: bool = True
    ) -> None:
        def callback():
            self.router.add_ipv4_reservation(mac, ip, comment, enable)

        await self._run_router_request(callback)
        await self.async_request_refresh()

    async def delete_ipv4_reservation(self, mac: str) -> None:
        def callback():
            self.router.delete_ipv4_reservation(mac)

        await self._run_router_request(callback)
        await self.async_request_refresh()

    async def set_access_control(self, enable: bool) -> None:
        """Turn Access Control on or off; the router's blacklist/whitelist mode is left as it is."""
        def callback():
            self.router.set_access_control(enable=enable)
            return self.router.get_access_control()

        self.access_control = await self._run_router_request(callback)
        self.async_update_listeners()

    async def block_device(self, mac: str, name: str = "") -> None:
        """Add a device to the blacklist; never turns Access Control on or changes the mode."""
        def callback():
            self.router.block_device(mac, name)
            return self.router.get_blocked_devices()

        self.blocked_devices = await self._run_router_request(callback)
        self.async_update_listeners()

    async def unblock_device(self, mac: str) -> None:
        def callback():
            self.router.unblock_device(mac)
            return self.router.get_blocked_devices()

        self.blocked_devices = await self._run_router_request(callback)
        self.async_update_listeners()

    async def send_sms(self, number: str, text: str) -> None:
        def callback():
            self.router.send_sms(number, text)

        await self._run_router_request(callback)

    async def get_sms(self, unread_only: bool = False) -> list[SMS]:
        """Return the library inbox listing; MR clients still expose only the first page.

        Filtering unread messages happens after that listing, so an unread
        message on a later MR page is not included.
        """
        sms_list = await self._run_router_request(self.router.get_sms)
        if unread_only:
            sms_list = [sms for sms in sms_list if sms.unread]
        return sms_list

    async def _async_update_data(self):
        retries = max(1, int(self.retries))
        last_error: Exception | None = None
        cleanup_state = getattr(self, "cleanup_poll", None)

        # Count a password poll once per update, not once per retry.
        wifi_poll_counted = False

        def update_once(capture: PollCapture | None):
            nonlocal wifi_poll_counted
            # Blacklist every cycle; enable/mode every Nth (get_access_control is 2 reads).
            self._access_control_poll_count += 1
            poll_ac_status = (
                self._access_control_poll_count % ACCESS_CONTROL_STATUS_POLL_EVERY == 1
            )
            poll_wifi_passwords = False
            # Tests construct coordinators without calling __init__.
            if getattr(self, "wifi_passwords", None) is not None:
                if not wifi_poll_counted:
                    wifi_poll_counted = True
                    self._wifi_password_poll_count += 1
                poll_wifi_passwords = (
                    self._wifi_password_poll_count % WIFI_PASSWORD_POLL_EVERY == 1
                )

            def collect():
                collected = collect_status(
                    self.router,
                    self.lte_status,
                    self.serving_cells,
                    self.vpn_server_status,
                    self.vpn_client_status,
                    self.port_status,
                    self.reservations,
                    self.logger,
                    self.mesh_nodes,
                    self.mesh_ap_list,
                    self.led_status,
                    self.access_control,
                    self.blocked_devices,
                    poll_access_control_status=poll_ac_status,
                    repeater_status=self.repeater_status,
                    cleanup_capture=capture,
                    support_dhcp_reservations=getattr(self, "support_dhcp_reservations", True),
                )
                if poll_wifi_passwords:
                    # Tests construct coordinators without calling __init__.
                    skip = getattr(self, "_wifi_password_unsupported", None)
                    if not isinstance(skip, set):
                        skip = set()
                        self._wifi_password_unsupported = skip
                    self.wifi_passwords = collect_wifi_passwords(
                        self.router,
                        collected[0],
                        self.logger,
                        default=self.wifi_passwords,
                        skip=skip,
                    )
                return collected

            return self._request(
                collect, replay=True, logout_failed=capture.reset if capture is not None else None
            )

        for attempt in range(retries):
            if self._should_stop_polling():
                self._invalidate_cleanup_poll()
                return
            try:
                # Hold the router lock only for the authorize/request/logout cycle,
                # not for inter-attempt backoff, so switch/reboot/SMS can proceed.
                observe = False
                async with self._lock:
                    if self._should_stop_polling():
                        self._invalidate_cleanup_poll()
                        return
                    if self.scan_stopped_at is not None:
                        # scan_pause_minutes == 0 keeps fetching paused until turned
                        # back on manually (no automatic re-enable).
                        if (
                            self.scan_pause_minutes <= 0
                            or self.scan_stopped_at > (
                                datetime.now()
                                - timedelta(minutes=self.scan_pause_minutes)
                            )
                        ):
                            self._invalidate_cleanup_poll()
                            return
                        self.scan_stopped_at = None

                    capture = cleanup_state.begin() if cleanup_state is not None else None
                    (
                        self.status,
                        self.lte_status,
                        self.serving_cells,
                        self.vpn_server_status,
                        self.vpn_client_status,
                        self.port_status,
                        sms_list,
                        self.reservations,
                        self.mesh_nodes,
                        self.mesh_ap_list,
                        self.led_status,
                        self.access_control,
                        self.blocked_devices,
                        self.repeater_status,
                    ) = await self.hass.async_add_executor_job(update_once, capture)

                    if capture is not None:
                        if self._should_stop_polling() or self.scan_stopped_at is not None:
                            self._invalidate_cleanup_poll()
                        else:
                            observe = cleanup_state.finish(capture)

                if sms_list is not None:
                    self._process_sms_list(sms_list)
                self._last_update_time = datetime.now()
                if observe:
                    if self._should_stop_polling() or self.scan_stopped_at is not None:
                        self._invalidate_cleanup_poll()
                    else:
                        runtime = getattr(self, "cleanup_runtime", None)
                        if runtime is not None:
                            await runtime.async_observe(cleanup_state)
                return
            except asyncio.CancelledError:
                self._invalidate_cleanup_poll()
                raise
            except Exception as error:
                self._invalidate_cleanup_poll()
                if not is_retryable_error(error):
                    raise
                last_error = error
                self.logger.warning(
                    "TPLink Router request attempt %s/%s failed: %s",
                    attempt + 1,
                    retries,
                    error,
                )
                if attempt < retries - 1:
                    if self._should_stop_polling():
                        self._invalidate_cleanup_poll()
                        return
                    await asyncio.sleep(self.backoff_seconds * (attempt + 1))

        if last_error is not None:
            raise last_error

    def _process_sms_list(self, sms_list: list[SMS]) -> None:
        current_hashes: set[str] = set()
        new_items: list[SMS] = []
        for sms in sms_list:
            h = TPLinkRouterCoordinator._hash_item(sms)
            current_hashes.add(h)
            if self._last_update_time is not None and h not in self._sms_hashes:
                new_items.append(sms)
        # Keep only hashes present in the current mailbox to avoid unbounded growth.
        self._sms_hashes = current_hashes
        self.new_sms = new_items

    @staticmethod
    def _hash_item(sms: SMS) -> str:
        key = f"{sms.sender}|{sms.content}|{sms.received_at.isoformat()}"
        return hashlib.sha1(key.encode("utf-8")).hexdigest()
