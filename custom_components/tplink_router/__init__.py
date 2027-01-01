from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
    CONF_SCAN_INTERVAL,
    CONF_VERIFY_SSL,
    EVENT_HOMEASSISTANT_STOP,
    Platform,
)
from datetime import datetime
from homeassistant.core import Event, HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers.event import async_call_later
import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from .const import (
    DOMAIN,
    DEFAULT_USER,
    EVENT_NEW_SMS,
    CONF_CLIENT_CLASS,
    CONF_SUPPORT_VPN,
    CONF_SUPPORT_TRACKER,
    CONF_SUPPORT_MESH_CLIENTS,
    CONF_SUPPORT_DHCP_RESERVATIONS,
    CONF_SUPPORT_WIFI_PASSWORDS,
    CONF_SUPPORT_SERVING_CELLS,
    CONF_KEEP_SESSION,
    CONF_SCAN_RETRIES,
    CONF_SCAN_BACKOFF,
    CONF_SCAN_PAUSE,
    CONF_OFFLINE_TIMEOUT,
    DEFAULT_SCAN_RETRIES,
    DEFAULT_SCAN_BACKOFF,
    DEFAULT_SCAN_PAUSE,
    DEFAULT_OFFLINE_TIMEOUT,
)
import logging
import hashlib
from .coordinator import (
    TPLinkRouterCoordinator,
    collect_mesh_clients,
    collect_mesh_nodes,
    collect_repeater_status,
    enrich_status_with_mesh_clients,
    supports_access_control,
    supports_led_control,
)
from .cleanup_runtime import (
    async_cleanup_update_only, cleanup_entry_metadata, create_cleanup_runtime,
)
from .cleanup_registry import create_removal_transaction
from .client_cleanup import create_cleanup_persistence
from .device_tracker import MESH_ID_MARKER, async_prune_unlisted_clients, resolve_via_device_id
from .utils import validate_ipv4_address, validate_mac_address, is_retryable_error
from .wifi_password import async_remove_change_store, collect_wifi_passwords
from homeassistant.helpers import device_registry, entity_registry


def _vol_mac(value: str) -> str:
    try:
        return validate_mac_address(value)
    except ValueError as err:
        raise vol.Invalid(str(err)) from err


def _vol_ipv4(value: str) -> str:
    try:
        return validate_ipv4_address(value)
    except ValueError as err:
        raise vol.Invalid(str(err)) from err


ADD_RESERVATION_SCHEMA = vol.Schema(
    {
        vol.Required("device"): cv.string,
        vol.Required("mac"): vol.All(cv.string, _vol_mac),
        vol.Required("ip"): vol.All(cv.string, _vol_ipv4),
        vol.Optional("comment", default=""): cv.string,
        vol.Optional("enable", default=True): cv.boolean,
    }
)
DELETE_RESERVATION_SCHEMA = vol.Schema(
    {
        vol.Required("device"): cv.string,
        vol.Required("mac"): vol.All(cv.string, _vol_mac),
    }
)
BLOCK_DEVICE_SCHEMA = vol.Schema(
    {
        vol.Required("device"): cv.string,
        vol.Required("mac"): vol.All(cv.string, _vol_mac),
        vol.Optional("name", default=""): cv.string,
    }
)
UNBLOCK_DEVICE_SCHEMA = vol.Schema(
    {
        vol.Required("device"): cv.string,
        vol.Required("mac"): vol.All(cv.string, _vol_mac),
    }
)
GET_SMS_SCHEMA = vol.Schema(
    {
        vol.Required("device"): cv.string,
        vol.Optional("unread_only", default=False): cv.boolean,
    }
)
SERVICES = (
    "send_sms",
    "get_sms",
    "add_reservation",
    "delete_reservation",
    "block_device",
    "unblock_device",
)
PLATFORMS: list[Platform] = [
    Platform.DEVICE_TRACKER,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.BUTTON,
]

_LOGGER = logging.getLogger(__name__)

# Seconds to wait after a device deletion before reloading, so deleting several
# devices in a row costs one reload (and one router login).
REMOVAL_RELOAD_DELAY = 10


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    host = entry.data[CONF_HOST]
    if not (host.startswith('http://') or host.startswith('https://')):
        host = "http://{}".format(host)
    verify_ssl = entry.data[CONF_VERIFY_SSL] if CONF_VERIFY_SSL in entry.data else False
    support_vpn = entry.data.get(CONF_SUPPORT_VPN, True)
    support_mesh_clients = entry.data.get(CONF_SUPPORT_MESH_CLIENTS, False)
    support_dhcp_reservations = entry.data.get(CONF_SUPPORT_DHCP_RESERVATIONS, True)
    support_serving_cells = entry.data.get(CONF_SUPPORT_SERVING_CELLS, True)
    support_wifi_passwords = entry.data.get(CONF_SUPPORT_WIFI_PASSWORDS, False)

    try:
        client_class = entry.data.get(CONF_CLIENT_CLASS)
        # A stored name that left the library registry cannot be constructed.
        if not client_class or not TPLinkRouterCoordinator.has_client_class(client_class):
            client = await TPLinkRouterCoordinator.get_client(
                hass=hass,
                host=host,
                password=entry.data[CONF_PASSWORD],
                username=entry.data.get(CONF_USERNAME, DEFAULT_USER),
                logger=_LOGGER,
                verify_ssl=verify_ssl
            )
            new_data = dict(entry.data)
            new_data[CONF_CLIENT_CLASS] = client.__class__.__name__
            hass.config_entries.async_update_entry(
                entry,
                data=new_data,
            )
        else:
            client = TPLinkRouterCoordinator.get_client_by_class(client_class)(
                host=host,
                password=entry.data[CONF_PASSWORD],
                username=entry.data.get(CONF_USERNAME, DEFAULT_USER),
                logger=_LOGGER,
                verify_ssl=verify_ssl
            )

        wifi_password_unsupported: set[str] = set()

        def callback():
            firm = client.get_firmware()
            stat = client.get_status()
            lte_stat = None
            if hasattr(client, "get_lte_status"):
                try:
                    lte_stat = client.get_lte_status()
                except Exception as err:
                    _LOGGER.debug(
                        "TP-Link router %s: get_lte_status failed: %s",
                        client.__class__.__name__,
                        err,
                    )
            vpn_server_stat = None
            vpn_client_stat = None
            if support_vpn:
                if hasattr(client, "get_vpn_status"):
                    try:
                        vpn_server_stat = client.get_vpn_status()
                    except Exception as err:
                        _LOGGER.debug(
                            "TP-Link router %s: get_vpn_status failed: %s",
                            client.__class__.__name__,
                            err,
                        )
                if hasattr(client, "get_vpn_client_status"):
                    try:
                        vpn_client_stat = client.get_vpn_client_status()
                    except Exception as err:
                        _LOGGER.debug(
                            "TP-Link router %s: get_vpn_client_status failed: %s",
                            client.__class__.__name__,
                            err,
                        )
            serving_cells = None
            if support_serving_cells:
                if hasattr(client, "get_lte_serving_cells"):
                    try:
                        serving_cells = client.get_lte_serving_cells()
                    except Exception as err:
                        _LOGGER.debug(
                            "TP-Link router %s: get_lte_serving_cells failed: %s",
                            client.__class__.__name__,
                            err,
                        )
            port_status = None
            if hasattr(client, "get_port_status"):
                try:
                    port_status = client.get_port_status()
                except Exception as err:
                    _LOGGER.debug(
                        "TP-Link router %s: get_port_status failed: %s",
                        client.__class__.__name__,
                        err,
                    )
            sms_list = None
            if hasattr(client, "get_sms") and lte_stat is not None:
                try:
                    sms_list = client.get_sms()
                except Exception as err:
                    _LOGGER.debug(
                        "TP-Link router %s: get_sms failed: %s",
                        client.__class__.__name__,
                        err,
                    )
            reservations = None
            if support_dhcp_reservations and hasattr(client, "get_ipv4_reservations"):
                try:
                    reservations = client.get_ipv4_reservations()
                except Exception as err:
                    _LOGGER.debug(
                        "TP-Link router %s: get_ipv4_reservations failed: %s",
                        client.__class__.__name__,
                        err,
                    )
            # Setup must probe once: node trackers are created from this result before the first interval.
            # None means unsupported and stops later polls; a list, including [], keeps polling.
            mesh_nodes = collect_mesh_nodes(client, _LOGGER)
            # Each get_mesh_clients call may hit the router once per AP, so this stays opt-in.
            mesh_ap_list = None
            if support_mesh_clients:
                mesh_ap_list = collect_mesh_clients(client, _LOGGER)
                if mesh_ap_list is not None:
                    enrich_status_with_mesh_clients(stat, mesh_ap_list)

            led_status = None
            if supports_led_control(client):
                try:
                    led_status = client.led_status()
                except Exception as err:
                    _LOGGER.debug(
                        "TP-Link router %s: led_status failed: %s",
                        client.__class__.__name__,
                        err,
                    )
            # Probe Access Control once: a client class shared by many models may
            # have the methods while this firmware has no Access Control page.
            access_control = None
            blocked_devices = None
            if supports_access_control(client):
                try:
                    blocked_devices = client.get_blocked_devices()
                    access_control = client.get_access_control()
                except Exception as err:
                    access_control = None
                    blocked_devices = None
                    _LOGGER.debug(
                        "TP-Link router %s: Access Control failed: %s",
                        client.__class__.__name__,
                        err,
                    )
            # Same optional-read contract as LTE: probe get_wifi in this login.
            # None stops polling and skips password sensors; a dict (even empty) keeps polling.
            wifi_passwords = None
            if support_wifi_passwords and hasattr(client, "get_wifi"):
                wifi_passwords = collect_wifi_passwords(
                    client, stat, _LOGGER, skip=wifi_password_unsupported
                )
                if wifi_passwords is None:
                    _LOGGER.debug(
                        "TP-Link router %s: get_wifi failed, Wi-Fi password sensors disabled",
                        client.__class__.__name__,
                    )
            return (
                firm,
                stat,
                lte_stat,
                vpn_server_stat,
                vpn_client_stat,
                serving_cells,
                port_status,
                sms_list,
                reservations,
                mesh_nodes,
                mesh_ap_list,
                led_status,
                access_control,
                blocked_devices,
                collect_repeater_status(client, _LOGGER),
                wifi_passwords,
            )

        (
            firmware,
            status,
            lte_status,
            vpn_server_stat,
            vpn_client_status,
            serving_cells,
            port_status,
            sms_list,
            reservations,
            mesh_nodes,
            mesh_ap_list,
            led_status,
            access_control,
            blocked_devices,
            repeater_status,
            wifi_passwords,
        ) = await hass.async_add_executor_job(
            TPLinkRouterCoordinator.request, client, callback
        )
    except Exception as error:
        if is_retryable_error(error):
            raise ConfigEntryNotReady(
                f"TPLink Router setup failed for {host}: {error}"
            ) from error
        _LOGGER.error(
            "TPLink Router setup failed for %s: %s",
            host,
            error,
            exc_info=True,
        )
        return False
    coordinator = TPLinkRouterCoordinator(hass, client, entry.data[CONF_SCAN_INTERVAL], firmware, status,
                                          lte_status, _LOGGER, entry.entry_id, vpn_server_stat, vpn_client_status,
                                          serving_cells, port_status,
                                          retries=entry.data.get(CONF_SCAN_RETRIES, DEFAULT_SCAN_RETRIES),
                                          backoff_seconds=entry.data.get(CONF_SCAN_BACKOFF, DEFAULT_SCAN_BACKOFF),
                                          scan_pause_minutes=entry.data.get(CONF_SCAN_PAUSE, DEFAULT_SCAN_PAUSE),
                                          offline_timeout_seconds=entry.data.get(
                                              CONF_OFFLINE_TIMEOUT, DEFAULT_OFFLINE_TIMEOUT),
                                          reservations=reservations,
                                          support_dhcp_reservations=support_dhcp_reservations,
                                          mesh_nodes=mesh_nodes,
                                          mesh_ap_list=mesh_ap_list,
                                          led_status=led_status,
                                          access_control=access_control,
                                          blocked_devices=blocked_devices,
                                          repeater_status=repeater_status,
                                          wifi_passwords=wifi_passwords,
                                          wifi_password_unsupported=wifi_password_unsupported,
                                          keep_session=entry.data.get(CONF_KEEP_SESSION, False))

    if coordinator.keep_session:
        async def async_log_out_on_stop(_event: Event) -> None:
            await coordinator.async_stop()

        # Home Assistant does not unload entries when it stops.
        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_log_out_on_stop)
        )

    if sms_list is not None:
        coordinator._process_sms_list(sms_list)
        coordinator._last_update_time = datetime.now()
    _async_add_listeners(hass, coordinator)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    # Parent links use via_device_id, which resolves only after the router device exists.
    device_registry.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **coordinator.device_info_kwargs
    )

    # Load cleanup state before platform discovery. Cleanup failure must not stop routing data.
    try:
        coordinator.cleanup_runtime = await create_cleanup_runtime(
            hass, entry, _LOGGER, max_gap_seconds=max(1, entry.data[CONF_SCAN_INTERVAL] * 2),
            coordinator=coordinator,
        )
    except Exception:
        coordinator.cleanup_runtime = None
        _LOGGER.warning("TP-Link cleanup initialization failed; cleanup suspended")

    # Platforms restore client entities from the registry, so the allowlist has to
    # run first or dropped entities would come back on this setup.
    async_prune_unlisted_clients(hass, entry, coordinator)

    platforms = list(PLATFORMS)
    if not entry.data.get(CONF_SUPPORT_TRACKER, True):
        platforms.remove(Platform.DEVICE_TRACKER)

    await hass.config_entries.async_forward_entry_setups(entry, platforms)
    coordinator.cleanup_entry_data = dict(entry.data)
    coordinator.cleanup_entry_metadata = cleanup_entry_metadata(entry)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    register_services(hass, coordinator)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # Stop polling before platforms unload so we do not start a new
    # authorize/request cycle (or retry) while HA is shutting down/reloading.
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is not None:
        await coordinator.async_stop()
        if getattr(coordinator, "removal_reload_unsub", None) is not None:
            coordinator.removal_reload_unsub()
            coordinator.removal_reload_unsub = None

    platforms = list(PLATFORMS)
    if not entry.data.get(CONF_SUPPORT_TRACKER, True):
        platforms.remove(Platform.DEVICE_TRACKER)
    unload_ok = await hass.config_entries.async_unload_platforms(entry, platforms)

    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data[DOMAIN]:
            for svc in SERVICES:
                if hass.services.has_service(DOMAIN, svc):
                    hass.services.async_remove(DOMAIN, svc)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete what the entry stored on disk once it is removed."""
    await async_remove_change_store(hass, entry.entry_id)
    await create_cleanup_persistence(hass, entry.entry_id).async_remove()
    await create_removal_transaction(hass, entry.entry_id).async_remove()


def _device_macs(device_entry: device_registry.DeviceEntry) -> set[str]:
    """Return the MACs a registry device is known by, in ``format_mac`` form."""
    macs = {
        device_registry.format_mac(value)
        for connection_type, value in device_entry.connections
        if connection_type == device_registry.CONNECTION_NETWORK_MAC
    }
    macs |= {
        device_registry.format_mac(value)
        for domain, value in device_entry.identifiers
        if domain == DOMAIN
    }
    return macs


def _protected_macs(coordinator: TPLinkRouterCoordinator, config_entry: ConfigEntry) -> set[str]:
    """MACs whose devices must not be deleted.

    The router, its mesh nodes, clients the router currently reports (they would be
    re-created on the next poll) and blocked clients (deleting their switch would
    leave no way to unblock them from Home Assistant). The entry's unique_id is the
    router's MAC, which keeps the router protected even without a status.
    """
    macs: list[str] = [config_entry.unique_id]
    status = coordinator.status
    if status is not None:
        macs.append(status.lan_macaddr)
        macs.extend(device.macaddr for device in status.devices or [])
    macs.extend(node.macaddr for node in coordinator.mesh_nodes or [])
    macs.extend(device.macaddr for device in coordinator.blocked_devices or [])
    return {device_registry.format_mac(mac) for mac in macs if mac}


def _is_mesh_node_device(
    hass: HomeAssistant, coordinator: TPLinkRouterCoordinator, device_entry: device_registry.DeviceEntry
) -> bool:
    """Whether the device has a mesh node tracker.

    Checked in the entity registry because a failed mesh fetch leaves
    ``coordinator.mesh_nodes`` empty until the next poll.
    """
    prefix = f"{coordinator.unique_id}_{DOMAIN}_{MESH_ID_MARKER}"
    return any(
        entry.platform == DOMAIN and entry.unique_id.startswith(prefix)
        for entry in entity_registry.async_entries_for_device(
            entity_registry.async_get(hass), device_entry.id, include_disabled_entities=True
        )
    )


@callback
def _schedule_reload_after_removal(hass: HomeAssistant, coordinator: TPLinkRouterCoordinator,
                                   entry_id: str) -> None:
    """Reload once, shortly after the last of a run of device deletions.

    Platforms keep in-memory sets of the MACs they created entities for. Reloading
    rebuilds them, so a deleted client that connects again gets new entities.
    """
    if coordinator.removal_reload_unsub is not None:
        coordinator.removal_reload_unsub()

    @callback
    def _reload(_now) -> None:
        coordinator.removal_reload_unsub = None
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is not None and entry.state is ConfigEntryState.LOADED:
            hass.config_entries.async_schedule_reload(entry_id)

    coordinator.removal_reload_unsub = async_call_later(hass, REMOVAL_RELOAD_DELAY, _reload)


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: ConfigEntry, device_entry: device_registry.DeviceEntry
) -> bool:
    """Allow deleting a client device the router no longer reports."""
    coordinator = hass.data.get(DOMAIN, {}).get(config_entry.entry_id)
    if coordinator is None:
        return False
    macs = _device_macs(device_entry)
    if not macs or macs & _protected_macs(coordinator, config_entry):
        return False
    # A non-empty mesh_nodes list is the last successful fetch, so a satellite
    # missing from it can be deleted. An empty list is a failed fetch (or no
    # mesh data yet): keep satellites that still have a tracker until the next poll.
    if not coordinator.mesh_nodes and _is_mesh_node_device(hass, coordinator, device_entry):
        return False
    _schedule_reload_after_removal(hass, coordinator, config_entry.entry_id)
    return True


async def async_reload_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    coordinator = hass.data.get(DOMAIN, {}).get(config_entry.entry_id)
    if coordinator is not None and await async_cleanup_update_only(coordinator, config_entry):
        return
    await hass.config_entries.async_reload(config_entry.entry_id)


def get_coordinator_for_device(
    hass: HomeAssistant,
    device_id: str | None,
    method_name: str,
) -> TPLinkRouterCoordinator | None:
    """Return the loaded coordinator that owns ``device_id`` for a service call.

    Uses the config-entry-scoped device-registry helper instead of the deprecated
    ``DeviceEntry.config_entries`` multi-entry set.
    """
    if not device_id:
        _LOGGER.error('TplinkRouter Integration Exception - device was not found')
        return None

    _device, entry = device_registry.async_get_device_and_config_entry_for_domain(
        hass, device_id, domain=DOMAIN
    )
    if entry is None:
        _LOGGER.error('TplinkRouter Integration Exception - device was not found')
        return None

    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is None or not hasattr(coordinator.router, method_name):
        _LOGGER.error(
            'TplinkRouter Integration Exception - This device does not support %s',
            method_name,
        )
        return None
    # SMS send/read follow the same LTE probe as polling: a client may expose
    # get_sms while get_lte_status failed, and that router is not an SMS target.
    if method_name in ("get_sms", "send_sms") and getattr(coordinator, "lte_status", None) is None:
        _LOGGER.error(
            'TplinkRouter Integration Exception - This device does not support %s',
            method_name,
        )
        return None
    if method_name in ("add_ipv4_reservation", "delete_ipv4_reservation") and not getattr(
        coordinator, "support_dhcp_reservations", True
    ):
        _LOGGER.error(
            'TplinkRouter Integration Exception - This device does not support %s',
            method_name,
        )
        return None
    if method_name in ("block_device", "unblock_device") and getattr(
        coordinator, "blocked_devices", None
    ) is None:
        _LOGGER.error(
            'TplinkRouter Integration Exception - This device does not support %s',
            method_name,
        )
        return None
    return coordinator


def register_services(hass: HomeAssistant, coord: TPLinkRouterCoordinator) -> None:
    if hasattr(coord.router, "get_sms") and coord.lte_status is not None:
        async def get_sms_service(service: ServiceCall) -> dict[str, list[dict[str, object]]]:
            coordinator = get_coordinator_for_device(
                hass, service.data.get("device"), "get_sms"
            )
            # A response-only action must not report a successful empty inbox when
            # the selected router was never read.
            if coordinator is None:
                raise ServiceValidationError(
                    "The selected router is not available or does not support reading SMS"
                )
            messages = await coordinator.get_sms(service.data.get("unread_only", False))
            router_scope = coordinator.unique_id
            records = []
            for sms in messages:
                received_at = sms.received_at.isoformat()
                # Content fingerprint, not the library SMS.id: MR ids are the
                # current page position and change after the inbox shifts.
                # unread is omitted so marking a message read keeps the same id.
                identity = hashlib.sha256(
                    f"{router_scope}|{sms.sender}|{received_at}|{sms.content}".encode("utf-8")
                ).hexdigest()
                records.append(
                    {
                        "message_id": identity,
                        "sender": sms.sender,
                        "content": sms.content,
                        "received_at": received_at,
                        "unread": sms.unread,
                    }
                )
            return {"messages": records}

        if not hass.services.has_service(DOMAIN, "get_sms"):
            hass.services.async_register(
                DOMAIN,
                "get_sms",
                get_sms_service,
                schema=GET_SMS_SCHEMA,
                supports_response=SupportsResponse.ONLY,
            )

    if hasattr(coord.router, "send_sms") and coord.lte_status is not None:
        async def send_sms_service(service: ServiceCall) -> None:
            coordinator = get_coordinator_for_device(
                hass, service.data.get("device"), "send_sms"
            )
            if coordinator is None:
                return
            await coordinator.send_sms(
                service.data.get("number"),
                service.data.get("text"),
            )

        if not hass.services.has_service(DOMAIN, 'send_sms'):
            hass.services.async_register(DOMAIN, 'send_sms', send_sms_service)

    if coord.support_dhcp_reservations and hasattr(coord.router, "add_ipv4_reservation"):
        async def add_reservation_service(service: ServiceCall) -> None:
            coordinator = get_coordinator_for_device(
                hass, service.data.get("device"), "add_ipv4_reservation"
            )
            if coordinator is None:
                return
            await coordinator.add_ipv4_reservation(
                service.data["mac"],
                service.data["ip"],
                service.data.get("comment", ""),
                service.data.get("enable", True),
            )

        if not hass.services.has_service(DOMAIN, 'add_reservation'):
            hass.services.async_register(
                DOMAIN,
                'add_reservation',
                add_reservation_service,
                schema=ADD_RESERVATION_SCHEMA,
            )

    if coord.support_dhcp_reservations and hasattr(coord.router, "delete_ipv4_reservation"):
        async def delete_reservation_service(service: ServiceCall) -> None:
            coordinator = get_coordinator_for_device(
                hass, service.data.get("device"), "delete_ipv4_reservation"
            )
            if coordinator is None:
                return
            await coordinator.delete_ipv4_reservation(service.data["mac"])

        if not hass.services.has_service(DOMAIN, 'delete_reservation'):
            hass.services.async_register(
                DOMAIN,
                'delete_reservation',
                delete_reservation_service,
                schema=DELETE_RESERVATION_SCHEMA,
            )

    if coord.blocked_devices is not None:
        async def block_device_service(service: ServiceCall) -> None:
            coordinator = get_coordinator_for_device(
                hass, service.data.get("device"), "block_device"
            )
            if coordinator is None:
                return
            await coordinator.block_device(service.data["mac"], service.data.get("name", ""))

        async def unblock_device_service(service: ServiceCall) -> None:
            coordinator = get_coordinator_for_device(
                hass, service.data.get("device"), "unblock_device"
            )
            if coordinator is None:
                return
            await coordinator.unblock_device(service.data["mac"])

        if not hass.services.has_service(DOMAIN, 'block_device'):
            hass.services.async_register(
                DOMAIN, 'block_device', block_device_service, schema=BLOCK_DEVICE_SCHEMA
            )
        if not hass.services.has_service(DOMAIN, 'unblock_device'):
            hass.services.async_register(
                DOMAIN, 'unblock_device', unblock_device_service, schema=UNBLOCK_DEVICE_SCHEMA
            )


def _async_add_listeners(hass: HomeAssistant, coord: TPLinkRouterCoordinator) -> None:

    if not hasattr(coord.router, "get_sms") or coord.lte_status is None:
        return

    coord.async_add_listener(
        lambda: _fire_sms_event(hass, coord)
    )


def _fire_sms_event(hass: HomeAssistant, coord: TPLinkRouterCoordinator) -> None:
    if not coord.new_sms:
        return
    # Match the device id send_sms accepts, and scope the lookup: MAC identifiers
    # are unique only per config entry.
    mac = getattr(coord.status, "lan_macaddr", None)
    device_id = resolve_via_device_id(hass, coord.unique_id, mac)
    for sms in coord.new_sms:
        hass.bus.fire(
            EVENT_NEW_SMS,
            {
                'sender': sms.sender,
                'content': sms.content,
                'received_at': sms.received_at.isoformat(),
                'device_id': device_id,
                'config_entry_id': coord.unique_id,
            },
        )
    coord.new_sms = []
