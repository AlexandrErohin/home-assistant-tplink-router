from dataclasses import dataclass
from collections.abc import Callable
from functools import partial
from operator import attrgetter
from typing import Any
from datetime import datetime
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorStateClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
    UnitOfFrequency,
    UnitOfTime,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
import homeassistant.util.dt as dt_util
from .const import DOMAIN, CONF_SUPPORT_TRACKER
from .utils import allowlist_macs, mac_allowed
from .coordinator import TPLinkRouterCoordinator
from .cleanup_discovery import client_discovery_allowed
from .cleanup_entities import CLEANUP_SENSOR_DESCRIPTIONS, CleanupDiagnosticSensor
from .cleanup_platforms import register_client_cache
from .entity_ids import TPLinkStableObjectIdMixin, stable_object_id
from .port import find_port_status, update_port_items
from .mesh import find_mesh_node, mesh_device_info, update_mesh_sensor_items
from .wifi_password import (
    WIFI_NETWORK_BY_KEY,
    WifiChangeStore,
    band_channels,
    password_fingerprint,
    wifi_qr,
)
from tplinkrouterc6u import (
    Status,
    LTEStatus,
    VPNStatus,
    ServingCell,
    RepeaterStatus,
    Device,
    MeshNode,
)


@dataclass
class TPLinkRouterSensorConfigBase[T]:
    description: SensorEntityDescription
    value: Callable[[T], Any]
    sensor_type: str


@dataclass
class TPLinkRouterSensorConfig(TPLinkRouterSensorConfigBase[Status]):
    sensor_type: str = "status"


@dataclass
class TPLinkRouterLTESensorConfig(TPLinkRouterSensorConfigBase[LTEStatus]):
    sensor_type: str = "lte_status"


@dataclass
class TPLinkRouterVPNServerSensorConfig(TPLinkRouterSensorConfigBase[VPNStatus]):
    sensor_type: str = "vpn_server_status"


@dataclass
class TPLinkRouterServingCellSensorConfig(TPLinkRouterSensorConfigBase[list[ServingCell]]):
    sensor_type: str = "serving_cells"


@dataclass
class TPLinkRouterMeshNodeSensorConfig(TPLinkRouterSensorConfigBase[MeshNode]):
    sensor_type: str = "mesh_node"


_NT_NR = 8
_NT_LTE_PLUS = 7
_NT_LTE = 3


def _sc(cells, nt):
    if not cells:
        return None
    return next((c for c in cells if c.network_type == nt), None)


def _scf(cells, nt, field):
    c = _sc(cells, nt)
    if c is None:
        return None
    # Older tplinkrouterc6u ServingCell objects omit pci and cell_id.
    return getattr(c, field, None)


def _active_bands(cells):
    if not cells:
        return None
    prefix = {_NT_LTE: 'B', _NT_LTE_PLUS: 'B', _NT_NR: 'N'}
    parts = [f"{prefix[nt]}{_sc(cells, nt).band}"
             for nt in (_NT_LTE, _NT_LTE_PLUS, _NT_NR) if _sc(cells, nt)]
    return '+'.join(parts) if parts else None


SENSOR_TYPES = (
    TPLinkRouterSensorConfig(
        value=lambda status: status.guest_clients_total,
        description=SensorEntityDescription(
            key="guest_wifi_clients_total",
            translation_key="guest_wifi_clients_total",
            icon="mdi:account-multiple",
            state_class=SensorStateClass.TOTAL,
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.wifi_clients_total,
        description=SensorEntityDescription(
            key="wifi_clients_total",
            translation_key="wifi_clients_total",
            icon="mdi:account-multiple",
            state_class=SensorStateClass.TOTAL,
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.wired_total,
        description=SensorEntityDescription(
            key="wired_clients_total",
            translation_key="wired_clients_total",
            icon="mdi:account-multiple",
            state_class=SensorStateClass.TOTAL,
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.iot_clients_total,
        description=SensorEntityDescription(
            key="iot_clients_total",
            translation_key="iot_clients_total",
            icon="mdi:account-multiple",
            state_class=SensorStateClass.TOTAL,
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.clients_total,
        description=SensorEntityDescription(
            key="clients_total",
            translation_key="clients_total",
            icon="mdi:account-multiple",
            state_class=SensorStateClass.TOTAL,
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: (
            (status.cpu_usage * 100) if status.cpu_usage is not None else None
        ),
        description=SensorEntityDescription(
            key="cpu_used",
            translation_key="cpu_used",
            icon="mdi:cpu-64-bit",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=PERCENTAGE,
            suggested_display_precision=1,
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: (
            (status.mem_usage * 100) if status.mem_usage is not None else None
        ),
        description=SensorEntityDescription(
            key="memory_used",
            translation_key="memory_used",
            icon="mdi:memory",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=PERCENTAGE,
            suggested_display_precision=1,
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.conn_type,
        description=SensorEntityDescription(
            key="conn_type",
            translation_key="conn_type",
            icon="mdi:wan",
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.wan_ipv4_uptime,
        description=SensorEntityDescription(
            key="wan_ipv4_uptime",
            translation_key="wan_ipv4_uptime",
            device_class=SensorDeviceClass.DURATION,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTime.SECONDS,
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.wan_ipv4_addr,
        description=SensorEntityDescription(
            key="wan_ipv4_addr",
            translation_key="wan_ipv4_addr",
            icon="mdi:wan",
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.lan_ipv4_addr,
        description=SensorEntityDescription(
            key="lan_ipv4_addr",
            translation_key="lan_ipv4_addr",
            icon="mdi:lan",
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.wan_ipv6_enabled,
        description=SensorEntityDescription(
            key="wan_ipv6_enabled",
            translation_key="wan_ipv6_enabled",
            icon="mdi:wan",
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.wan_ipv6_addr,
        description=SensorEntityDescription(
            key="wan_ipv6_addr",
            translation_key="wan_ipv6_addr",
            icon="mdi:wan",
        ),
    ),
    TPLinkRouterSensorConfig(
        value=lambda status: status.internet_status,
        description=SensorEntityDescription(
            key="internet_status",
            translation_key="internet_status",
            icon="mdi:web",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
)

LTE_SENSOR_TYPES = (
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.enable,
        description=SensorEntityDescription(
            key="lte_enabled",
            translation_key="lte_enabled",
            icon="mdi:sim-outline",
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.connect_status,
        description=SensorEntityDescription(
            key="lte_connect_status",
            translation_key="lte_connect_status",
            icon="mdi:sim-outline",
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.network_type,
        description=SensorEntityDescription(
            key="lte_network_type",
            translation_key="lte_network_type",
            icon="mdi:sim-outline",
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.network_type_info,
        description=SensorEntityDescription(
            key="lte_network_type_info",
            translation_key="lte_network_type_info",
            icon="mdi:sim-outline",
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.sim_status,
        description=SensorEntityDescription(
            key="lte_sim_status",
            translation_key="lte_sim_status",
            icon="mdi:sim-outline",
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.sim_status_info,
        description=SensorEntityDescription(
            key="lte_sim_status_info",
            translation_key="lte_sim_status_info",
            icon="mdi:sim-outline",
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.total_statistics,
        description=SensorEntityDescription(
            key="lte_total_statistics",
            translation_key="lte_total_statistics",
            icon="mdi:sim-outline",
            state_class=SensorStateClass.TOTAL,
            native_unit_of_measurement=UnitOfInformation.BYTES,
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.cur_rx_speed,
        description=SensorEntityDescription(
            key="lte_cur_rx_speed",
            translation_key="lte_cur_rx_speed",
            icon="mdi:sim-outline",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.cur_tx_speed,
        description=SensorEntityDescription(
            key="lte_cur_tx_speed",
            translation_key="lte_cur_tx_speed",
            icon="mdi:sim-outline",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.sms_unread_count,
        description=SensorEntityDescription(
            key="lte_sms_unread_count",
            translation_key="lte_sms_unread_count",
            icon="mdi:sim-outline",
            state_class=SensorStateClass.TOTAL,
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: (
            status.sig_level * 25 if status.sig_level is not None else None
        ),
        description=SensorEntityDescription(
            key="lte_sig_level",
            translation_key="lte_sig_level",
            icon="mdi:sim-outline",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=PERCENTAGE,
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.rsrp,
        description=SensorEntityDescription(
            key="lte_rsrp",
            translation_key="lte_rsrp",
            icon="mdi:sim-outline",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.rsrq,
        description=SensorEntityDescription(
            key="lte_rsrq",
            translation_key="lte_rsrq",
            icon="mdi:sim-outline",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS,
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: 0.1 * status.snr if status.snr is not None else None,
        description=SensorEntityDescription(
            key="lte_snr",
            translation_key="lte_snr",
            icon="mdi:sim-outline",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS,
        ),
    ),
    TPLinkRouterLTESensorConfig(
        value=lambda status: status.isp_name,
        description=SensorEntityDescription(
            key="lte_isp_name",
            translation_key="lte_isp_name",
            icon="mdi:sim-outline",
        ),
    ),
)

SERVING_CELL_SENSOR_TYPES = (
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _active_bands(cells),
        description=SensorEntityDescription(
            key="cell_active_bands",
            translation_key="cell_active_bands",
            icon="mdi:antenna",
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'band'),
        description=SensorEntityDescription(
            key="cell_nr_band",
            translation_key="cell_nr_band",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'arfcn'),
        description=SensorEntityDescription(
            key="cell_nr_arfcn",
            translation_key="cell_nr_arfcn",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'downlink_bandwidth'),
        description=SensorEntityDescription(
            key="cell_nr_dl_bandwidth",
            translation_key="cell_nr_dl_bandwidth",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'downlink_frequency'),
        description=SensorEntityDescription(
            key="cell_nr_dl_freq",
            translation_key="cell_nr_dl_freq",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'downlink_modulation'),
        description=SensorEntityDescription(
            key="cell_nr_dl_mod",
            translation_key="cell_nr_dl_mod",
            icon="mdi:sine-wave",
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'uplink_modulation'),
        description=SensorEntityDescription(
            key="cell_nr_ul_mod",
            translation_key="cell_nr_ul_mod",
            icon="mdi:sine-wave",
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'cqi'),
        description=SensorEntityDescription(
            key="cell_nr_cqi",
            translation_key="cell_nr_cqi",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'ri'),
        description=SensorEntityDescription(
            key="cell_nr_ri",
            translation_key="cell_nr_ri",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'resource_blocks'),
        description=SensorEntityDescription(
            key="cell_nr_num_rbs",
            translation_key="cell_nr_num_rbs",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'pci'),
        description=SensorEntityDescription(
            key="cell_nr_pci",
            translation_key="cell_nr_pci",
            icon="mdi:antenna",
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_NR, 'cell_id'),
        description=SensorEntityDescription(
            key="cell_nr_cell_id",
            translation_key="cell_nr_cell_id",
            icon="mdi:antenna",
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE, 'band'),
        description=SensorEntityDescription(
            key="cell_lte_anchor_band",
            translation_key="cell_lte_anchor_band",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE, 'arfcn'),
        description=SensorEntityDescription(
            key="cell_lte_anchor_arfcn",
            translation_key="cell_lte_anchor_arfcn",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE, 'downlink_bandwidth'),
        description=SensorEntityDescription(
            key="cell_lte_anchor_dl_bandwidth",
            translation_key="cell_lte_anchor_dl_bandwidth",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE, 'downlink_frequency'),
        description=SensorEntityDescription(
            key="cell_lte_anchor_dl_freq",
            translation_key="cell_lte_anchor_dl_freq",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE, 'rsrp'),
        description=SensorEntityDescription(
            key="cell_lte_anchor_rsrp",
            translation_key="cell_lte_anchor_rsrp",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE, 'rsrq'),
        description=SensorEntityDescription(
            key="cell_lte_anchor_rsrq",
            translation_key="cell_lte_anchor_rsrq",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE, 'pci'),
        description=SensorEntityDescription(
            key="cell_lte_anchor_pci",
            translation_key="cell_lte_anchor_pci",
            icon="mdi:antenna",
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE, 'cell_id'),
        description=SensorEntityDescription(
            key="cell_lte_anchor_cell_id",
            translation_key="cell_lte_anchor_cell_id",
            icon="mdi:antenna",
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE_PLUS, 'band'),
        description=SensorEntityDescription(
            key="cell_lte_ca_band",
            translation_key="cell_lte_ca_band",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE_PLUS, 'arfcn'),
        description=SensorEntityDescription(
            key="cell_lte_ca_arfcn",
            translation_key="cell_lte_ca_arfcn",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE_PLUS, 'downlink_bandwidth'),
        description=SensorEntityDescription(
            key="cell_lte_ca_dl_bandwidth",
            translation_key="cell_lte_ca_dl_bandwidth",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE_PLUS, 'downlink_frequency'),
        description=SensorEntityDescription(
            key="cell_lte_ca_dl_freq",
            translation_key="cell_lte_ca_dl_freq",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfFrequency.MEGAHERTZ,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE_PLUS, 'rsrp'),
        description=SensorEntityDescription(
            key="cell_lte_ca_rsrp",
            translation_key="cell_lte_ca_rsrp",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        ),
    ),
    TPLinkRouterServingCellSensorConfig(
        value=lambda cells: _scf(cells, _NT_LTE_PLUS, 'rsrq'),
        description=SensorEntityDescription(
            key="cell_lte_ca_rsrq",
            translation_key="cell_lte_ca_rsrq",
            icon="mdi:antenna",
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS,
        ),
    ),
)

VPN_SERVER_SENSOR_TYPES = (
    TPLinkRouterVPNServerSensorConfig(
        value=lambda status: status.openvpn_clients_total,
        description=SensorEntityDescription(
            key="openvpn_clients_total",
            translation_key="openvpn_clients_total",
            icon="mdi:account-multiple",
            state_class=SensorStateClass.TOTAL,
        ),
    ),
    TPLinkRouterVPNServerSensorConfig(
        value=lambda status: status.pptpvpn_clients_total,
        description=SensorEntityDescription(
            key="pptpvpn_clients_total",
            translation_key="pptpvpn_clients_total",
            icon="mdi:account-multiple",
            state_class=SensorStateClass.TOTAL,
        ),
    ),
)

# Backhaul metrics describe a unit's uplink to the mesh, so they are None on the
# master (no uplink). Entities are created only once a node reports a value, so
# EasyMesh nodes and the main router get no always-unknown sensors. internet_status
# can be present on the master as well and is created when reported.
MESH_NODE_SENSOR_TYPES = (
    TPLinkRouterMeshNodeSensorConfig(
        value=lambda node: node.signal_2g,
        description=SensorEntityDescription(
            key="mesh_signal_2g",
            translation_key="mesh_signal_2g",
            device_class=SensorDeviceClass.SIGNAL_STRENGTH,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    TPLinkRouterMeshNodeSensorConfig(
        value=lambda node: node.signal_5g,
        description=SensorEntityDescription(
            key="mesh_signal_5g",
            translation_key="mesh_signal_5g",
            device_class=SensorDeviceClass.SIGNAL_STRENGTH,
            native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    TPLinkRouterMeshNodeSensorConfig(
        value=lambda node: node.rx_rate_2g,
        description=SensorEntityDescription(
            key="mesh_rx_rate_2g",
            translation_key="mesh_rx_rate_2g",
            device_class=SensorDeviceClass.DATA_RATE,
            native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    TPLinkRouterMeshNodeSensorConfig(
        value=lambda node: node.tx_rate_2g,
        description=SensorEntityDescription(
            key="mesh_tx_rate_2g",
            translation_key="mesh_tx_rate_2g",
            device_class=SensorDeviceClass.DATA_RATE,
            native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    TPLinkRouterMeshNodeSensorConfig(
        value=lambda node: node.rx_rate_5g,
        description=SensorEntityDescription(
            key="mesh_rx_rate_5g",
            translation_key="mesh_rx_rate_5g",
            device_class=SensorDeviceClass.DATA_RATE,
            native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    TPLinkRouterMeshNodeSensorConfig(
        value=lambda node: node.tx_rate_5g,
        description=SensorEntityDescription(
            key="mesh_tx_rate_5g",
            translation_key="mesh_tx_rate_5g",
            device_class=SensorDeviceClass.DATA_RATE,
            native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    TPLinkRouterMeshNodeSensorConfig(
        value=lambda node: node.internet_status,
        description=SensorEntityDescription(
            key="mesh_internet_status",
            translation_key="mesh_internet_status",
            icon="mdi:web",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
    # client_num is optional: Deco and some controllers omit it. The mesh helper
    # creates this sensor only after the node reports a count, and 0 is a valid
    # count. The value is already in get_mesh_nodes(), so this adds no extra poll.
    TPLinkRouterMeshNodeSensorConfig(
        value=lambda node: node.client_num,
        description=SensorEntityDescription(
            key="mesh_client_num",
            translation_key="mesh_client_num",
            icon="mdi:account-multiple",
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
    ),
)


# repeater_* keys stay separate from mesh_* so extender uplink is not mixed with EasyMesh backhaul.
REPEATER_SENSOR_TYPES = (
    *(
        TPLinkRouterSensorConfigBase[RepeaterStatus](
            sensor_type="repeater_status",
            value=attrgetter(f"{direction}_rate_{band}"),
            description=SensorEntityDescription(
                key=f"repeater_{band}_{direction}_rate",
                translation_key=f"repeater_{band}_{direction}_rate",
                device_class=SensorDeviceClass.DATA_RATE,
                native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
                state_class=SensorStateClass.MEASUREMENT,
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
        )
        for band in ("2g", "5g")
        for direction in ("rx", "tx")
    ),
    *(
        TPLinkRouterSensorConfigBase[RepeaterStatus](
            sensor_type="repeater_status",
            value=attrgetter(f"rssi_{band}"),
            description=SensorEntityDescription(
                key=f"repeater_{band}_rssi",
                translation_key=f"repeater_{band}_rssi",
                device_class=SensorDeviceClass.SIGNAL_STRENGTH,
                native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
                state_class=SensorStateClass.MEASUREMENT,
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
        )
        for band in ("2g", "5g")
    ),
)

# Created from fields status.devices reports, not from a router model name.
WIFI_CLIENT_SENSOR_TYPES = (
    SensorEntityDescription(
        key="band",
        translation_key="wifi_client_band",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    *(
        SensorEntityDescription(
            key=f"{direction}_rate",
            translation_key=f"wifi_client_{direction}_rate",
            device_class=SensorDeviceClass.DATA_RATE,
            native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
        )
        for direction in ("rx", "tx")
    ),
    SensorEntityDescription(
        key="signal",
        translation_key="wifi_client_signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    *(
        SensorEntityDescription(
            key=f"packets_{direction}",
            translation_key=f"wifi_client_packets_{direction}",
            state_class=SensorStateClass.TOTAL_INCREASING,
            entity_category=EntityCategory.DIAGNOSTIC,
        )
        for direction in ("sent", "received")
    ),
    SensorEntityDescription(
        key="online_time",
        translation_key="wifi_client_online_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

_WIFI_CLIENT_DIAG_ATTRS = (
    "signal",
    "rx_rate",
    "tx_rate",
    "packets_sent",
    "packets_received",
    "online_time",
)


@callback
def _update_repeater_sensors(
    coordinator: TPLinkRouterCoordinator, async_add_entities: AddEntitiesCallback, tracked: set[str]
) -> None:
    status = coordinator.repeater_status
    if status is None:
        return
    new_entities = []
    for config in REPEATER_SENSOR_TYPES:
        key = config.description.key
        if key not in tracked and config.value(status) is not None:
            tracked.add(key)
            new_entities.append(TPLinkRouterRepeaterSensor(coordinator, config))
    if new_entities:
        async_add_entities(new_entities)


def _wifi_clients(coordinator: TPLinkRouterCoordinator) -> list[Device]:
    """Wired and inactive clients have no radio band, so they have no link diagnostics."""
    return [
        client
        for client in coordinator.status.devices
        if client.macaddr
        and client.active is not False
        and client.type.get_band() is not None
    ]


def _wifi_client_value(client: Device, key: str) -> int | float | str | None:
    if key == "band":
        return client.type.get_band()
    value = getattr(client, key, None)
    if key in ("rx_rate", "tx_rate"):
        # The library reports kbit/s; the router and RE web UIs show Mbit/s.
        return round(value / 1000, 3) if value is not None and value >= 0 else None
    return value


def _has_wifi_client_diagnostics(coordinator: TPLinkRouterCoordinator) -> bool:
    """Gate on reported fields so any model that fills them gets the sensors."""
    for client in _wifi_clients(coordinator):
        if any(getattr(client, attr, None) is not None for attr in _WIFI_CLIENT_DIAG_ATTRS):
            return True
    return False


@callback
def update_wifi_client_sensors(
    coordinator: TPLinkRouterCoordinator,
    async_add_entities: AddEntitiesCallback,
    tracked: set[tuple[str, str]],
    allowed: set[str] | None = None,
) -> None:
    """Create a sensor only after its metric appears, so missing fields stay absent."""
    new_entities = []
    for client in _wifi_clients(coordinator):
        if not mac_allowed(allowed, client.macaddr) or not client_discovery_allowed(coordinator, client.macaddr):
            continue
        mac = format_mac(client.macaddr)
        for description in WIFI_CLIENT_SENSOR_TYPES:
            key = (mac, description.key)
            if key not in tracked and _wifi_client_value(client, description.key) is not None:
                tracked.add(key)
                new_entities.append(TPLinkWifiClientSensor(coordinator, client, description))
    if new_entities:
        async_add_entities(new_entities)


def _status_sensor_types(status) -> tuple[TPLinkRouterSensorConfig, ...]:
    """Omit sensors whose value is None so unsupported status fields stay absent."""
    return tuple(sensor for sensor in SENSOR_TYPES if sensor.value(status) is not None)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]

    sensors = []

    for sensor in _status_sensor_types(coordinator.status):
        sensors.append(TPLinkRouterSensor(coordinator, sensor))

    if coordinator.lte_status is not None:
        for sensor in LTE_SENSOR_TYPES:
            sensors.append(TPLinkRouterSensor(coordinator, sensor))

    if coordinator.serving_cells is not None:
        for sensor in SERVING_CELL_SENSOR_TYPES:
            sensors.append(TPLinkRouterSensor(coordinator, sensor))

    if coordinator.vpn_server_status is not None:
        for sensor in VPN_SERVER_SENSOR_TYPES:
            sensors.append(TPLinkRouterSensor(coordinator, sensor))

    reservations_added = coordinator.reservations is not None
    if reservations_added:
        sensors.append(TPLinkRouterReservationsSensor(coordinator))

    if getattr(coordinator, "cleanup_runtime", None) is not None:
        sensors.extend(CleanupDiagnosticSensor(coordinator, desc) for desc in CLEANUP_SENSOR_DESCRIPTIONS)
    async_add_entities(sensors, False)

    tracked: set[int] = set()
    tracked_mesh: set[tuple[str, str]] = set()
    tracked_repeater: set[str] = set()
    tracked_wifi_clients: set[tuple[str, str]] = set()
    register_client_cache(coordinator, entry, tracked_wifi_clients)
    wifi_summary_added = False
    # These sensors join devices the tracker platform creates.
    support_tracker = entry.data.get(CONF_SUPPORT_TRACKER, True)

    @callback
    def coordinator_updated():
        nonlocal wifi_summary_added, reservations_added
        if not reservations_added and coordinator.reservations is not None:
            reservations_added = True
            async_add_entities([TPLinkRouterReservationsSensor(coordinator)])
        update_port_items(
            coordinator,
            async_add_entities,
            tracked,
            TPLinkRouterPortLinkSpeedSensor,
        )
        _update_repeater_sensors(coordinator, async_add_entities, tracked_repeater)
        if _has_wifi_client_diagnostics(coordinator):
            new_wifi: list[SensorEntity] = []
            if not wifi_summary_added:
                new_wifi.append(TPLinkWifiClientsSensor(coordinator))
                wifi_summary_added = True
            if support_tracker:
                update_wifi_client_sensors(
                    coordinator,
                    new_wifi.extend,
                    tracked_wifi_clients,
                    allowlist_macs(entry.data),
                )
            if new_wifi:
                async_add_entities(new_wifi)
        if support_tracker:
            for config in MESH_NODE_SENSOR_TYPES:
                update_mesh_sensor_items(
                    coordinator,
                    async_add_entities,
                    tracked_mesh,
                    partial(TPLinkRouterMeshNodeSensor, config=config),
                    key=config.description.key,
                    value=config.value,
                )

    entry.async_on_unload(coordinator.async_add_listener(coordinator_updated))
    coordinator_updated()
    # Setup leaves this None when the option is off, get_wifi is missing, or the probe raised.
    if coordinator.wifi_passwords is not None:
        tracked_wifi_passwords: set[str] = set()
        wifi_changes = WifiChangeStore(hass, entry.entry_id)

        @callback
        def wifi_passwords_updated():
            networks = coordinator.wifi_passwords
            if not networks:
                return
            new = [
                TPLinkWifiPasswordSensor(coordinator, key, wifi_changes)
                for key in networks
                if key not in tracked_wifi_passwords and key in WIFI_NETWORK_BY_KEY
            ]
            tracked_wifi_passwords.update(e.network_key for e in new)
            if new:
                async_add_entities(new)

        entry.async_on_unload(coordinator.async_add_listener(wifi_passwords_updated))
        wifi_passwords_updated()


class TPLinkRouterSensor(
    TPLinkStableObjectIdMixin, CoordinatorEntity[TPLinkRouterCoordinator], SensorEntity
):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TPLinkRouterCoordinator,
        sensor: TPLinkRouterSensorConfigBase
    ) -> None:
        super().__init__(coordinator)

        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_{sensor.description.key}"
        self.entity_description = sensor.description
        self.sensor = sensor

    @property
    def native_value(self):
        coordinator_data = getattr(self.coordinator, self.sensor.sensor_type)
        return self.sensor.value(coordinator_data)

    @property
    def available(self) -> bool:
        return self.native_value is not None


class TPLinkRouterRepeaterSensor(TPLinkRouterSensor):
    @property
    def native_value(self):
        status = self.coordinator.repeater_status
        return self.sensor.value(status) if status is not None else None

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success and super().available


class TPLinkRouterPortLinkSpeedSensor(
    TPLinkStableObjectIdMixin, CoordinatorEntity[TPLinkRouterCoordinator], SensorEntity
):
    """Ports share translation_key ``port_link_speed``; the port placeholder separates them."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TPLinkRouterCoordinator,
        port: int
    ) -> None:
        super().__init__(coordinator)

        self._port = port
        self._attr_device_info = coordinator.device_info
        self._attr_translation_placeholders = {"port": str(port)}
        self._stable_object_id = stable_object_id("port_link_speed", port=port)
        self.entity_description = SensorEntityDescription(
            key=f"port_{port}_link_speed",
            translation_key="port_link_speed",
            device_class=SensorDeviceClass.DATA_RATE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
            entity_category=EntityCategory.DIAGNOSTIC,
        )
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_{self.entity_description.key}"

    @property
    def _current_port_status(self):
        return find_port_status(self.coordinator, self._port)

    @property
    def native_value(self):
        port_status = self._current_port_status
        if port_status is None:
            return None
        return port_status.negotiated_speed

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        port_status = self._current_port_status
        if port_status is None:
            return None
        # RouterPortStatus exposes only link, speed and duplex; PortStatus has the rest.
        names = (
            "negotiated_duplex", "enabled", "auto_negotiation", "configured_speed", "configured_duplex",
            "flow_control_enabled", "flow_control_active", "lag", "tx_good_packets", "tx_bad_packets",
            "rx_good_packets", "rx_bad_packets",
        )
        return {name: getattr(port_status, name) for name in names if hasattr(port_status, name)}

    @property
    def available(self) -> bool:
        return super().available and self._current_port_status is not None


class TPLinkRouterReservationsSensor(
    TPLinkStableObjectIdMixin, CoordinatorEntity[TPLinkRouterCoordinator], SensorEntity
):
    _attr_has_entity_name = True

    def __init__(self, coordinator: TPLinkRouterCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_dhcp_reservations"
        self.entity_description = SensorEntityDescription(
            key="dhcp_reservations",
            translation_key="dhcp_reservations",
            icon="mdi:table-network",
            entity_category=EntityCategory.DIAGNOSTIC,
        )

    @property
    def native_value(self) -> int | None:
        if self.coordinator.reservations is None:
            return None
        return len(self.coordinator.reservations)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if not self.coordinator.reservations:
            return {"reservations": []}
        return {
            "reservations": [
                {
                    "mac": r.macaddr,
                    "ip": r.ipaddr,
                    "hostname": r.hostname or "",
                    "enabled": r.enabled,
                }
                for r in self.coordinator.reservations
            ]
        }


class TPLinkRouterMeshNodeSensor(
    TPLinkStableObjectIdMixin, CoordinatorEntity[TPLinkRouterCoordinator], SensorEntity
):
    """Mesh nodes share translation keys; the node device separates the entities."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: TPLinkRouterCoordinator,
        macaddr: str,
        config: TPLinkRouterMeshNodeSensorConfig,
    ) -> None:
        super().__init__(coordinator)

        self._macaddr = macaddr
        self._config = config
        self.entity_description = config.description
        self._attr_device_info = mesh_device_info(coordinator, self._current_node)
        self._attr_unique_id = (
            f"{coordinator.unique_id}_{DOMAIN}_{macaddr}_{config.description.key}"
        )

    @property
    def _current_node(self) -> MeshNode | None:
        return find_mesh_node(self.coordinator, self._macaddr)

    @property
    def native_value(self) -> Any:
        node = self._current_node
        return self._config.value(node) if node is not None else None

    @property
    def available(self) -> bool:
        return super().available and self._current_node is not None


class TPLinkWifiClientsSensor(
    TPLinkStableObjectIdMixin, CoordinatorEntity[TPLinkRouterCoordinator], SensorEntity
):
    """The client list is large and changes often, so it is left out of the recorder."""

    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"clients"})

    def __init__(self, coordinator: TPLinkRouterCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self.entity_description = SensorEntityDescription(
            key="wifi_clients",
            translation_key="wifi_clients",
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
        )
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_{self.entity_description.key}"

    @property
    def native_value(self) -> int:
        return len(_wifi_clients(self.coordinator))

    @property
    def extra_state_attributes(self) -> dict:
        clients = sorted(_wifi_clients(self.coordinator), key=lambda client: client.macaddr)
        return {
            "clients": [
                {
                    "mac": format_mac(client.macaddr),
                    "ip": client.ipaddr if client.ipaddr != "0.0.0.0" else None,
                    "name": client.hostname or format_mac(client.macaddr),
                    **{
                        description.key: _wifi_client_value(client, description.key)
                        for description in WIFI_CLIENT_SENSOR_TYPES
                    },
                    "ap_name": client.ap_name,
                }
                for client in clients
            ],
            "rate_unit": UnitOfDataRate.MEGABITS_PER_SECOND,
        }


class TPLinkWifiClientSensor(
    TPLinkStableObjectIdMixin, CoordinatorEntity[TPLinkRouterCoordinator], SensorEntity
):
    """Disabled by default: one metric per client would flood the entity list."""

    _attr_has_entity_name = True
    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        coordinator: TPLinkRouterCoordinator,
        client: Device,
        description: SensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self._mac = format_mac(client.macaddr)
        self.entity_description = description
        # Client devices are MAC-only. Nesting under the router would attach every
        # diagnosed client there; parent links stay on the tracker.
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, client.macaddr)},
        )
        self._attr_unique_id = (
            f"{coordinator.unique_id}_{DOMAIN}_{self._mac}_{description.key}"
        )

    @property
    def _current_client(self) -> Device | None:
        return next(
            (client for client in _wifi_clients(self.coordinator) if format_mac(client.macaddr) == self._mac),
            None,
        )

    @property
    def native_value(self) -> int | float | str | None:
        client = self._current_client
        return _wifi_client_value(client, self.entity_description.key) if client else None

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None


_WIFI_NETWORK_LABELS = {"host": "Main", "guest": "Guest", "iot": "IoT"}


class TPLinkWifiPasswordSensor(
    TPLinkStableObjectIdMixin, CoordinatorEntity[TPLinkRouterCoordinator], SensorEntity
):
    """One per Wi-Fi network (main / guest / IoT, per band).

    State is the time the network name or password last changed, so an
    automation can trigger on it. The name, password and a Wi-Fi QR payload are
    attributes; password and QR are excluded from the recorder. Not a restore
    entity on purpose: Home Assistant would persist the attributes, password
    included, in .storage/core.restore_state and every backup.
    """

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:wifi-lock"
    _attr_translation_key = "wifi_password"
    _unrecorded_attributes = frozenset({"password", "wifi_qr"})

    def __init__(
        self,
        coordinator: TPLinkRouterCoordinator,
        network_key: str,
        changes: WifiChangeStore | None = None,
    ) -> None:
        super().__init__(coordinator)
        net = WIFI_NETWORK_BY_KEY[network_key]
        self.network_key = network_key
        self._changes = changes
        label = f"{_WIFI_NETWORK_LABELS[net.network]} {net.band}"
        self._attr_translation_placeholders = {"network": label}
        self._stable_object_id = stable_object_id("wifi_password", network=label)
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_wifi_password_{network_key}"
        self._seen: tuple[str | None, str | None] | None = None
        self._changed_at: datetime | None = None

    @property
    def _network(self) -> dict[str, Any] | None:
        return (self.coordinator.wifi_passwords or {}).get(self.network_key)

    def _current(self) -> tuple[str | None, str | None] | None:
        net = self._network
        return (net.get("ssid"), net.get("password")) if net is not None else None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._changes is not None:
            await self._changes.async_load()
        current = self._current()
        if current is not None:
            self._seen = current
            await self._async_first_seen(current)

    async def _async_fingerprint(
        self, changes: WifiChangeStore, current: tuple[str | None, str | None]
    ) -> str:
        return await self.hass.async_add_executor_job(password_fingerprint, changes.salt, *current)

    async def _async_first_seen(self, current: tuple[str | None, str | None]) -> None:
        """Keep the stored time when name and password match the stored fingerprint."""
        if self._changes is None:
            self._changed_at = dt_util.utcnow()
            return
        fingerprint = await self._async_fingerprint(self._changes, current)
        stored, changed_at = self._changes.get(str(self.unique_id))
        if stored == fingerprint and changed_at is not None:
            self._changed_at = changed_at
            return
        self._changed_at = dt_util.utcnow()
        self._changes.set(str(self.unique_id), fingerprint, self._changed_at)

    async def _async_store_change(
        self, current: tuple[str | None, str | None], changed_at: datetime
    ) -> None:
        if self._changes is None:
            return
        fingerprint = await self._async_fingerprint(self._changes, current)
        self._changes.set(str(self.unique_id), fingerprint, changed_at)

    def _schedule(self, coro) -> None:
        """Run a store update, and cancel it when the entity is removed."""
        task = self.hass.async_create_task(coro)
        self.async_on_remove(task.cancel)

    async def _async_late_first_seen(self, current: tuple[str | None, str | None]) -> None:
        await self._async_first_seen(current)
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        current = self._current()
        if current is not None and current != self._seen:
            if self._seen is None:
                # async_added_to_hass ran before the first successful get_wifi.
                self._schedule(self._async_late_first_seen(current))
            else:
                self._changed_at = dt_util.utcnow()
                self._schedule(self._async_store_change(current, self._changed_at))
            self._seen = current
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        return super().available and self._network is not None

    @property
    def native_value(self) -> datetime | None:
        return self._changed_at

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        net = self._network
        if net is None:
            return None
        info = WIFI_NETWORK_BY_KEY[self.network_key]
        # Guest and IoT forms often omit channel; the radio belongs to the main network.
        return {
            "ssid": net.get("ssid"),
            "password": net.get("password"),
            "wifi_qr": wifi_qr(
                net.get("ssid") or "",
                net.get("password"),
                net.get("hidden"),
                net.get("encryption"),
            ),
            "network": info.network,
            "band": info.band,
            "enabled": net.get("enabled"),
            "hidden": net.get("hidden"),
            "channel": band_channels(self.coordinator.wifi_passwords).get(
                info.connection.get_band()
            ),
        }
