import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.tplink_router.cleanup_cycle import ProtectionRecovery
from custom_components.tplink_router.cleanup_observation import PollCapture
from custom_components.tplink_router.coordinator import collect_status


LOGGER = logging.getLogger(__name__)
ROUTER = "00:00:5e:00:53:01"
CLIENT = "02:11:22:33:44:55"


def router():
    obj = Mock(spec=["get_status", "get_mesh_nodes", "get_ipv4_reservations", "get_blocked_devices", "get_lte_status"])
    obj.get_status.return_value = SimpleNamespace(lan_macaddr=ROUTER, devices=[])
    obj.get_mesh_nodes.return_value = []
    obj.get_ipv4_reservations.return_value = []
    obj.get_blocked_devices.return_value = [SimpleNamespace(macaddr=CLIENT)]
    return obj


def collect(obj, capture, *, enabled=True, lte=None):
    previous_blocked = [SimpleNamespace(macaddr=CLIENT)] if enabled else None
    return collect_status(
        obj, lte, None, None, None, None, [] if enabled else None, LOGGER,
        mesh_nodes=[] if enabled else None, blocked_devices=previous_blocked, cleanup_capture=capture,
    )


def test_capture_preserves_payload_and_request_count():
    original, instrumented = router(), router()
    capture = PollCapture()
    assert collect(original, None) == collect(instrumented, capture)
    assert original.mock_calls == instrumented.mock_calls
    observed = capture.evidence(session_ok=True, qualified=True)
    assert observed.status_reliable and observed.mesh.macs == () and observed.reservations.macs == ()
    assert observed.blocked.macs == (CLIENT,)


def test_failed_optional_reads_do_not_look_fresh():
    obj, capture = router(), PollCapture()
    collect(obj, capture)
    obj.get_mesh_nodes.side_effect = OSError("mesh unavailable")
    obj.get_ipv4_reservations.side_effect = OSError("reservations unavailable")
    obj.get_blocked_devices.side_effect = OSError("blacklist unavailable")
    result = collect(obj, capture)
    assert result[8] == [] and result[7] == []
    assert result[12][0].macaddr == CLIENT
    observed = capture.evidence(session_ok=True, qualified=True)
    assert observed.status_reliable
    assert observed.mesh.macs is None and observed.reservations.macs is None and observed.blocked.macs is None
    assert obj.get_blocked_devices.call_count == 2


def test_skipped_unsupported_or_interrupted_poll_never_reuses_previous_evidence():
    obj, capture = router(), PollCapture()
    collect(obj, capture)
    collect(obj, capture, enabled=False)
    observed = capture.evidence(session_ok=True, qualified=True)
    assert observed.mesh.macs is None and observed.reservations.macs is None and observed.blocked.macs is None
    obj.get_mesh_nodes.side_effect = NotImplementedError
    assert collect(obj, capture)[8] is None
    assert capture.evidence(session_ok=True, qualified=True).mesh.macs is None
    assert not capture.evidence(session_ok=False, qualified=True).status_reliable
    obj.get_lte_status.side_effect = OSError("required read failed")
    with pytest.raises(OSError):
        collect(obj, capture, lte=object())
    assert not capture.evidence(session_ok=True, qualified=True).status_reliable


def test_missing_reservations_recover_in_same_normal_poll_without_extra_session():
    obj, capture = router(), PollCapture()
    recovery = ProtectionRecovery()
    obj.get_ipv4_reservations.side_effect = [OSError("probe failed"), [SimpleNamespace(macaddr=CLIENT)]]
    for _ in range(3):
        result = collect_status(obj, None, None, None, None, None, None, LOGGER,
                                cleanup_capture=capture, protection_recovery=recovery)
        assert result[7] is None
        assert capture.evidence(session_ok=True, qualified=True).reservations.macs is None
    result = collect_status(obj, None, None, None, None, None, None, LOGGER,
                            cleanup_capture=capture, protection_recovery=recovery)
    assert result[7][0].macaddr == CLIENT
    assert capture.evidence(session_ok=True, qualified=True).reservations.macs == (CLIENT,)
    assert obj.get_ipv4_reservations.call_count == 2


def test_explicit_reservation_option_off_stays_off_during_recovery():
    obj, capture = router(), PollCapture()
    collect_status(obj, None, None, None, None, None, None, LOGGER,
                   cleanup_capture=capture, protection_recovery=ProtectionRecovery(),
                   support_dhcp_reservations=False)
    obj.get_ipv4_reservations.assert_not_called()
    assert capture.evidence(session_ok=True, qualified=True).reservations.macs is None
