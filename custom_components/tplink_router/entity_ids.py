"""Stable English object_ids for entity_id suggestion (FR24 #265 pattern).

Display names are localized via ``translation_key`` + ``translations/*.json``.
``suggested_object_id`` is pinned to the historical English ``name`` so new
installs keep English entity_ids even when the HA server language is e.g. de/fr.

Existing entities are not renamed by Home Assistant; only new registrations
use these suggestions.
"""

from __future__ import annotations

from typing import Any

# translation_key -> English name previously passed as EntityDescription.name.
# HA slugifies this (with the device name) into the entity_id.
STABLE_ENTITY_OBJECT_IDS: dict[str, str] = {
    "guest_wifi_clients_total": "Total guest wifi clients",
    "wifi_clients_total": "Total main wifi clients",
    "wired_clients_total": "Total wired clients",
    "iot_clients_total": "Total IoT clients",
    "clients_total": "Total clients",
    "cpu_used": "CPU used",
    "memory_used": "Memory used",
    "conn_type": "Connection Type",
    "wan_ipv4_uptime": "WAN Uptime",
    "wan_ipv4_addr": "WAN IPv4 Address",
    "lan_ipv4_addr": "LAN IPv4 Address",
    "wan_ipv6_enabled": "WAN IPv6 Enabled",
    "wan_ipv6_addr": "WAN IPv6 Address",
    "internet_status": "Internet status",
    "lte_enabled": "LTE Enabled",
    "lte_connect_status": "LTE Connection Status",
    "lte_network_type": "LTE Network Type",
    "lte_network_type_info": "LTE Network Type Info",
    "lte_sim_status": "LTE SIM Status",
    "lte_sim_status_info": "LTE SIM Status Info",
    "lte_total_statistics": "LTE Total Statistics",
    "lte_cur_rx_speed": "LTE Current RX Speed",
    "lte_cur_tx_speed": "LTE Current TX Speed",
    "lte_sms_unread_count": "Unread SMS",
    "lte_sig_level": "LTE Signal Level",
    "lte_rsrp": "LTE RSRP",
    "lte_rsrq": "LTE RSRQ",
    "lte_snr": "LTE SNR",
    "lte_isp_name": "LTE ISP Name",
    "cell_active_bands": "Active Bands",
    "cell_nr_band": "NR Band",
    "cell_nr_arfcn": "NR-ARFCN",
    "cell_nr_dl_bandwidth": "NR DL Bandwidth",
    "cell_nr_dl_freq": "NR DL Frequency",
    "cell_nr_dl_mod": "NR DL Modulation",
    "cell_nr_ul_mod": "NR UL Modulation",
    "cell_nr_cqi": "NR CQI",
    "cell_nr_ri": "NR RI",
    "cell_nr_num_rbs": "NR Resource Blocks",
    "cell_nr_pci": "NR PCI",
    "cell_nr_cell_id": "NR Cell ID",
    "cell_lte_anchor_band": "LTE Anchor Band",
    "cell_lte_anchor_arfcn": "LTE Anchor E-ARFCN",
    "cell_lte_anchor_dl_bandwidth": "LTE Anchor DL Bandwidth",
    "cell_lte_anchor_dl_freq": "LTE Anchor DL Frequency",
    "cell_lte_anchor_rsrp": "LTE Anchor RSRP",
    "cell_lte_anchor_rsrq": "LTE Anchor RSRQ",
    "cell_lte_anchor_pci": "LTE Anchor PCI",
    "cell_lte_anchor_cell_id": "LTE Anchor Cell ID",
    "cell_lte_ca_band": "LTE CA Band",
    "cell_lte_ca_arfcn": "LTE CA E-ARFCN",
    "cell_lte_ca_dl_bandwidth": "LTE CA DL Bandwidth",
    "cell_lte_ca_dl_freq": "LTE CA DL Frequency",
    "cell_lte_ca_rsrp": "LTE CA RSRP",
    "cell_lte_ca_rsrq": "LTE CA RSRQ",
    "openvpn_clients_total": "Total OpenVPN clients",
    "pptpvpn_clients_total": "Total PPTP clients",
    "dhcp_reservations": "DHCP Reservations",
    "mesh_signal_2g": "Backhaul signal 2.4GHz",
    "mesh_signal_5g": "Backhaul signal 5GHz",
    "mesh_rx_rate_2g": "Backhaul RX rate 2.4GHz",
    "mesh_tx_rate_2g": "Backhaul TX rate 2.4GHz",
    "mesh_rx_rate_5g": "Backhaul RX rate 5GHz",
    "mesh_tx_rate_5g": "Backhaul TX rate 5GHz",
    "mesh_internet_status": "Internet status",
    "mesh_client_num": "Connected clients",
    "repeater_2g_rx_rate": "Repeater RX rate 2.4GHz",
    "repeater_2g_tx_rate": "Repeater TX rate 2.4GHz",
    "repeater_5g_rx_rate": "Repeater RX rate 5GHz",
    "repeater_5g_tx_rate": "Repeater TX rate 5GHz",
    "repeater_2g_rssi": "Repeater signal 2.4GHz",
    "repeater_5g_rssi": "Repeater signal 5GHz",
    "wifi_clients": "Wi-Fi clients",
    "wifi_client_band": "Wi-Fi band",
    "wifi_client_rx_rate": "Wi-Fi RX link rate",
    "wifi_client_tx_rate": "Wi-Fi TX link rate",
    "wifi_client_signal": "Wi-Fi RSSI",
    "wifi_client_packets_sent": "Packets sent",
    "wifi_client_packets_received": "Packets received",
    "wifi_client_online_time": "Online time",
    # One translation_key covers many entities; the object_id still needs the
    # instance (port number, VPN name) from the placeholder.
    "port_connectivity": "Port {port} connectivity",
    "port_link_speed": "Port {port} link speed",
    "wifi_password": "{network} Wi-Fi password",
    "wifi_guest_24g": "Guest WIFI 2.4G",
    "wifi_guest_5g": "Guest WIFI 5G",
    "wifi_guest_6g": "Guest WIFI 6G",
    "wifi_24g": "WIFI 2.4G",
    "wifi_5g": "WIFI 5G",
    "wifi_6g": "WIFI 6G",
    "wifi_mlo_24g": "WIFI MLO 2.4G",
    "wifi_mlo_5g": "WIFI MLO 5G",
    "wifi_mlo_6g": "WIFI MLO 6G",
    "iot_24g": "IoT WIFI 2.4G",
    "iot_5g": "IoT WIFI 5G",
    "iot_6g": "IoT WIFI 6G",
    "openvpn": "VPN Server - OpenVPN",
    "pptpvpn": "VPN Server - PPTP",
    "ipsec": "VPN Server - IPSec",
    "vpn_client": "VPN Client",
    "lan_ipv4_dhcp_enable": "LAN IPv4 DHCP Server",
    "ewan_connect": "E-WAN connect",
    "access_control": "Access Control",
    "led": "LED",
    "scanning": "Router data fetching",
    "cleanup_run": "Clean up clients",
    "cleanup_automatic_enabled": "Automatic client cleanup",
    "cleanup_cleaned_clients": "Cleaned clients",
    "cleanup_excluded_clients": "Excluded clients",
    "cleanup_excluded_online_clients": "Excluded clients currently online",
    "cleanup_rediscovery_allowed": "Allow rediscovery of removed clients",
    "blocked": "Blocked",
    "vpn_server": "VPN Server {name}",
    "vpn_device": "VPN Routing {name}",
    "reboot": "Reboot",
}


class TPLinkStableObjectIdMixin:
    """Pin English ``suggested_object_id`` while names come from translations.

    Set ``_stable_object_id`` for dynamic instances (ports, VPN server/device).
    Otherwise the value is looked up from ``STABLE_ENTITY_OBJECT_IDS`` by
    ``translation_key``.
    """

    _stable_object_id: str | None = None

    @property
    def suggested_object_id(self) -> str | None:
        if self._stable_object_id is not None:
            return self._stable_object_id
        key = getattr(self, "translation_key", None)
        if key is not None:
            return STABLE_ENTITY_OBJECT_IDS.get(key)
        return None


def stable_object_id(key: str, **placeholders: Any) -> str:
    template = STABLE_ENTITY_OBJECT_IDS[key]
    return template.format(**placeholders) if placeholders else template
