import asyncio
import logging
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from homeassistant.helpers.device_registry import DeviceInfo

from custom_components.tplink_router.const import CONF_TRACKER_ALLOWLIST, DOMAIN
from custom_components.tplink_router.device_tracker import (
    TPLinkMeshTracker,
    TPLinkTracker,
    async_prune_unlisted_clients,
    async_setup_entry,
    mark_offline_if_expired,
    update_items,
    update_mesh_items,
)


class FakeDeviceType:
    def get_type(self):
        return "wifi"

    def get_band(self):
        return "5g"


class FakeDevice:
    def __init__(self, macaddr="", hostname="", ip="0.0.0.0", active=True):
        self.macaddr = macaddr
        self.hostname = hostname
        self.ipaddr = ip
        self.active = active
        self.type = FakeDeviceType()
        self.packets_sent = 0
        self.packets_received = 0
        self.down_speed = None
        self.up_speed = None
        self.tx_rate = None
        self.rx_rate = None
        self.online_time = None
        self.traffic_usage = None
        self.signal = None
        self.ap_name = None


class FakeHass:
    data = {}
    loop = None


class FakeCoordinator:
    hass = FakeHass()
    unique_id = "entry-1"

    def __init__(self):
        self.logger = logging.getLogger("test")
        self.status = FakeStatus()


class FakeStatus:
    lan_macaddr = "11:22:33:44:55:66"
    devices = []


def build_tracker():
    coord = FakeCoordinator()
    tracker = TPLinkTracker.__new__(TPLinkTracker)
    tracker.coordinator = coord
    tracker.device = None
    tracker._mac = "AA:BB:CC:DD:EE:FF"
    tracker.active = False
    tracker._as_device = False
    tracker._restored_attributes = {}
    tracker._last_hostname = ""
    tracker._last_ip_address = ""
    return tracker


def test_device_info_always_includes_mac_when_as_device_disabled():
    """HA 2026.11+ requires ScannerEntity device info; option only nests under router."""
    from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC

    tracker = build_tracker()
    tracker._as_device = False
    tracker._last_hostname = "phone"
    tracker.hass = tracker.coordinator.hass

    assert tracker.device_info == DeviceInfo(
        connections={(CONNECTION_NETWORK_MAC, "AA:BB:CC:DD:EE:FF")},
        name="phone",
    )


def test_device_info_uses_via_device_id_when_router_is_registered():
    from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC
    from custom_components.tplink_router.device_tracker import resolve_via_device_id

    tracker = build_tracker()
    tracker._as_device = True
    tracker._last_hostname = "phone"
    tracker.hass = tracker.coordinator.hass

    parent = Mock(id="router-device-id")
    registry = Mock()
    registry.async_get_device_by_identifier = Mock(return_value=parent)

    with patch(
        "custom_components.tplink_router.device_tracker.dr.async_get",
        return_value=registry,
    ):
        info = tracker.device_info
        assert (
            resolve_via_device_id(tracker.hass, "entry-1", "11:22:33:44:55:66")
            == "router-device-id"
        )

    assert info == DeviceInfo(
        connections={(CONNECTION_NETWORK_MAC, "AA:BB:CC:DD:EE:FF")},
        name="phone",
        via_device_id="router-device-id",
    )


def test_device_info_omits_via_when_parent_not_registered():
    tracker = build_tracker()
    tracker._as_device = True
    tracker._last_hostname = "phone"
    tracker.hass = tracker.coordinator.hass

    registry = Mock()
    registry.async_get_device_by_identifier = Mock(return_value=None)
    registry.async_get_device_by_connection = Mock(return_value=None)
    with patch(
        "custom_components.tplink_router.device_tracker.dr.async_get",
        return_value=registry,
    ):
        info = tracker.device_info

    assert info == DeviceInfo(connections={("mac", "AA:BB:CC:DD:EE:FF")}, name="phone")


def test_device_info_uses_existing_registry_name_when_hostname_unknown():
    """Restored offline clients must not rename an existing device to the MAC."""
    tracker = build_tracker()
    tracker.hass = tracker.coordinator.hass
    existing = Mock(name="Oklyn", id="dev-1")
    # Mock.name is the constructor kwarg for the mock's name; set the attr explicitly.
    existing.name = "Oklyn"
    registry = Mock()
    registry.async_get_devices = Mock(return_value=[existing])

    with patch(
        "custom_components.tplink_router.device_tracker.dr.async_get",
        return_value=registry,
    ):
        info = tracker.device_info

    assert info == DeviceInfo(connections={("mac", "AA:BB:CC:DD:EE:FF")}, name="Oklyn")
    registry.async_get_devices.assert_called_once_with(
        connections={("mac", "AA:BB:CC:DD:EE:FF")},
        config_entry_id="entry-1",
    )


def test_device_info_falls_back_to_mac_for_new_device_without_hostname():
    tracker = build_tracker()
    tracker.hass = tracker.coordinator.hass
    registry = Mock()
    registry.async_get_devices = Mock(return_value=[])

    with patch(
        "custom_components.tplink_router.device_tracker.dr.async_get",
        return_value=registry,
    ):
        info = tracker.device_info

    assert info == DeviceInfo(
        connections={("mac", "AA:BB:CC:DD:EE:FF")}, name="AA:BB:CC:DD:EE:FF"
    )


def test_maybe_rename_device_updates_registry_when_hostname_changes():
    tracker = build_tracker()
    tracker._last_hostname = "phone"
    tracker.hass = tracker.coordinator.hass
    device_entry = Mock(id="dev-1")
    device_entry.name = "old-phone"
    registry = Mock()

    with (
        patch.object(TPLinkTracker, "device_entry", device_entry),
        patch(
            "custom_components.tplink_router.device_tracker.dr.async_get",
            return_value=registry,
        ),
    ):
        tracker._maybe_rename_device()

    registry.async_update_device.assert_called_once_with("dev-1", name="phone")


def test_maybe_rename_device_skips_when_name_matches():
    tracker = build_tracker()
    tracker._last_hostname = "phone"
    tracker.hass = tracker.coordinator.hass
    device_entry = Mock(id="dev-1")
    device_entry.name = "phone"
    registry = Mock()

    with (
        patch.object(TPLinkTracker, "device_entry", device_entry),
        patch(
            "custom_components.tplink_router.device_tracker.dr.async_get",
            return_value=registry,
        ),
    ):
        tracker._maybe_rename_device()

    registry.async_update_device.assert_not_called()


def test_resolve_via_device_id_falls_back_to_connections():
    from custom_components.tplink_router.device_tracker import resolve_via_device_id

    parent = Mock(id="via-conn")
    registry = Mock()
    registry.async_get_device_by_identifier = Mock(return_value=None)
    registry.async_get_device_by_connection = Mock(return_value=parent)
    hass = FakeHass()
    with patch(
        "custom_components.tplink_router.device_tracker.dr.async_get",
        return_value=registry,
    ):
        assert resolve_via_device_id(hass, "entry-1", "11:22:33:44:55:66") == "via-conn"
    registry.async_get_device_by_identifier.assert_called_once_with(
        ("tplink_router", "11:22:33:44:55:66"), "entry-1"
    )
    registry.async_get_device_by_connection.assert_called_once_with(
        ("mac", "11:22:33:44:55:66"), "entry-1"
    )


def test_remember_keeps_last_meaningful_hostname_and_ip():
    tracker = build_tracker()
    tracker._remember(FakeDevice(hostname="phone", ip="192.168.1.50"))
    assert tracker._last_hostname == "phone"
    assert tracker._last_ip_address == "192.168.1.50"


def test_remember_ignores_blank_values():
    tracker = build_tracker()
    tracker._remember(FakeDevice(hostname="phone", ip="192.168.1.50"))
    tracker._remember(FakeDevice(hostname="", ip="0.0.0.0"))
    assert tracker._last_hostname == "phone"
    assert tracker._last_ip_address == "192.168.1.50"


def test_ip_address_falls_back_to_last_known_when_blank():
    tracker = build_tracker()
    tracker._remember(FakeDevice(hostname="phone", ip="192.168.1.50"))
    tracker.device = FakeDevice(hostname="", ip="0.0.0.0")
    assert tracker.ip_address == "192.168.1.50"


def test_hostname_falls_back_to_last_known_when_blank():
    tracker = build_tracker()
    tracker._remember(FakeDevice(hostname="phone", ip="192.168.1.50"))
    tracker.device = FakeDevice(hostname="", ip="192.168.1.60")
    assert tracker.hostname == "phone"


def test_hostname_falls_back_to_restored_when_device_blank():
    tracker = build_tracker()
    tracker._restored_attributes = {"hostname": "restored-phone", "ip_address": "192.168.1.70"}
    tracker.device = FakeDevice(hostname="", ip="0.0.0.0")
    assert tracker.hostname == "restored-phone"
    assert tracker.ip_address == "192.168.1.70"
    assert tracker._attr_name is None
    assert tracker._attr_has_entity_name is True


def test_mark_offline_if_expired_with_zero_timeout_is_immediate():
    tracker = build_tracker()
    tracker.last_seen = datetime(2026, 1, 1, 12, 0, 0)
    now = datetime(2026, 1, 1, 12, 0, 30)
    assert mark_offline_if_expired(tracker, now, timeout_seconds=0) is True


def test_mark_offline_if_expired_respects_timeout():
    tracker = build_tracker()
    tracker.last_seen = datetime(2026, 1, 1, 12, 0, 0)
    now = datetime(2026, 1, 1, 12, 2, 0)  # 2 minutes later
    assert mark_offline_if_expired(tracker, now, timeout_seconds=300) is False


def test_mark_offline_if_expired_fires_after_timeout():
    tracker = build_tracker()
    tracker.last_seen = datetime(2026, 1, 1, 12, 0, 0)
    now = datetime(2026, 1, 1, 12, 6, 0)  # 6 minutes later
    assert mark_offline_if_expired(tracker, now, timeout_seconds=300) is True


def test_mark_offline_if_expired_at_exactly_timeout():
    tracker = build_tracker()
    tracker.last_seen = datetime(2026, 1, 1, 12, 0, 0)
    now = datetime(2026, 1, 1, 12, 5, 0)  # exactly at the timeout boundary
    assert mark_offline_if_expired(tracker, now, timeout_seconds=300) is True


def test_update_items_defers_offline_marking_until_timeout():
    class FakeDT:
        current = datetime(2026, 1, 1, 12, 0, 0)

        @classmethod
        def now(cls):
            return cls.current

    device = FakeDevice(macaddr="AA:BB:CC:DD:EE:FF", hostname="phone", ip="192.168.1.10", active=True)

    class FakeStatus:
        devices = [device]

    class FakeHass:
        def __init__(self):
            self.bus = Mock()

    class FakeCoordinator:
        def __init__(self):
            self.status = FakeStatus()
            self.offline_timeout_seconds = 300
            self.hass = FakeHass()

        def async_add_listener(self, cb):
            pass

    coord = FakeCoordinator()
    tracked = {}

    with patch("custom_components.tplink_router.device_tracker.datetime", FakeDT):
        update_items(coord, Mock(), tracked)

    tracker = tracked["AA:BB:CC:DD:EE:FF"]
    assert tracker.is_connected is True

    coord.status.devices = []
    FakeDT.current = datetime(2026, 1, 1, 12, 2, 0)  # 2 min later, within 300s grace
    with patch("custom_components.tplink_router.device_tracker.datetime", FakeDT):
        update_items(coord, Mock(), tracked)
    assert tracker.is_connected is True
    coord.hass.bus.fire.assert_not_called()

    FakeDT.current = datetime(2026, 1, 1, 12, 6, 0)  # 6 min later, past grace
    with patch("custom_components.tplink_router.device_tracker.datetime", FakeDT):
        update_items(coord, Mock(), tracked)
    assert tracker.is_connected is False
    offline_events = [
        c.args[0] for c in coord.hass.bus.fire.call_args_list
        if c.args[0] == "tplink_router_device_offline"
    ]
    assert len(offline_events) == 1


def test_update_items_passes_as_device_flag():
    device = FakeDevice(macaddr="AA:BB:CC:DD:EE:FF", hostname="phone", ip="192.168.1.10", active=True)

    class LocalStatus:
        devices = [device]

    class LocalHass:
        def __init__(self):
            self.bus = Mock()

    class LocalCoord:
        def __init__(self):
            self.status = LocalStatus()
            self.offline_timeout_seconds = 0
            self.hass = LocalHass()

    tracked = {}
    update_items(LocalCoord(), Mock(), tracked, as_device=True)
    assert tracked["AA:BB:CC:DD:EE:FF"]._as_device is True


class FakeMeshNode:
    """Mirrors the fields of tplinkrouterc6u MeshNode used by the tracker."""

    def __init__(self, mac, name="", model="", role="satellite_router", status="connected",
                 parent_mac=None, ip="10.1.1.2", client_num=0, signal_level=None,
                 support_reboot=None, device_type="RangeExtender", connect_type="wireless"):
        self.macaddr = mac
        self.name = name
        self.model = model
        self.role = role
        self.status = status
        self.parent_macaddr = parent_mac
        self.ipaddr = ip
        self.client_num = client_num
        self.signal_level = signal_level
        self.support_reboot = support_reboot
        self.device_type = device_type
        self.connect_type = connect_type
        self.location = None
        self.mesh_type = "easymesh"
        self.vendor = "TP-Link"

    @property
    def is_main_router(self):
        return self.role == "main_router"


def build_mesh_tracker(node, coordinator=None):
    tracker = TPLinkMeshTracker.__new__(TPLinkMeshTracker)
    tracker.coordinator = coordinator or FakeCoordinator()
    tracker.node = node
    tracker._mac = node.macaddr
    tracker._name = node.macaddr
    tracker._is_main_router = False
    tracker._model = None
    tracker._vendor = None
    tracker._parent_macaddr = None
    tracker._last_ip_address = ""
    tracker._restored_attributes = {}
    tracker._remember(node)
    return tracker


class FakeMeshCoordinator:
    hass = FakeHass()
    unique_id = "entry-1"
    device_info = {"identifiers": {("tplink_router", "24-00-00-00-00-01")}, "name": "TP-Link Router"}

    def __init__(self, nodes):
        self.mesh_nodes = nodes


def test_update_mesh_items_creates_one_tracker_per_node():
    coord = FakeMeshCoordinator([
        FakeMeshNode("24-00-00-00-00-01", name="Main", role="main_router"),
        FakeMeshNode("24-00-00-00-00-02", name="Satellite"),
    ])
    tracked = {}

    update_mesh_items(coord, Mock(), tracked)

    assert sorted(tracked) == ["24-00-00-00-00-01", "24-00-00-00-00-02"]
    assert tracked["24-00-00-00-00-01"].is_connected is True


def test_update_mesh_items_reuses_existing_trackers():
    coord = FakeMeshCoordinator([FakeMeshNode("24-00-00-00-00-01", name="Main")])
    tracked = {}
    add_entities = Mock()

    update_mesh_items(coord, add_entities, tracked)
    first = tracked["24-00-00-00-00-01"]
    coord.mesh_nodes = [FakeMeshNode("24-00-00-00-00-01", name="Main", client_num=7)]
    update_mesh_items(coord, add_entities, tracked)

    assert tracked["24-00-00-00-00-01"] is first
    assert tracked["24-00-00-00-00-01"].extra_state_attributes["client_num"] == 7
    # The entity is added once, not on every refresh
    assert add_entities.call_count == 1


def test_update_mesh_items_marks_missing_node_disconnected_without_removing_it():
    coord = FakeMeshCoordinator([FakeMeshNode(
        "24-00-00-00-00-02", name="Satellite", model="Archer AX55",
        device_type="WirelessRouter", parent_mac="24-00-00-00-00-01", client_num=3,
    )])
    tracked = {}
    update_mesh_items(coord, Mock(), tracked)
    assert tracked["24-00-00-00-00-02"].is_connected is True

    coord.mesh_nodes = []
    update_mesh_items(coord, Mock(), tracked)

    assert "24-00-00-00-00-02" in tracked
    assert tracked["24-00-00-00-00-02"].is_connected is False
    attrs = tracked["24-00-00-00-00-02"].extra_state_attributes
    assert attrs["device_type"] == "WirelessRouter"
    assert attrs["device_model"] == "Archer AX55"
    assert attrs["parent_mac"] == "24-00-00-00-00-01"
    assert attrs["client_num"] == 3
    assert attrs["status"] == "disconnected"


def test_update_mesh_items_skips_nodes_without_mac():
    coord = FakeMeshCoordinator([FakeMeshNode("", name="No MAC")])
    tracked = {}

    update_mesh_items(coord, Mock(), tracked)

    assert tracked == {}


def test_update_mesh_items_handles_absent_node_list():
    coord = FakeMeshCoordinator(None)
    tracked = {}

    update_mesh_items(coord, Mock(), tracked)

    assert tracked == {}


def test_mesh_tracker_unique_id_cannot_collide_with_a_client():
    node = FakeMeshNode("24-00-00-00-00-02", name="Satellite")
    tracker = build_mesh_tracker(node)

    assert tracker.unique_id == "entry-1_tplink_router_mesh_24-00-00-00-00-02"
    assert tracker.unique_id != f"entry-1_tplink_router_{node.macaddr}"


def test_mesh_tracker_exposes_the_deco_attribute_names():
    node = FakeMeshNode(
        "24-00-00-00-00-02", name="Satellite", model="Archer AX55",
        device_type="WirelessRouter", connect_type="wireless",
        parent_mac="24-00-00-00-00-01", client_num=9, signal_level=2,
        support_reboot=True,
    )
    attributes = build_mesh_tracker(node).extra_state_attributes

    assert attributes["device_type"] == "WirelessRouter"
    assert attributes["device_model"] == "Archer AX55"
    assert attributes["connection_type"] == "wireless"
    assert attributes["status"] == "connected"
    assert attributes["parent_mac"] == "24-00-00-00-00-01"
    assert attributes["client_num"] == 9
    assert attributes["support_reboot"] is True
    assert attributes["is_main_router"] is False


def test_mesh_tracker_does_not_publish_the_bar_level_as_signal():
    """Clients report signal in dBm; a node reports a 1 to 3 level, so the keys differ."""
    node = FakeMeshNode("24-00-00-00-00-02", signal_level=3)
    attributes = build_mesh_tracker(node).extra_state_attributes

    assert attributes["signal_level"] == 3
    assert "signal" not in attributes


def test_mesh_tracker_omits_fields_the_main_router_does_not_report():
    node = FakeMeshNode("24-00-00-00-00-01", name="Main", role="main_router",
                        device_type="WirelessRouter", connect_type=None)
    attributes = build_mesh_tracker(node).extra_state_attributes

    assert attributes["is_main_router"] is True
    assert "parent_mac" not in attributes
    assert "signal_level" not in attributes
    assert "support_reboot" not in attributes


def test_mesh_tracker_keeps_last_known_ip_when_the_node_drops_out():
    node = FakeMeshNode("24-00-00-00-00-02", ip="10.1.1.63")
    tracker = build_mesh_tracker(node)
    assert tracker.ip_address == "10.1.1.63"

    tracker.node = None

    assert tracker.ip_address == "10.1.1.63"
    assert tracker.is_connected is False


def test_mesh_tracker_ip_address_property_does_not_mutate_state():
    node = FakeMeshNode("24-00-00-00-00-02", ip="10.1.1.63")
    tracker = build_mesh_tracker(node)
    tracker._last_ip_address = "10.1.1.1"
    node.ipaddr = ""

    assert tracker.ip_address == "10.1.1.1"
    assert tracker._last_ip_address == "10.1.1.1"


def test_mesh_tracker_main_router_joins_the_existing_router_device():
    """The router already has a device keyed by the same MAC; do not add a second one."""
    coord = FakeMeshCoordinator([])
    node = FakeMeshNode("24-00-00-00-00-01", name="Main", role="main_router",
                        device_type="WirelessRouter")

    assert build_mesh_tracker(node, coord).device_info is coord.device_info


def test_mesh_tracker_satellite_gets_its_own_device_linked_to_its_parent():
    node = FakeMeshNode("24-00-00-00-00-02", name="Satellite AX55", model="Archer AX55",
                        parent_mac="24-00-00-00-00-01", device_type="WirelessRouter")
    tracker = build_mesh_tracker(node)
    tracker.hass = tracker.coordinator.hass
    parent = Mock(id="parent-device-id")
    registry = Mock()
    registry.async_get_device_by_identifier = Mock(return_value=parent)

    with patch(
        "custom_components.tplink_router.device_tracker.dr.async_get",
        return_value=registry,
    ):
        info = tracker.device_info

    assert info == DeviceInfo(
        identifiers={("tplink_router", "24-00-00-00-00-02")},
        connections={("mac", "24-00-00-00-00-02")},
        name="Satellite AX55",
        model="Archer AX55",
        manufacturer="TP-Link",
        via_device_id="parent-device-id",
    )


def test_mesh_tracker_multi_hop_parent_is_the_uplink_node_not_the_router():
    """A satellite behind another satellite nests under it, not under the main router."""
    node = FakeMeshNode("24-00-00-00-00-03", name="Satellite RE330",
                        parent_mac="24-00-00-00-00-02")
    tracker = build_mesh_tracker(node)
    tracker.hass = tracker.coordinator.hass
    parent = Mock(id="uplink-sat-id")
    registry = Mock()
    registry.async_get_device_by_identifier = Mock(return_value=parent)

    with patch(
        "custom_components.tplink_router.device_tracker.dr.async_get",
        return_value=registry,
    ):
        info = tracker.device_info

    assert info == DeviceInfo(
        identifiers={("tplink_router", "24-00-00-00-00-03")},
        connections={("mac", "24-00-00-00-00-03")},
        name="Satellite RE330",
        manufacturer="TP-Link",
        via_device_id="uplink-sat-id",
    )
    registry.async_get_device_by_identifier.assert_any_call(
        ("tplink_router", "24-00-00-00-00-02"), "entry-1"
    )


def test_mesh_tracker_device_survives_the_node_dropping_out():
    """Offline is not gone: the device keeps its name, model and parent."""
    node = FakeMeshNode("24-00-00-00-00-02", name="Satellite AX55", model="Archer AX55",
                        parent_mac="24-00-00-00-00-01")
    tracker = build_mesh_tracker(node)
    tracker.hass = tracker.coordinator.hass
    parent = Mock(id="parent-device-id")
    registry = Mock()
    registry.async_get_device_by_identifier = Mock(return_value=parent)

    tracker.node = None

    with patch(
        "custom_components.tplink_router.device_tracker.dr.async_get",
        return_value=registry,
    ):
        info = tracker.device_info

    assert info == DeviceInfo(
        identifiers={("tplink_router", "24-00-00-00-00-02")},
        connections={("mac", "24-00-00-00-00-02")},
        name="Satellite AX55",
        model="Archer AX55",
        manufacturer="TP-Link",
        via_device_id="parent-device-id",
    )
    assert tracker.is_connected is False


def test_mesh_nodes_parent_first_orders_main_then_children():
    from custom_components.tplink_router.device_tracker import _mesh_nodes_parent_first

    child = FakeMeshNode("24-00-00-00-00-03", parent_mac="24-00-00-00-00-02")
    mid = FakeMeshNode("24-00-00-00-00-02", parent_mac="24-00-00-00-00-01")
    main = FakeMeshNode("24-00-00-00-00-01", role="main_router")

    ordered = _mesh_nodes_parent_first([child, mid, main])
    assert [n.macaddr for n in ordered] == [
        "24-00-00-00-00-01",
        "24-00-00-00-00-02",
        "24-00-00-00-00-03",
    ]


def test_mesh_tracker_can_be_constructed_for_restore_without_a_live_node():
    tracker = TPLinkMeshTracker.__new__(TPLinkMeshTracker)
    tracker.coordinator = FakeCoordinator()
    tracker.node = None
    tracker._mac = "24-00-00-00-00-02"
    tracker._name = "24-00-00-00-00-02"
    tracker._is_main_router = False
    tracker._model = None
    tracker._vendor = None
    tracker._parent_macaddr = None
    tracker._last_ip_address = ""
    tracker._restored_attributes = {}

    assert tracker.unique_id == "entry-1_tplink_router_mesh_24-00-00-00-00-02"
    assert tracker.is_connected is False
    assert tracker.extra_state_attributes == {}


def test_offline_client_tracker_drops_restored_scanner_managed_attributes():
    """Restored in_zones would make person treat a not_home scanner as in a zone."""
    tracker = build_tracker()
    tracker._restored_attributes = {
        "connection": "wifi",
        "band": "5g",
        "in_zones": ["zone.home"],
        "source_type": "router",
        "tracking_type": "connection",
        "ip_address": "192.168.1.50",
        "host_name": "phone",
    }

    attrs = tracker.extra_state_attributes
    assert attrs == {
        "connection": "wifi",
        "band": "5g",
        "ip_address": "192.168.1.50",
        "host_name": "phone",
    }
    assert "in_zones" not in attrs
    assert "source_type" not in attrs
    assert "tracking_type" not in attrs
    # Hostname/IP restore still uses the full last-state dict.
    assert tracker._restored_attributes["in_zones"] == ["zone.home"]


def test_offline_mesh_tracker_drops_restored_scanner_managed_attributes():
    tracker = TPLinkMeshTracker.__new__(TPLinkMeshTracker)
    tracker.coordinator = FakeCoordinator()
    tracker.node = None
    tracker._mac = "24-00-00-00-00-02"
    tracker._name = "Satellite"
    tracker._is_main_router = False
    tracker._model = "Archer AX55"
    tracker._vendor = "TP-Link"
    tracker._parent_macaddr = "24-00-00-00-00-01"
    tracker._last_ip_address = ""
    tracker._restored_attributes = {
        "status": "disconnected",
        "device_model": "Archer AX55",
        "in_zones": ["zone.home"],
        "source_type": "router",
        "tracking_type": "connection",
    }

    attrs = tracker.extra_state_attributes
    assert attrs == {
        "status": "disconnected",
        "device_model": "Archer AX55",
    }
    assert "in_zones" not in attrs


def test_update_items_skips_macs_outside_allowlist():
    listed = FakeDevice(macaddr="AA-BB-CC-DD-EE-01", hostname="phone", ip="192.168.1.10", active=True)

    class Status:
        devices = [listed]

    class Hass:
        def __init__(self):
            self.bus = Mock()

    class Coord:
        def __init__(self):
            self.status = Status()
            self.offline_timeout_seconds = 0
            self.hass = Hass()

    coord = Coord()
    tracked = {}
    allowed = {"aa:bb:cc:dd:ee:01", "11:22:33:44:55:66"}
    update_items(coord, Mock(), tracked, allowed=allowed)
    assert list(tracked) == ["AA-BB-CC-DD-EE-01"]

    other = FakeDevice(macaddr="AA:BB:CC:DD:EE:02", hostname="guest", ip="192.168.1.11", active=True)
    new_listed = FakeDevice(
        macaddr="11:22:33:44:55:66", hostname="laptop", ip="192.168.1.12", active=True
    )
    coord.status.devices = [listed, new_listed, other]
    coord.hass.bus.fire.reset_mock()
    added = []
    update_items(coord, added.extend, tracked, allowed=allowed)

    assert "AA:BB:CC:DD:EE:02" not in tracked
    assert "11:22:33:44:55:66" in tracked
    assert [entity.mac_address for entity in added] == ["11:22:33:44:55:66"]
    assert [call.args[0] for call in coord.hass.bus.fire.call_args_list] == [
        "tplink_router_new_device"
    ]


def test_setup_entry_does_not_restore_clients_outside_the_allowlist():
    entry_id = "entry1"
    keep = "aa:bb:cc:dd:ee:01"
    drop = "aa:bb:cc:dd:ee:02"
    prefix = f"{entry_id}_{DOMAIN}_"

    class Entry:
        def __init__(self):
            self.entry_id = entry_id
            self.data = {
                "support_tracker": True,
                "tracker_as_device": False,
                CONF_TRACKER_ALLOWLIST: [keep],
            }

        def async_on_unload(self, _unsub):
            return None

    class Coord:
        unique_id = entry_id
        offline_timeout_seconds = 0
        mesh_nodes = []

        def __init__(self):
            self.status = SimpleNamespace(devices=[])
            self.hass = SimpleNamespace(bus=Mock())

        def async_add_listener(self, _cb):
            return lambda: None

    keep_entry = SimpleNamespace(domain="device_tracker", unique_id=f"{prefix}{keep}")
    drop_entry = SimpleNamespace(domain="device_tracker", unique_id=f"{prefix}AA-BB-CC-DD-EE-02")
    mesh_entry = SimpleNamespace(domain="device_tracker", unique_id=f"{prefix}mesh_{drop}")
    hass = SimpleNamespace(data={DOMAIN: {entry_id: Coord()}})
    added = []
    module = "custom_components.tplink_router.device_tracker"
    with patch(f"{module}.entity_registry.async_get", return_value=Mock()), patch(
        f"{module}.entity_registry.async_entries_for_config_entry",
        return_value=[keep_entry, drop_entry, mesh_entry],
    ):
        asyncio.run(async_setup_entry(hass, Entry(), added.extend))

    assert [entity.unique_id for entity in added] == [
        f"{prefix}{keep}",
        f"{prefix}mesh_{drop}",
    ]


def _registry_entry(domain, unique_id, entity_id, device_id, config_entry_id):
    return SimpleNamespace(
        domain=domain,
        unique_id=unique_id,
        entity_id=entity_id,
        device_id=device_id,
        config_entry_id=config_entry_id,
    )


def test_prune_removes_unlisted_clients_and_unlinks_empty_devices():
    entry_id = "entry"
    prefix = f"{entry_id}_{DOMAIN}_"
    keep = "aa:bb:cc:dd:ee:01"
    drop = "aa:bb:cc:dd:ee:02"
    blocked_mac = "aa:bb:cc:dd:ee:03"
    entries = [
        _registry_entry("device_tracker", f"{prefix}{keep}", "device_tracker.keep", "dev-keep", entry_id),
        _registry_entry(
            "device_tracker", f"{prefix}AA-BB-CC-DD-EE-02", "device_tracker.drop", "dev-drop", entry_id
        ),
        _registry_entry("sensor", f"{prefix}{drop}_rx_rate", "sensor.drop_rx", "dev-drop", entry_id),
        _registry_entry(
            "sensor", f"{prefix}{drop}_mesh_rx_rate_2g", "sensor.mesh_rate", "dev-mesh", entry_id
        ),
        _registry_entry("device_tracker", f"{prefix}mesh_{drop}", "device_tracker.mesh", "dev-mesh", entry_id),
        _registry_entry(
            "device_tracker", f"{prefix}{blocked_mac}", "device_tracker.blocked", "dev-blocked", entry_id
        ),
        _registry_entry(
            "switch", f"{prefix}blocked_{blocked_mac}", "switch.blocked", "dev-blocked", entry_id
        ),
        _registry_entry("sensor", f"{prefix}wifi_clients", "sensor.wifi_clients", "dev-router", entry_id),
        _registry_entry("sensor", "other", "sensor.other", "dev-drop", "other-entry"),
    ]
    removed = []

    class Registry:
        def async_remove(self, entity_id):
            removed.append(entity_id)

    def for_config_entry(_registry, config_entry_id):
        return [
            item for item in entries
            if item.config_entry_id == config_entry_id and item.entity_id not in removed
        ]

    def for_device(_registry, device_id, include_disabled_entities=False):
        assert include_disabled_entities is True
        return [
            item for item in entries
            if item.device_id == device_id and item.entity_id not in removed
        ]

    class DevReg:
        def __init__(self):
            self.updated = []

        def async_update_device(self, device_id, remove_config_entry_id=None):
            self.updated.append((device_id, remove_config_entry_id))

    dev_reg = DevReg()
    entry = SimpleNamespace(entry_id=entry_id, data={CONF_TRACKER_ALLOWLIST: [keep]})
    coordinator = SimpleNamespace(blocked_devices=[SimpleNamespace(macaddr="AA:BB:CC:DD:EE:03")])
    module = "custom_components.tplink_router.device_tracker"
    with patch(f"{module}.entity_registry.async_get", return_value=Registry()), patch(
        f"{module}.entity_registry.async_entries_for_config_entry", for_config_entry
    ), patch(
        f"{module}.entity_registry.async_entries_for_device", for_device
    ), patch(f"{module}.dr.async_get", return_value=dev_reg):
        async_prune_unlisted_clients(None, entry, coordinator)

    assert removed == ["device_tracker.drop", "sensor.drop_rx", "device_tracker.blocked"]
    assert dev_reg.updated == [("dev-drop", entry_id)]


def test_prune_keeps_every_client_when_allowlist_is_empty():
    entry = SimpleNamespace(entry_id="entry", data={})
    module = "custom_components.tplink_router.device_tracker"
    with patch(f"{module}.entity_registry.async_get") as get_reg:
        async_prune_unlisted_clients(None, entry, SimpleNamespace(blocked_devices=[]))
    get_reg.assert_not_called()


class _BandType:
    def __init__(self, band):
        self._band = band

    def get_type(self):
        return "wifi"

    def get_band(self):
        return self._band


def _wifi_client(band="2G", ap_name=None, networks=None):
    tracker = build_tracker()
    tracker.coordinator.wifi_passwords = networks
    device = FakeDevice(macaddr="AA:BB:CC:DD:EE:FF")
    device.type = _BandType(band)
    device.ap_name = ap_name
    tracker.device = device
    return tracker


def test_client_on_the_router_gets_the_channel_of_its_band():
    networks = {"host_2g": {"channel": 6}, "host_5g": {"channel": 149}}
    # No ap_name: mesh client collection off, or a non-mesh router.
    assert _wifi_client("2G", networks=networks).extra_state_attributes["channel"] == 6
    assert _wifi_client("5G", networks=networks).extra_state_attributes["channel"] == 149
    # Main node name with leading "*" from EasyMesh client collection.
    main = _wifi_client("5G", ap_name="*Archer AX72", networks=networks)
    assert main.extra_state_attributes["channel"] == 149


def test_no_channel_when_unknown_auto_wired_or_on_a_satellite():
    networks = {"host_2g": {"channel": 6}, "host_5g": {"channel": None}}
    assert "channel" not in _wifi_client("5G", networks=networks).extra_state_attributes
    assert "channel" not in _wifi_client("2G", networks=None).extra_state_attributes
    assert "channel" not in _wifi_client(None, networks=networks).extra_state_attributes
    assert "channel" not in _wifi_client("MLO", networks=networks).extra_state_attributes
    # Satellite only when mesh enrich set ap_name without a leading "*".
    satellite = _wifi_client("2G", ap_name="Deco X50 Hall", networks=networks)
    assert "channel" not in satellite.extra_state_attributes
