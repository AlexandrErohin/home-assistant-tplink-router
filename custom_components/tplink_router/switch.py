from __future__ import annotations
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from .const import DOMAIN, CONF_SUPPORT_TRACKER
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .coordinator import TPLinkRouterCoordinator
from tplinkrouterc6u import VPN, Connection
from . import access_control, vpn_client


@dataclass
class TPLinkRouterSwitchConfigBase:
    description: SwitchEntityDescription
    method: Callable[[TPLinkRouterCoordinator, bool], Any]
    property: str
    coordinator_key: str


@dataclass
class TPLinkRouterStatusSwitchConfig(TPLinkRouterSwitchConfigBase):
    coordinator_key: str = 'status'


@dataclass
class TPLinkRouterVPNServerSwitchConfig(TPLinkRouterSwitchConfigBase):
    coordinator_key: str = 'vpn_server_status'


@dataclass
class TPLinkRouterVPNClientSwitchConfig(TPLinkRouterSwitchConfigBase):
    coordinator_key: str = 'vpn_client_status'


@dataclass
class TPLinkRouterAccessControlSwitchConfig(TPLinkRouterSwitchConfigBase):
    coordinator_key: str = 'access_control'


@dataclass
class TPLinkRouterLedSwitchConfig(TPLinkRouterSwitchConfigBase):
    """LED is a scalar bool on the coordinator (like port_status), not a nested object."""

    coordinator_key: str = 'led_status'
    property: str = ''


STATUS_SWITCH_TYPES = (
    TPLinkRouterStatusSwitchConfig(
        property='guest_2g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.GUEST_2G, value),
        description=SwitchEntityDescription(
            key="wifi_guest_24g",
            translation_key="wifi_guest_24g",
            name="Guest WIFI 2.4G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='guest_5g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.GUEST_5G, value),
        description=SwitchEntityDescription(
            key="wifi_guest_5g",
            translation_key="wifi_guest_5g",
            name="Guest WIFI 5G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='guest_6g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.GUEST_6G, value),
        description=SwitchEntityDescription(
            key="wifi_guest_6g",
            translation_key="wifi_guest_6g",
            name="Guest WIFI 6G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='wifi_2g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.HOST_2G, value),
        description=SwitchEntityDescription(
            key="wifi_24g",
            translation_key="wifi_24g",
            name="WIFI 2.4G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='wifi_5g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.HOST_5G, value),
        description=SwitchEntityDescription(
            key="wifi_5g",
            translation_key="wifi_5g",
            name="WIFI 5G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='wifi_6g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.HOST_6G, value),
        description=SwitchEntityDescription(
            key="wifi_6g",
            translation_key="wifi_6g",
            name="WIFI 6G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='wifi_mlo_2g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.HOST_MLO_2G, value),
        description=SwitchEntityDescription(
            key="wifi_mlo_24g",
            translation_key="wifi_mlo_24g",
            name="WIFI MLO 2.4G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='iot_2g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.IOT_2G, value),
        description=SwitchEntityDescription(
            key="iot_24g",
            translation_key="iot_24g",
            name="IoT WIFI 2.4G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='iot_5g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.IOT_5G, value),
        description=SwitchEntityDescription(
            key="iot_5g",
            translation_key="iot_5g",
            name="IoT WIFI 5G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='iot_6g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.IOT_6G, value),
        description=SwitchEntityDescription(
            key="iot_6g",
            translation_key="iot_6g",
            name="IoT WIFI 6G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
)

# 5G/6G MLO — only created when get_status reported both fields (multi-band EX).
MLO_SWITCH_TYPES = (
    TPLinkRouterStatusSwitchConfig(
        property='wifi_mlo_5g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.HOST_MLO_5G, value),
        description=SwitchEntityDescription(
            key="wifi_mlo_5g",
            translation_key="wifi_mlo_5g",
            name="WIFI MLO 5G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterStatusSwitchConfig(
        property='wifi_mlo_6g_enable',
        method=lambda coordinator, value: coordinator.set_wifi(Connection.HOST_MLO_6G, value),
        description=SwitchEntityDescription(
            key="wifi_mlo_6g",
            translation_key="wifi_mlo_6g",
            name="WIFI MLO 6G",
            icon="mdi:wifi",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
)

VPN_SERVER_SWITCH_TYPES = (
    TPLinkRouterVPNServerSwitchConfig(
        property='openvpn_enable',
        method=lambda coordinator, value: coordinator.set_vpn_server(VPN.OPEN_VPN, value),
        description=SwitchEntityDescription(
            key="openvpn",
            translation_key="openvpn",
            name="VPN Server - OpenVPN",
            icon="mdi:vpn",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterVPNServerSwitchConfig(
        property='pptpvpn_enable',
        method=lambda coordinator, value: coordinator.set_vpn_server(VPN.PPTP_VPN, value),
        description=SwitchEntityDescription(
            key="pptpvpn",
            translation_key="pptpvpn",
            name="VPN Server - PPTP",
            icon="mdi:vpn",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
    TPLinkRouterVPNServerSwitchConfig(
        property='ipsecvpn_enable',
        method=lambda coordinator, value: coordinator.set_vpn_server(VPN.IPSEC, value),
        description=SwitchEntityDescription(
            key="ipsec",
            translation_key="ipsec",
            name="VPN Server - IPSec",
            icon="mdi:vpn",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
)

VPN_CLIENT_SWITCH_TYPES = (
    TPLinkRouterVPNClientSwitchConfig(
        property="enabled",
        method=lambda coordinator, value: coordinator.set_vpn_client(value),
        description=SwitchEntityDescription(
            key="vpn_client",
            translation_key="vpn_client",
            name="VPN Client",
            icon="mdi:vpn",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
)

DHCP_SERVER_SWITCH_TYPES = (
    TPLinkRouterStatusSwitchConfig(
        property='lan_ipv4_dhcp_enable',
        method=lambda coordinator, value: coordinator.set_ipv4_dhcps(value),
        description=SwitchEntityDescription(
            key="lan_ipv4_dhcp_enable",
            translation_key="lan_ipv4_dhcp_enable",
            name="LAN IPv4 DHCP Server",
            icon="mdi:server-network",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
)

WAN_SWITCH_TYPES = (
    TPLinkRouterStatusSwitchConfig(
        property='ewan_connected',
        method=lambda coordinator, value: coordinator.set_ewan_connect(value),
        description=SwitchEntityDescription(
            key="ewan_connect",
            translation_key="ewan_connect",
            name="E-WAN connect",
            icon="mdi:ethernet",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
)

ACCESS_CONTROL_SWITCH_TYPES = (
    TPLinkRouterAccessControlSwitchConfig(
        property='enable',
        method=lambda coordinator, value: coordinator.set_access_control(value),
        description=SwitchEntityDescription(
            key="access_control",
            translation_key="access_control",
            name="Access Control",
            icon="mdi:shield-lock",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
)

LED_SWITCH_TYPES = (
    TPLinkRouterLedSwitchConfig(
        method=lambda coordinator, value: coordinator.set_led(value),
        description=SwitchEntityDescription(
            key="led",
            translation_key="led",
            name="LED",
            icon="mdi:led-on",
            entity_category=EntityCategory.CONFIG,
        ),
    ),
)


def _status_switch_types(status) -> tuple[TPLinkRouterStatusSwitchConfig, ...]:
    """Return Wi‑Fi/IoT switches whose status property is reported (not None)."""
    return tuple(
        switch
        for switch in STATUS_SWITCH_TYPES
        if getattr(status, switch.property, None) is not None
    )


def _mlo_switch_types(status) -> tuple[TPLinkRouterStatusSwitchConfig, ...]:
    """Return MLO 5G/6G switches whose status property is reported (not None)."""
    return tuple(
        switch
        for switch in MLO_SWITCH_TYPES
        if getattr(status, switch.property, None) is not None
    )


async def async_setup_entry(
        hass: HomeAssistant,
        entry: ConfigEntry,
        async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]

    switches = []

    for switch in _status_switch_types(coordinator.status):
        switches.append(TPLinkRouterSwitch(coordinator, switch))

    for switch in _mlo_switch_types(coordinator.status):
        switches.append(TPLinkRouterSwitch(coordinator, switch))

    # Scan entity has has different turn_on/off logic from the rest of the switches
    switches.append(TPLinkRouterScanEntity(coordinator))

    if coordinator.vpn_server_status is not None:
        for switch in VPN_SERVER_SWITCH_TYPES:
            switches.append(TPLinkRouterSwitch(coordinator, switch))

    if coordinator.vpn_client_status is not None:
        for switch in VPN_CLIENT_SWITCH_TYPES:
            switches.append(TPLinkRouterSwitch(coordinator, switch))
        # Dynamically register VPN Client devices & servers available on the router
        vpn_client.setup_vpn_entities(coordinator, entry, async_add_entities)

    if hasattr(coordinator.router, "set_ipv4_dhcps"):
        for switch in DHCP_SERVER_SWITCH_TYPES:
            switches.append(TPLinkRouterSwitch(coordinator, switch))

    if (
        hasattr(coordinator.router, "set_ewan_connect")
        and coordinator.status.ewan_connected is not None
    ):
        for switch in WAN_SWITCH_TYPES:
            switches.append(TPLinkRouterSwitch(coordinator, switch))

    if coordinator.led_status is not None:
        for switch in LED_SWITCH_TYPES:
            switches.append(TPLinkRouterSwitch(coordinator, switch))

    if coordinator.access_control is not None and hasattr(coordinator.router, "set_access_control"):
        for switch in ACCESS_CONTROL_SWITCH_TYPES:
            switches.append(TPLinkRouterAccessControlSwitch(coordinator, switch))

    # Per-client "Blocked" switches belong on the client devices the trackers create.
    if coordinator.blocked_devices is not None and entry.data.get(CONF_SUPPORT_TRACKER, True):
        access_control.setup_blocked_device_entities(hass, coordinator, entry, async_add_entities)

    async_add_entities(switches, False)


class TPLinkRouterSwitch(
    CoordinatorEntity[TPLinkRouterCoordinator], SwitchEntity
):
    _attr_has_entity_name = True

    def __init__(
            self,
            coordinator: TPLinkRouterCoordinator,
            switch: TPLinkRouterSwitchConfigBase
    ) -> None:
        super().__init__(coordinator)

        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_{switch.description.key}"
        self.entity_description = switch.description
        self.switch = switch

    @property
    def coordinator_attr(self):
        """Получаем актуальный атрибут координатора."""
        return getattr(self.coordinator, self.switch.coordinator_key)

    @property
    def _value(self):
        """Nested field, or the coordinator_key value itself when property is empty (scalar)."""
        if self.switch.property:
            return getattr(self.coordinator_attr, self.switch.property)
        return self.coordinator_attr

    @property
    def is_on(self) -> bool:
        """Return true if switch is on."""
        return self._value

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self._value is not None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        await self.switch.method(self.coordinator, True)
        if self.switch.property:
            setattr(self.coordinator_attr, self.switch.property, True)
        else:
            setattr(self.coordinator, self.switch.coordinator_key, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self.switch.method(self.coordinator, False)
        if self.switch.property:
            setattr(self.coordinator_attr, self.switch.property, False)
        else:
            setattr(self.coordinator, self.switch.coordinator_key, False)
        self.async_write_ha_state()


class TPLinkRouterAccessControlSwitch(TPLinkRouterSwitch):
    """Access Control on/off. Its attributes list the blacklist, so a dashboard can show and
    unblock every blocked device, also those whose own Blocked switch is disabled."""

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "mode": getattr(self.coordinator.access_control, "mode", None),
            "blocked_devices": [
                {"name": device.hostname, "mac": device.macaddr}
                for device in self.coordinator.blocked_devices or []
            ],
        }


class TPLinkRouterScanEntity(
    CoordinatorEntity[TPLinkRouterCoordinator], SwitchEntity
):
    _attr_has_entity_name = True
    entity_description: SwitchEntityDescription

    def __init__(self, coordinator: TPLinkRouterCoordinator) -> None:
        super().__init__(coordinator)

        self._attr_device_info = coordinator.device_info
        self.entity_description = SwitchEntityDescription(
            key="scanning",
            translation_key="scanning",
            name="Router data fetching",
            icon="mdi:connection",
            entity_category=EntityCategory.CONFIG,
        )
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_{self.entity_description.key}"

    @property
    def is_on(self) -> bool:
        """Return true if switch is on."""
        return self.coordinator.scan_stopped_at is None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        self.coordinator.scan_stopped_at = None
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        self.coordinator.scan_stopped_at = datetime.now()
        self.async_write_ha_state()
