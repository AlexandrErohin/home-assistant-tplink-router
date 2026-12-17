from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, TypeAlias
from homeassistant.components.device_tracker import ScannerEntity
from homeassistant.components.device_tracker.const import SourceType
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .coordinator import TPLinkRouterCoordinator
from .wifi_password import band_channels
from .utils import (
    allowlist_macs,
    blocked_switch_allowed,
    mac_allowed,
    normalized_macs,
    prefer,
)
from .const import (
    DOMAIN,
    CONF_SUPPORT_TRACKER,
    CONF_TRACKER_AS_DEVICE,
    EVENT_NEW_DEVICE,
    EVENT_ONLINE,
    EVENT_OFFLINE,
)
from tplinkrouterc6u import Device, MeshNode

MAC_ADDR: TypeAlias = str

# Keeps mesh node unique_ids from colliding with client ones, which are the bare MAC.
MESH_ID_MARKER = "mesh_"

# ScannerEntity / BaseScannerEntity write these after RestoreEntity reloads the last
# state. Returning them from extra_state_attributes would override the live values
# (empty in_zones when offline) and make person treat the tracker as connected.
_SCANNER_MANAGED_ATTRIBUTES = frozenset({
    "in_zones",
    "source_type",
    "tracking_type",
})


def _restored_integration_attributes(restored: dict) -> dict:
    """Return restored attributes that belong to this integration, not HA's scanner."""
    return {
        key: value
        for key, value in restored.items()
        if key not in _SCANNER_MANAGED_ATTRIBUTES
    }


def resolve_via_device_id(
    hass: HomeAssistant | None, config_entry_id: str, mac: str | None
) -> str | None:
    """Return the device-registry id for a tplink_router device keyed by MAC.

    Home Assistant deprecated DeviceInfo.via_device=(domain, identifier) in favor of
    via_device_id (the registry id string). Look up by identifiers first, then by
    network MAC connection — the main router device uses both. Identifiers and
    connections are only unique per config entry, so the lookup is scoped to it.

    ``config_entry_id`` is the owning ConfigEntry.entry_id. Callers pass
    ``coordinator.unique_id``, which is set to that entry id at setup (not the
    config-flow unique id / LAN MAC).
    """
    if hass is None or not mac:
        return None
    try:
        registry = dr.async_get(hass)
    except Exception:
        return None
    device = registry.async_get_device_by_identifier((DOMAIN, mac), config_entry_id)
    if device is None:
        device = registry.async_get_device_by_connection(
            (CONNECTION_NETWORK_MAC, mac), config_entry_id
        )
    return device.id if device else None


def _mesh_nodes_parent_first(nodes: list) -> list:
    """Order mesh nodes so parents are registered before children in one add batch."""
    remaining = [node for node in nodes if getattr(node, "macaddr", None)]
    ordered: list = []
    seen: set[str] = set()

    for node in list(remaining):
        if getattr(node, "is_main_router", False):
            ordered.append(node)
            seen.add(node.macaddr)
            remaining.remove(node)

    progressed = True
    while remaining and progressed:
        progressed = False
        for node in list(remaining):
            parent = getattr(node, "parent_macaddr", None)
            if not parent or parent in seen:
                ordered.append(node)
                seen.add(node.macaddr)
                remaining.remove(node)
                progressed = True
    ordered.extend(remaining)
    return ordered


def _wifi_sensor_keys() -> tuple[str, ...]:
    """Wi-Fi client diagnostic keys, longest first so a suffix match is unambiguous."""
    from .sensor import WIFI_CLIENT_SENSOR_TYPES

    return tuple(sorted((item.key for item in WIFI_CLIENT_SENSOR_TYPES), key=len, reverse=True))


def _mac_before_wifi_key(rest: str, wifi_keys: tuple[str, ...]) -> str | None:
    for key in wifi_keys:
        suffix = f"_{key}"
        if len(rest) > len(suffix) and rest.endswith(suffix):
            return rest[: -len(suffix)]
    return None


def _entity_outside_allowlist(
        reg_entry,
        *,
        prefix: str,
        mesh_prefix: str,
        blocked_prefix: str,
        wifi_keys: tuple[str, ...],
        allowlist: set[str],
        blocked: set[str],
) -> bool:
    unique_id = reg_entry.unique_id or ""
    if reg_entry.domain == "device_tracker":
        if unique_id.startswith(mesh_prefix) or not unique_id.startswith(prefix):
            return False
        return not mac_allowed(allowlist, unique_id[len(prefix):])
    if reg_entry.domain == "switch":
        if not unique_id.startswith(blocked_prefix):
            return False
        mac = unique_id[len(blocked_prefix):]
        return not blocked_switch_allowed(allowlist, mac, blocked)
    if reg_entry.domain != "sensor" or not unique_id.startswith(prefix):
        return False
    mac = _mac_before_wifi_key(unique_id[len(prefix):], wifi_keys)
    return mac is not None and not mac_allowed(allowlist, mac)


def async_prune_unlisted_clients(
        hass: HomeAssistant,
        entry: ConfigEntry,
        coordinator: TPLinkRouterCoordinator,
) -> None:
    """Drop client trackers, Wi-Fi client sensors, and Blocked switches outside the allowlist.

    Called on the event loop before platforms restore entities. A device is removed
    when a removed entity belonged to it and no entity for this config entry remains,
    disabled entities included. Mesh nodes and the router stay in place.
    """
    allowlist = allowlist_macs(entry.data)
    if allowlist is None:
        return

    blocked = normalized_macs(getattr(coordinator, "blocked_devices", None))
    registry = entity_registry.async_get(hass)
    prefix = f"{entry.entry_id}_{DOMAIN}_"
    mesh_prefix = f"{prefix}{MESH_ID_MARKER}"
    blocked_prefix = f"{prefix}blocked_"
    wifi_keys = _wifi_sensor_keys()
    to_remove = [
        reg_entry
        for reg_entry in entity_registry.async_entries_for_config_entry(registry, entry.entry_id)
        if _entity_outside_allowlist(
            reg_entry,
            prefix=prefix,
            mesh_prefix=mesh_prefix,
            blocked_prefix=blocked_prefix,
            wifi_keys=wifi_keys,
            allowlist=allowlist,
            blocked=blocked,
        )
    ]

    touched: set[str] = set()
    for reg_entry in to_remove:
        if reg_entry.device_id:
            touched.add(reg_entry.device_id)
        registry.async_remove(reg_entry.entity_id)

    if not touched:
        return
    dev_reg = dr.async_get(hass)
    for device_id in touched:
        remaining = entity_registry.async_entries_for_device(
            registry, device_id, include_disabled_entities=True
        )
        if any(item.config_entry_id == entry.entry_id for item in remaining):
            continue
        # HA 2026.8+ gives this device to one config entry, so remove the device itself.
        dev_reg.async_remove_device(device_id)


def mark_offline_if_expired(tracker: "TPLinkTracker", now: datetime, timeout_seconds: int) -> bool:
    """Return True when a missing device should be marked offline after the grace period."""
    if timeout_seconds == 0:
        return True
    return now - tracker.last_seen >= timedelta(seconds=timeout_seconds)


async def async_setup_entry(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddEntitiesCallback,
) -> None:
    """Add entities from coordinator, otherwise restore."""
    if not entry.data.get(CONF_SUPPORT_TRACKER, True):
        return
    coordinator = hass.data[DOMAIN][entry.entry_id]
    as_device = entry.data.get(CONF_TRACKER_AS_DEVICE, False)
    registry = entity_registry.async_get(hass)
    tracked: dict[MAC_ADDR, TPLinkTracker] = {}
    tracked_nodes: dict[MAC_ADDR, TPLinkMeshTracker] = {}
    to_restore: list[TPLinkTracker | TPLinkMeshTracker] = []
    unique_id_prefix = f"{coordinator.unique_id}_{DOMAIN}_"
    mesh_unique_id_prefix = f"{coordinator.unique_id}_{DOMAIN}_{MESH_ID_MARKER}"
    client_allowlist = allowlist_macs(entry.data)

    @callback
    def coordinator_updated():
        """Update the status of the device."""
        update_items(
            coordinator, async_add_entities, tracked, as_device, allowlist_macs(entry.data)
        )
        update_mesh_items(coordinator, async_add_entities, tracked_nodes)

    entry.async_on_unload(coordinator.async_add_listener(coordinator_updated))
    coordinator_updated()
    for reg_entry in entity_registry.async_entries_for_config_entry(registry, entry.entry_id):
        if reg_entry.domain != "device_tracker":
            continue
        # Mesh unique_ids share the client prefix; restore them as mesh trackers,
        # not as clients whose MAC would be the marker plus the address.
        if reg_entry.unique_id.startswith(mesh_unique_id_prefix):
            mac = reg_entry.unique_id[len(mesh_unique_id_prefix):]
            if mac in tracked_nodes:
                continue
            tracked_nodes[mac] = TPLinkMeshTracker(coordinator, None, mac=mac)
            to_restore.append(tracked_nodes[mac])
            continue
        mac = reg_entry.unique_id[len(unique_id_prefix):]
        if mac in tracked or not mac_allowed(client_allowlist, mac):
            continue
        tracked[mac] = TPLinkTracker(coordinator, None, mac=mac, as_device=as_device)
        to_restore.append(tracked[mac])
    if to_restore:
        async_add_entities(to_restore)


@callback
def update_items(
        coordinator: TPLinkRouterCoordinator,
        async_add_entities: AddEntitiesCallback,
        tracked: dict[MAC_ADDR, TPLinkTracker],
        as_device: bool = False,
        allowed: set[str] | None = None,
) -> None:
    """Update tracked device state from the hub.

    When ``allowed`` is a set of normalized MACs, other clients stay untracked.
    """
    new_tracked: list[TPLinkTracker] = []
    active: list[MAC_ADDR] = []
    fire_event = tracked != {}
    now = datetime.now()
    timeout = coordinator.offline_timeout_seconds
    for device in coordinator.status.devices:
        if not mac_allowed(allowed, device.macaddr):
            continue
        active.append(device.macaddr)
        if device.macaddr not in tracked:
            tracked[device.macaddr] = TPLinkTracker(coordinator, device, as_device=as_device)
            new_tracked.append(tracked[device.macaddr])
            if fire_event:
                coordinator.hass.bus.fire(EVENT_NEW_DEVICE, tracked[device.macaddr].data)
        else:
            tracked[device.macaddr].device = device
            tracked[device.macaddr]._remember(device)
            tracked[device.macaddr]._maybe_rename_device()
            if fire_event and not tracked[device.macaddr].active and device.active:
                coordinator.hass.bus.fire(EVENT_ONLINE, tracked[device.macaddr].data)
            if fire_event and tracked[device.macaddr].active and not device.active:
                coordinator.hass.bus.fire(EVENT_OFFLINE, tracked[device.macaddr].data)
        tracked[device.macaddr].active = device.active
        tracked[device.macaddr].last_seen = now

    if new_tracked:
        async_add_entities(new_tracked)

    for mac in tracked:
        if mac not in active and tracked[mac].active and mark_offline_if_expired(tracked[mac], now, timeout):
            tracked[mac].active = False
            coordinator.hass.bus.fire(EVENT_OFFLINE, tracked[mac].data)


@callback
def update_mesh_items(
        coordinator: TPLinkRouterCoordinator,
        async_add_entities: AddEntitiesCallback,
        tracked: dict[MAC_ADDR, "TPLinkMeshTracker"],
) -> None:
    """Create or refresh one tracker per EasyMesh node reported by the main router."""
    new_tracked: list[TPLinkMeshTracker] = []
    seen: set[MAC_ADDR] = set()
    for node in _mesh_nodes_parent_first(list(coordinator.mesh_nodes or [])):
        mac = node.macaddr
        if not mac:
            continue
        seen.add(mac)
        if mac not in tracked:
            tracked[mac] = TPLinkMeshTracker(coordinator, node)
            new_tracked.append(tracked[mac])
        else:
            tracked[mac].node = node
            tracked[mac]._remember(node)

    if new_tracked:
        async_add_entities(new_tracked)

    # A node that drops out of the list is offline rather than gone, so the entity
    # stays and only its connected state changes.
    for mac, tracker in tracked.items():
        if mac not in seen:
            tracker.node = None
            if tracker._restored_attributes:
                remembered = dict(tracker._restored_attributes)
                remembered["status"] = "disconnected"
                tracker._restored_attributes = remembered


class TPLinkMeshTracker(CoordinatorEntity, RestoreEntity, ScannerEntity):
    """Representation of an EasyMesh node, the main router included."""

    def __init__(
            self,
            coordinator: TPLinkRouterCoordinator,
            node: MeshNode | None,
            mac: MAC_ADDR | None = None,
    ) -> None:
        """Initialize from a live MeshNode, or restore later from the last HA state."""
        self.node = node
        self._mac = mac or (node.macaddr if node else None)
        self._name = self._mac
        self._is_main_router = False
        self._model = None
        self._vendor = None
        self._parent_macaddr = None
        self._last_ip_address = ""
        self._restored_attributes: dict = {}
        if node:
            self._remember(node)
        super().__init__(coordinator)

    def _remember(self, node: MeshNode) -> None:
        """Keep the node identity so the device survives a node dropping out.

        A node that disappears from the list is offline, not gone: its entity and its
        device must keep their name, model, parent and attributes rather than
        reverting to a bare MAC address.
        """
        self._is_main_router = node.is_main_router
        if node.name or node.model:
            self._name = node.name or node.model
        if node.model:
            self._model = node.model
        if node.vendor:
            self._vendor = node.vendor
        if node.parent_macaddr:
            self._parent_macaddr = node.parent_macaddr
        self._last_ip_address = prefer(node.ipaddr, self._last_ip_address, "")
        self._restored_attributes = self._attrs_from_node(node)

    @staticmethod
    def _attrs_from_node(node: MeshNode) -> dict:
        """Build the attribute dict shared by live and offline (remembered) states."""
        attributes = {
            # device_type/device_model/connection_type follow the attribute names
            # ha-tplink-deco already uses, so dashboards written for one work for both.
            "device_type": node.device_type,
            "device_model": node.model,
            "connection_type": node.connect_type,
            "status": node.status,
            "role": node.role,
            "is_main_router": node.is_main_router,
        }
        if node.parent_macaddr is not None:
            attributes["parent_mac"] = node.parent_macaddr
        if node.client_num is not None:
            attributes["client_num"] = node.client_num
        if node.signal_level is not None:
            # Deliberately not exposed as 'signal': clients report dBm there, while a
            # node reports a 1 to 3 bar level. Sharing the key would put values with
            # different units in the same column.
            attributes["signal_level"] = node.signal_level
        if node.support_reboot is not None:
            attributes["support_reboot"] = node.support_reboot
        if node.location is not None:
            attributes["location"] = node.location
        if node.mesh_type is not None:
            attributes["mesh_type"] = node.mesh_type
        if node.vendor is not None:
            attributes["vendor"] = node.vendor
        return attributes

    @property
    def device_info(self) -> DeviceInfo:
        """One Home Assistant device per mesh node, satellites linked to their parent.

        The main router already has a device, created by the coordinator and keyed by
        the LAN MAC that the mesh list reports for it, so its tracker joins that device
        instead of adding a second one for the same hardware.

        Satellites get their own device and hang off the node they uplink through via
        via_device_id, which is what makes a multi hop mesh readable in the device page:
        a satellite whose parent is another satellite is nested under it, not under the
        main router.
        """
        if self._is_main_router:
            return self.coordinator.device_info

        optional: dict[str, Any] = {}
        if self._model:
            optional["model"] = self._model
        if self._vendor:
            optional["manufacturer"] = self._vendor
        via_id = resolve_via_device_id(
            self.hass, self.coordinator.unique_id, self._parent_macaddr
        )
        if via_id:
            optional["via_device_id"] = via_id
        return DeviceInfo(
            identifiers={(DOMAIN, self._mac)},
            # Match coordinator / client trackers: use the library MAC string as-is
            # (EUI48 hyphen form), not format_mac().
            connections={(CONNECTION_NETWORK_MAC, self._mac)},
            name=self._name,
            **optional,
        )

    @property
    def is_connected(self) -> bool:
        """Return true while the main router still reports the node as connected."""
        return self.node is not None and self.node.status == "connected"

    @property
    def source_type(self) -> str:
        return SourceType.ROUTER

    @property
    def name(self) -> str:
        return self._name

    @property
    def hostname(self) -> str:
        return self._name

    @property
    def mac_address(self) -> MAC_ADDR:
        return self._mac

    @property
    def ip_address(self) -> str:
        if self.node is not None:
            return prefer(self.node.ipaddr, self._last_ip_address, "")
        return self._last_ip_address or ""

    @property
    def unique_id(self) -> str:
        return f"{self.coordinator.unique_id}_{DOMAIN}_{MESH_ID_MARKER}{self._mac}"

    @property
    def icon(self) -> str:
        if not self.is_connected:
            return "mdi:router-network-wireless"
        return "mdi:router-wireless" if self.node.is_main_router else "mdi:access-point-network"

    @property
    def extra_state_attributes(self) -> dict:
        if self.node is not None:
            return self._attrs_from_node(self.node)
        return _restored_integration_attributes(self._restored_attributes)

    @property
    def entity_registry_enabled_default(self) -> bool:
        return True

    async def async_added_to_hass(self) -> None:
        """Restore name/model/parent/attrs when the entity was revived from the registry."""
        await super().async_added_to_hass()
        if self.node is not None:
            return
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        attrs = dict(last_state.attributes)
        self._restored_attributes = attrs
        if last_state.name:
            self._name = last_state.name
        if attrs.get("device_model"):
            self._model = attrs["device_model"]
        if attrs.get("vendor"):
            self._vendor = attrs["vendor"]
        if attrs.get("parent_mac"):
            self._parent_macaddr = attrs["parent_mac"]
        if "is_main_router" in attrs:
            self._is_main_router = bool(attrs["is_main_router"])
        ip_address = attrs.get("ip") or attrs.get("ip_address")
        if ip_address and str(ip_address) != "0.0.0.0":
            self._last_ip_address = str(ip_address)


class TPLinkTracker(CoordinatorEntity, RestoreEntity, ScannerEntity):
    """Representation of network device."""

    # Tracker is the main feature of the client device: name lives on the device.
    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
            self,
            coordinator: TPLinkRouterCoordinator,
            data: Device | None,
            mac: MAC_ADDR | None = None,
            as_device: bool = False,
    ) -> None:
        """Initialize the device (tracked by the router or restored from Home Assistant)."""
        self.device = data
        self._mac = mac or (data.macaddr if data else None)
        self.active = data.active if data else False
        # When True, nest the client device under the router via via_device_id.
        # Device info with the MAC connection is always provided (HA 2026.11+).
        self._as_device = as_device
        self._restored_attributes: dict[str, str] = {}
        self._last_hostname = ""
        self._last_ip_address = ""
        self.last_seen = datetime.now()
        if data:
            self._remember(data)
        super().__init__(coordinator)

    def _remember(self, data: Device) -> None:
        """Remember the last meaningful hostname/IP so events never fire blank."""
        if data.hostname:
            self._last_hostname = data.hostname
        if data.ipaddr and str(data.ipaddr) != "0.0.0.0":
            self._last_ip_address = str(data.ipaddr)

    def _existing_registry_devices(self) -> list:
        """Return devices already registered for this client's MAC on this entry."""
        if self.hass is None or not self._mac:
            return []
        try:
            registry = dr.async_get(self.hass)
            return list(
                registry.async_get_devices(
                    connections={(CONNECTION_NETWORK_MAC, self._mac)},
                    config_entry_id=self.coordinator.unique_id,
                )
            )
        except Exception:
            return []

    def _device_name_for_info(self) -> str | None:
        """Name for DeviceInfo without overwriting an existing registry name with a MAC.

        Hostname is often unknown for restored offline clients until
        async_added_to_hass runs, which is after the device is created. Prefer the
        hostname, then the existing device name; only fall back to the MAC for a
        brand-new device.
        """
        if hostname := self.hostname:
            return hostname
        existing = self._existing_registry_devices()
        if existing:
            return existing[0].name
        return self._mac

    def _maybe_rename_device(self) -> None:
        """Keep the device name in sync when the router reports a hostname."""
        name = self.hostname
        if not name or self.hass is None:
            return
        device_entry = self.device_entry
        if device_entry is None or device_entry.name == name:
            return
        dr.async_get(self.hass).async_update_device(device_entry.id, name=name)

    @property
    def is_connected(self) -> bool:
        """Return true if the client is connected to the network."""
        return self.active

    @property
    def source_type(self) -> str:
        """Return the source type of the client."""
        return SourceType.ROUTER

    @property
    def hostname(self) -> str:
        """Return the hostname of the client."""
        if self.device is not None:
            return (
                self.device.hostname
                or self._last_hostname
                or self._restored_attributes.get("hostname")
                or ""
            )
        return self._restored_attributes.get("hostname") or self._last_hostname or ""

    @property
    def mac_address(self) -> MAC_ADDR:
        """Return the mac address of the client."""
        return self._mac

    @property
    def ip_address(self) -> str:
        """Return the ip address of the client."""
        restored_ip = self._restored_attributes.get("ip_address") or ""
        if self.device is not None:
            return prefer(
                self.device.ipaddr,
                self._last_ip_address or restored_ip,
                "",
            )
        return restored_ip or self._last_ip_address or ""

    @property
    def unique_id(self) -> str:
        """Return an unique identifier for this device."""
        return f"{self.coordinator.unique_id}_{DOMAIN}_{self.mac_address}"

    @property
    def device_info(self) -> DeviceInfo:
        """Return a device for the tracked client (MAC connection).

        Always set so the tracker joins/merges by MAC with devices from other
        integrations and avoids the ScannerEntity default deprecated in HA
        2027.11. CONF_TRACKER_AS_DEVICE only nests the client under the router
        via via_device_id.
        """
        optional: dict[str, Any] = {}
        if (name := self._device_name_for_info()) is not None:
            optional["name"] = name
        if self._as_device:
            via_id = resolve_via_device_id(
                self.hass,
                self.coordinator.unique_id,
                self.coordinator.status.lan_macaddr,
            )
            if via_id:
                optional["via_device_id"] = via_id
        return DeviceInfo(connections={(CONNECTION_NETWORK_MAC, self._mac)}, **optional)

    @property
    def icon(self) -> str:
        """Return device icon."""
        return "mdi:lan-connect" if self.is_connected else "mdi:lan-disconnect"

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        if self.device is None:
            return _restored_integration_attributes(self._restored_attributes)
        attributes = {
            'connection': self.device.type.get_type(),
            'band': self.device.type.get_band(),
            'packets_sent': self.device.packets_sent,
            'packets_received': self.device.packets_received
        }
        if self.device.down_speed is not None or self.device.up_speed is not None:
            attributes['up_speed'] = self.device.up_speed
            attributes['down_speed'] = self.device.down_speed
        if self.device.tx_rate is not None or self.device.rx_rate is not None:
            attributes['tx_rate'] = self.device.tx_rate
            attributes['rx_rate'] = self.device.rx_rate
        if self.device.online_time is not None:
            attributes['online_time'] = self.device.online_time
        if self.device.traffic_usage is not None:
            attributes['traffic_usage'] = self.device.traffic_usage
        if self.device.signal is not None:
            attributes['signal'] = self.device.signal
        if self.device.ap_name is not None:
            attributes['ap_name'] = self.device.ap_name
        channel = self._radio_channel()
        if channel is not None:
            attributes['channel'] = channel
        return attributes

    def _radio_channel(self) -> int | None:
        """Channel of the router radio this Wi-Fi client is on, if fixed.

        Mesh satellites are skipped only when EasyMesh client collection has
        filled ``ap_name`` and that name does not start with ``*`` (the marker
        some firmwares put on the main node). Without that option ``ap_name``
        stays unset, so clients on a satellite can still show the main
        router's channel.
        """
        band = self.device.type.get_band()
        if band not in ("2G", "5G", "6G"):
            return None
        ap_name = self.device.ap_name
        if ap_name is not None and not str(ap_name).startswith("*"):
            return None
        networks = getattr(self.coordinator, "wifi_passwords", None)
        return band_channels(networks).get(band)

    @property
    def data(self) -> dict[str, str]:
        return dict(self.extra_state_attributes.items() | {
            'hostname': self.hostname,
            'ip_address': self.ip_address,
            'mac_address': self.mac_address,
        }.items())

    @property
    def entity_registry_enabled_default(self) -> bool:
        return True

    async def async_added_to_hass(self) -> None:
        """Restore entity attributes if not already updated."""
        await super().async_added_to_hass()
        if self.device is not None:
            self._maybe_rename_device()
            return
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        self._restored_attributes = dict(last_state.attributes)
        hostname = self._restored_attributes.get("hostname")
        if hostname:
            self._last_hostname = hostname
        ip_address = self._restored_attributes.get("ip_address")
        if ip_address and str(ip_address) != "0.0.0.0":
            self._last_ip_address = str(ip_address)
        self._maybe_rename_device()
