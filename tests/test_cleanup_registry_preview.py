from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.tplink_router.cleanup_observation import ProtectionRead, RegistryEvidence
from custom_components.tplink_router.cleanup_preview import setup_router_mac, summarize_registry_comparison
from custom_components.tplink_router.cleanup_runtime import CleanupQualification
from test_cleanup_execution import CLIENT, MAC, ROUTER, SOURCE, run, setup

ROUTER_CLIENT = replace(CLIENT, mac=ROUTER, device_id="router", entity_ids=("sensor.router",), client_only=False)
OTHER = "06:11:22:33:44:55"
OTHER_CLIENT = replace(CLIENT, mac=OTHER, device_id="other", entity_ids=("device_tracker.other",))


def evidence(*clients):
    return RegistryEvidence("entry", (ROUTER_CLIENT, *clients), True, ROUTER)


def test_comparison_distinguishes_online_inactive_missing_and_protected():
    local_mesh = replace(CLIENT, mac="0a:11:22:33:44:55", device_id="mesh", restored_mesh=True,
                         entity_ids=("device_tracker.mesh",))
    source = replace(SOURCE, online=(MAC,), offline=(), reservations=ProtectionRead((OTHER,)))
    result = summarize_registry_comparison(source, evidence(CLIENT, OTHER_CLIENT, local_mesh), "entry")
    assert result == {"status": "unqualified", "known_client_devices": 2, "known_local_mac_clients": 2,
                      "known_local_mac_online": 1, "known_local_mac_inactive": 0, "known_local_mac_missing": 1,
                      "missing_local_mac_protected": 1, "missing_local_mac_without_observed_veto": 0,
                      "unknown_protection_sources": 0}


def test_unknown_clearance_not_eligibility():
    source = replace(SOURCE, offline=(MAC,), mesh=ProtectionRead())
    result = summarize_registry_comparison(source, evidence(CLIENT, replace(OTHER_CLIENT, referenced=None)), "entry")
    assert result["known_local_mac_inactive"] == 1
    assert result["known_local_mac_missing"] == 1
    assert result["missing_local_mac_without_observed_veto"] == 1
    assert result["unknown_protection_sources"] == 1 and result["status"] == "unqualified"


@pytest.mark.parametrize("registry", [RegistryEvidence("entry"), evidence(CLIENT, CLIENT),
                                       replace(evidence(CLIENT), entry_id="foreign"),
                                       replace(evidence(CLIENT), router_mac=OTHER),
                                       RegistryEvidence("entry", (CLIENT,), True, ROUTER)])
def test_invalid_registry_comparison_is_unknown(registry):
    assert summarize_registry_comparison(SOURCE, registry, "entry") == {"status": "unavailable"}


def test_setup_identity_uses_registered_router_not_entry_unique_id():
    coord = SimpleNamespace(status=SimpleNamespace(lan_macaddr=ROUTER),
                            device_info_kwargs={"identifiers": {("tplink_router", ROUTER)}})
    devices = Mock()
    devices.async_get_devices.return_value = [SimpleNamespace(config_entry_id="entry",
                                                               connections={("mac", ROUTER)})]
    assert setup_router_mac(coord, devices, "entry") == ROUTER
    coord.status.lan_macaddr = OTHER
    assert setup_router_mac(coord, devices, "entry") is None
    coord.status.lan_macaddr = ROUTER
    devices.async_get_devices.return_value = []
    assert setup_router_mac(coord, devices, "entry") is None


def test_field_comparison_does_not_authorize_decisions_or_writes():
    rt, journal, poll, exists, _ = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    rt.preview_registry = Mock(return_value=evidence(CLIENT, OTHER_CLIENT))
    run(rt.async_observe(poll))
    assert rt.preview["registry_comparison"]["known_local_mac_missing"] == 1
    assert rt.evaluation is None and rt.report().candidates is None
    assert exists and journal.data is None
    rt.registry_remove.assert_not_called()
    rt.persistence.async_save.assert_not_awaited()
    rt.preview_registry.side_effect = OSError("registry error")
    run(rt.async_observe(poll))
    assert rt.preview["registry_comparison"] == {"status": "unavailable"}
    assert rt.status == "unqualified_observation"
