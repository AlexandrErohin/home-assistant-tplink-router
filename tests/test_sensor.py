from types import SimpleNamespace

from homeassistant.components.sensor import SensorStateClass
from homeassistant.const import EntityCategory
from tplinkrouterc6u import PortStatus, RepeaterStatus, RouterPortStatus

from custom_components.tplink_router.sensor import (
    SERVING_CELL_SENSOR_TYPES,
    TPLinkRouterPortLinkSpeedSensor,
    TPLinkWifiClientsSensor,
    _status_sensor_types,
    _update_repeater_sensors,
    update_wifi_client_sensors,
)


def _status(**overrides):
    fields = {
        "guest_clients_total": None,
        "wifi_clients_total": None,
        "wired_total": None,
        "iot_clients_total": None,
        "clients_total": None,
        "cpu_usage": None,
        "mem_usage": None,
        "conn_type": None,
        "wan_ipv4_uptime": None,
        "wan_ipv4_addr": None,
        "lan_ipv4_addr": None,
        "wan_ipv6_enabled": None,
        "wan_ipv6_addr": None,
        "internet_status": None,
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def _serving_cell_values(cells, *keys):
    by_key = {sensor.description.key: sensor for sensor in SERVING_CELL_SENSOR_TYPES}
    return [by_key[key].value(cells) for key in keys]


def test_serving_cell_sensors_lte_anchor_pci_and_cell_id():
    cells = [SimpleNamespace(network_type=3, band=20, arfcn=6300, rsrp=-98, rsrq=-12, pci=211, cell_id=0x1A2B3C)]

    assert _serving_cell_values(
        cells, "cell_active_bands", "cell_lte_anchor_band", "cell_lte_anchor_arfcn",
        "cell_lte_anchor_rsrp", "cell_lte_anchor_rsrq", "cell_lte_anchor_pci", "cell_lte_anchor_cell_id",
    ) == ["B20", 20, 6300, -98, -12, 211, 1715004]


def test_serving_cell_sensors_identity_unavailable():
    # TPLinkRouterSensor.available is native_value is not None.
    cells = [SimpleNamespace(network_type=3, band=3, arfcn=1300, rsrp=-100, rsrq=-10, pci=None, cell_id=None)]
    assert _serving_cell_values(cells, "cell_lte_anchor_pci", "cell_lte_anchor_cell_id") == [None, None]

    # Older tplinkrouterc6u ServingCell objects have no pci or cell_id attributes.
    cells = [SimpleNamespace(network_type=3, band=3, arfcn=1300, rsrp=-100, rsrq=-10)]
    assert _serving_cell_values(cells, "cell_lte_anchor_pci", "cell_lte_anchor_cell_id") == [None, None]

    assert _serving_cell_values([], "cell_lte_anchor_pci", "cell_lte_anchor_cell_id") == [None, None]


def test_serving_cell_sensors_nr_pci_and_cell_id():
    cells = [
        SimpleNamespace(network_type=3, band=3, pci=211, cell_id=1715004),
        SimpleNamespace(network_type=8, band=41, pci=541, cell_id=5322932396),
    ]
    assert _serving_cell_values(cells, "cell_nr_pci", "cell_nr_cell_id", "cell_lte_anchor_pci") == [
        541, 5322932396, 211,
    ]


def test_serving_cell_sensors_nr_identity_unavailable():
    cells = [SimpleNamespace(network_type=8, band=41, pci=None, cell_id=None)]
    assert _serving_cell_values(cells, "cell_nr_pci", "cell_nr_cell_id") == [None, None]

    cells = [SimpleNamespace(network_type=8, band=41)]
    assert _serving_cell_values(cells, "cell_nr_pci", "cell_nr_cell_id") == [None, None]

    cells = [SimpleNamespace(network_type=3, band=3, pci=211, cell_id=1715004)]
    assert _serving_cell_values(cells, "cell_nr_pci", "cell_nr_cell_id") == [None, None]

    assert _serving_cell_values([], "cell_nr_pci", "cell_nr_cell_id") == [None, None]


def test_status_sensors_include_only_non_none_values():
    status = _status(
        wired_total=8,
        clients_total=3,
        lan_ipv4_addr="192.168.0.1",
        wifi_clients_total=0,
    )
    sensors = _status_sensor_types(status)
    assert [sensor.description.key for sensor in sensors] == [
        "wifi_clients_total",
        "wired_clients_total",
        "clients_total",
        "lan_ipv4_addr",
    ]
    assert [sensor.value(status) for sensor in sensors] == [0, 8, 3, "192.168.0.1"]


def test_status_sensors_skip_none_values():
    status = _status(cpu_usage=0.25, mem_usage=None, wan_ipv4_addr=None)
    sensors = _status_sensor_types(status)
    assert [sensor.description.key for sensor in sensors] == ["cpu_used"]
    assert sensors[0].value(status) == 25.0


def test_status_sensors_include_wan_ipv4_uptime():
    status = _status(wan_ipv4_uptime=3600)
    sensors = _status_sensor_types(status)
    assert [sensor.description.key for sensor in sensors] == ["wan_ipv4_uptime"]
    assert sensors[0].value(status) == 3600


def test_status_sensors_include_internet_status():
    status = _status(internet_status="connected")
    sensors = _status_sensor_types(status)
    assert [sensor.description.key for sensor in sensors] == ["internet_status"]
    assert sensors[0].value(status) == "connected"
    assert sensors[0].description.entity_category is EntityCategory.DIAGNOSTIC


def test_status_sensors_empty_when_all_none():
    assert _status_sensor_types(_status()) == ()


def _port_coordinator(ports):
    return SimpleNamespace(unique_id="test", device_info=None, port_status=ports, last_update_success=True)


def test_port_link_speed_sensor_router_port():
    # RouterPortStatus has no enabled/auto_negotiation/packet counters.
    ports = [RouterPortStatus(port=0, link_up=True, negotiated_speed=1000, negotiated_duplex="full")]
    sensor = TPLinkRouterPortLinkSpeedSensor(_port_coordinator(ports), 0)
    assert sensor.native_value == 1000
    assert sensor.extra_state_attributes == {"negotiated_duplex": "full"}


def test_port_link_speed_sensor_switch_port():
    # PortStatus carries the extra switch-port fields.
    port = PortStatus(
        port=1, enabled=True, link_up=True, auto_negotiation=True, configured_speed=1000, configured_duplex="full",
        negotiated_speed=1000, negotiated_duplex="full", flow_control_enabled=False, flow_control_active=False,
        lag=0, tx_good_packets=10, tx_bad_packets=0, rx_good_packets=20, rx_bad_packets=0,
    )
    sensor = TPLinkRouterPortLinkSpeedSensor(_port_coordinator([port]), 1)
    assert sensor.native_value == 1000
    assert sensor.extra_state_attributes == {
        "negotiated_duplex": "full",
        "enabled": True,
        "auto_negotiation": True,
        "configured_speed": 1000,
        "configured_duplex": "full",
        "flow_control_enabled": False,
        "flow_control_active": False,
        "lag": 0,
        "tx_good_packets": 10,
        "tx_bad_packets": 0,
        "rx_good_packets": 20,
        "rx_bad_packets": 0,
    }


def test_repeater_sensors_discover_each_reported_metric_and_clear_missing_values():
    coordinator = SimpleNamespace(
        unique_id="extender", device_info=None, last_update_success=True,
        repeater_status=RepeaterStatus(rssi_5g=-69, rx_rate_5g=648),
    )
    entities = []
    tracked = set()
    _update_repeater_sensors(coordinator, entities.extend, tracked)
    sensors = {entity.entity_description.key: entity for entity in entities}
    assert {key: entity.native_value for key, entity in sensors.items()} == {
        "repeater_5g_rx_rate": 648,
        "repeater_5g_rssi": -69,
    }
    assert sensors["repeater_5g_rx_rate"].unique_id == "extender_tplink_router_repeater_5g_rx_rate"
    assert sensors["repeater_5g_rx_rate"].translation_key == "repeater_5g_rx_rate"

    coordinator.repeater_status = RepeaterStatus(rssi_2g=0)
    _update_repeater_sensors(coordinator, entities.extend, tracked)
    assert len(entities) == 3
    assert entities[-1].native_value == 0
    assert not sensors["repeater_5g_rx_rate"].available
    coordinator.last_update_success = False
    assert not entities[-1].available

    coordinator.repeater_status = None
    assert entities[-1].native_value is None
    _update_repeater_sensors(coordinator, entities.extend, tracked)
    assert len(entities) == 3


def _wifi_client(band="5G", active=True):
    return SimpleNamespace(
        type=SimpleNamespace(get_band=lambda: band),
        active=active,
        macaddr="02-00-00-00-00-01",
        ipaddr="192.0.2.10",
        hostname="example-client",
        rx_rate=1201000,
        tx_rate=-1,
        signal=-57,
        packets_sent=0,
        packets_received=None,
        online_time=30,
        ap_name=None,
    )


def test_wifi_clients_summary_excludes_wired_and_inactive_clients():
    coordinator = SimpleNamespace(
        unique_id="router", device_info=None, last_update_success=True,
        status=SimpleNamespace(devices=[_wifi_client(), _wifi_client(band=None), _wifi_client(active=False)]),
    )
    sensor = TPLinkWifiClientsSensor(coordinator)
    assert sensor.native_value == 1
    assert sensor.unique_id == "router_tplink_router_wifi_clients"
    client = sensor.extra_state_attributes["clients"][0]
    assert client["band"] == "5G"
    assert client["rx_rate"] == 1201
    assert client["tx_rate"] is None
    assert client["signal"] == -57
    assert client["mac"] == "02:00:00:00:00:01"


def test_wifi_client_entities_discover_late_metrics_and_drop_stale_values():
    from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo

    client = _wifi_client()
    coordinator = SimpleNamespace(
        unique_id="router", device_info=None, last_update_success=True,
        status=SimpleNamespace(devices=[client]),
    )
    entities = []
    tracked = set()
    update_wifi_client_sensors(coordinator, entities.extend, tracked)
    sensors = {sensor.entity_description.key: sensor for sensor in entities}
    assert set(sensors) == {"band", "rx_rate", "signal", "packets_sent", "online_time"}
    assert sensors["rx_rate"].native_value == 1201
    assert sensors["rx_rate"].unique_id == "router_tplink_router_02:00:00:00:00:01_rx_rate"
    assert sensors["rx_rate"].translation_key == "wifi_client_rx_rate"
    assert not sensors["rx_rate"].entity_registry_enabled_default
    assert sensors["rx_rate"].device_info == DeviceInfo(
        connections={(CONNECTION_NETWORK_MAC, "02-00-00-00-00-01")},
    )
    assert sensors["packets_sent"].native_value == 0
    assert sensors["packets_sent"].entity_description.state_class is SensorStateClass.TOTAL_INCREASING

    client.tx_rate = 866700
    update_wifi_client_sensors(coordinator, entities.extend, tracked)
    assert len(entities) == 6
    assert entities[-1].native_value == 866.7

    client.active = False
    assert not entities[-1].available
    assert entities[-1].native_value is None


def test_wifi_client_sensors_skip_macs_outside_allowlist():
    listed = _wifi_client()
    other = _wifi_client()
    other.macaddr = "02-00-00-00-00-02"
    coordinator = SimpleNamespace(
        unique_id="router", device_info=None, last_update_success=True,
        status=SimpleNamespace(devices=[listed, other]),
    )
    entities = []
    update_wifi_client_sensors(
        coordinator, entities.extend, set(), allowed={"02:00:00:00:00:01"}
    )
    unique_ids = {sensor.unique_id for sensor in entities}
    assert "router_tplink_router_02:00:00:00:00:01_rx_rate" in unique_ids
    assert all("02:00:00:00:00:02" not in unique_id for unique_id in unique_ids)
