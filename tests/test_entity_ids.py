"""Stable English object_ids and translation_key coverage (FR24 #265 pattern)."""

from types import SimpleNamespace
from unittest.mock import Mock

from homeassistant.helpers.entity import UNDEFINED

from custom_components.tplink_router.binary_sensor import TPLinkRouterPortConnectivitySensor
from custom_components.tplink_router.button import BUTTON_TYPES
from custom_components.tplink_router.cleanup_entities import (
    AUTOMATIC_CLEANUP_DESCRIPTION,
    CLEANUP_BUTTON_DESCRIPTION,
    CLEANUP_SENSOR_DESCRIPTIONS,
    REDISCOVERY_DESCRIPTION,
)
from custom_components.tplink_router.const import DOMAIN
from custom_components.tplink_router.entity_ids import (
    STABLE_ENTITY_OBJECT_IDS,
    stable_object_id,
)
from custom_components.tplink_router.sensor import (
    LTE_SENSOR_TYPES,
    MESH_NODE_SENSOR_TYPES,
    SENSOR_TYPES,
    SERVING_CELL_SENSOR_TYPES,
    VPN_SERVER_SENSOR_TYPES,
)
from custom_components.tplink_router.switch import (
    ACCESS_CONTROL_SWITCH_TYPES,
    DHCP_SERVER_SWITCH_TYPES,
    LED_SWITCH_TYPES,
    MLO_SWITCH_TYPES,
    STATUS_SWITCH_TYPES,
    VPN_CLIENT_SWITCH_TYPES,
    VPN_SERVER_SWITCH_TYPES,
    WAN_SWITCH_TYPES,
)
from custom_components.tplink_router.vpn_client import TPLinkVpnDeviceSwitch, TPLinkVpnServerSwitch


def _all_description_configs():
    return (
        *SENSOR_TYPES,
        *LTE_SENSOR_TYPES,
        *SERVING_CELL_SENSOR_TYPES,
        *VPN_SERVER_SENSOR_TYPES,
        *MESH_NODE_SENSOR_TYPES,
        *STATUS_SWITCH_TYPES,
        *MLO_SWITCH_TYPES,
        *VPN_SERVER_SWITCH_TYPES,
        *VPN_CLIENT_SWITCH_TYPES,
        *DHCP_SERVER_SWITCH_TYPES,
        *WAN_SWITCH_TYPES,
        *ACCESS_CONTROL_SWITCH_TYPES,
        *LED_SWITCH_TYPES,
    )


def test_every_description_has_translation_key_matching_key_and_no_name():
    for config in _all_description_configs():
        desc = config.description
        assert desc.translation_key == desc.key
        assert desc.name is UNDEFINED
        assert desc.translation_key in STABLE_ENTITY_OBJECT_IDS

    for description in BUTTON_TYPES:
        assert description.translation_key == description.key
        assert description.name is UNDEFINED
        assert description.translation_key in STABLE_ENTITY_OBJECT_IDS

    for description in (
        *CLEANUP_SENSOR_DESCRIPTIONS,
        CLEANUP_BUTTON_DESCRIPTION,
        REDISCOVERY_DESCRIPTION,
        AUTOMATIC_CLEANUP_DESCRIPTION,
    ):
        assert description.translation_key == description.key
        assert description.name is UNDEFINED
        assert description.translation_key in STABLE_ENTITY_OBJECT_IDS


def test_stable_object_id_formats_port_and_vpn_placeholders():
    assert stable_object_id("port_connectivity", port=3) == "Port 3 connectivity"
    assert stable_object_id("port_link_speed", port=2) == "Port 2 link speed"
    assert stable_object_id("vpn_server", name="Work") == "VPN Server Work"
    assert stable_object_id("vpn_device", name="Phone") == "VPN Routing Phone"
    assert stable_object_id("cpu_used") == "CPU used"


def test_port_connectivity_pins_english_object_id_and_placeholders():
    coordinator = Mock()
    coordinator.unique_id = "entry-1"
    coordinator.device_info = {"identifiers": {(DOMAIN, "aa:bb")}}
    entity = TPLinkRouterPortConnectivitySensor(coordinator, 4)
    assert entity.translation_key == "port_connectivity"
    assert entity.translation_placeholders == {"port": "4"}
    assert entity.suggested_object_id == "Port 4 connectivity"


def test_vpn_switches_use_placeholders_not_name_property():
    coordinator = Mock()
    coordinator.unique_id = "entry-1"
    coordinator.device_info = {"identifiers": {(DOMAIN, "aa:bb")}}
    coordinator.vpn_client_status = SimpleNamespace(servers=[], devices=[])

    server = SimpleNamespace(id=7, name="Office", active=True, protocol="openvpn", status="up")
    server_switch = TPLinkVpnServerSwitch(coordinator, server)
    assert server_switch.translation_key == "vpn_server"
    assert server_switch.translation_placeholders == {"name": "Office"}
    assert server_switch.suggested_object_id == "VPN Server Office"
    assert not hasattr(server_switch, "_attr_name")

    device = SimpleNamespace(macaddr="AA:BB:CC:DD:EE:FF", name="Laptop", enabled=False)
    device_switch = TPLinkVpnDeviceSwitch(coordinator, device)
    assert device_switch.translation_key == "vpn_device"
    assert device_switch.translation_placeholders == {"name": "Laptop"}
    assert device_switch.suggested_object_id == "VPN Routing Laptop"
