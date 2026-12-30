from dataclasses import replace
from types import SimpleNamespace

import pytest

from custom_components.tplink_router.client_cleanup import CleanupEngine, CleanupOptions
from custom_components.tplink_router.cleanup_observation import (
    PollCapture,
    PollEvidence,
    ProtectionRead,
    RegistryClient,
    RegistryEvidence,
    build_observation,
)
from custom_components.tplink_router.cleanup_removal import prepare_removal


MAC = "02:11:22:33:44:55"
OTHER = "06:11:22:33:44:55"
ROUTER = "00:00:5e:00:53:01"
ENTRY = "entry-a"
EMPTY = ProtectionRead(())
CLIENT = RegistryClient(MAC, "device-a", True, True, False, False, False, ("device_tracker.client",))
REGISTRY = RegistryEvidence(ENTRY, (CLIENT,), True, ROUTER)


def row(mac=MAC, active=False):
    return SimpleNamespace(macaddr=mac, active=active)


def poll(*rows, qualified=True, **overrides):
    args = {"mesh": EMPTY, "reservations": EMPTY, "blocked": EMPTY, **overrides}
    status = SimpleNamespace(lan_macaddr=ROUTER, devices=list(rows))
    return PollEvidence.from_status(status, qualified=qualified, **args)


def evidence(source, registry=REGISTRY):
    return build_observation(source, registry, entry_id=ENTRY)


def candidate(source=None, *, simulation=False):
    subject = CleanupEngine(CleanupOptions(rule1=True, simulation=simulation, offline_seconds=10), max_gap_seconds=20)
    observed = evidence(source if source is not None else poll(row()))
    subject.observe(observed.observation, now=0)
    decision = subject.observe(observed.observation, now=11).decisions[0]
    return subject, decision, observed


def test_normalized_explicit_inactive_and_active():
    obs = evidence(poll(row("02-11-22-33-44-55"), row(OTHER, True))).observation
    assert obs.reliable and obs.protection_complete
    assert obs.known == (MAC,)
    assert obs.offline == (MAC,)
    assert obs.online == (OTHER,)
    assert obs.protected == (ROUTER,)


def test_absence_from_status_never_means_offline():
    subject, decision, _ = candidate(poll())
    assert decision.reason == "offline_unconfirmed"
    assert not decision.candidate
    assert subject.snapshot()["offline_seconds"] == {}


@pytest.mark.parametrize("rows", [
    [row(MAC), row("021122334455")], [row(MAC), row(MAC, True)],
    [row("bad")], [row(active=None)], [row(active=0)],
    [row("00:00:00:00:00:00")], [row("03:11:22:33:44:55")],
])
def test_invalid_or_duplicate_status_rejected(rows):
    assert not evidence(poll(*rows)).observation.reliable


def test_unqualified_success_does_not_authorize_decision():
    subject, _, _ = candidate()
    result = subject.observe(evidence(poll(row(), qualified=False)).observation, now=12)
    assert result.status == "unreliable_observation"
    assert subject.snapshot()["offline_seconds"] == {}


@pytest.mark.parametrize("source", ["mesh", "reservations", "blocked"])
def test_unknown_protection_fails_closed_even_after_threshold(source):
    _, decision, observed = candidate(poll(row(), **{source: ProtectionRead()}))
    assert decision.reason == "protection_unknown"
    assert observed.observation.protection_complete is False
    assert ROUTER in observed.observation.protected


@pytest.mark.parametrize("source, reason", [("mesh", "mesh"), ("reservations", "reservation"), ("blocked", "blocked")])
def test_known_protection_has_priority_even_if_another_source_is_unknown(source, reason):
    unknown = "blocked" if source != "blocked" else "mesh"
    _, decision, observed = candidate(poll(row(), **{source: ProtectionRead((MAC,)), unknown: ProtectionRead()}))
    assert decision.reason == "protected"
    assert (MAC, reason) in observed.reasons


def test_empty_protection_read_is_not_failed_read():
    assert ProtectionRead.from_rows([]) == EMPTY
    for rows in (None, [row("bad")], [SimpleNamespace()], "not-a-list"):
        assert ProtectionRead.from_rows(rows).macs is None
    assert ProtectionRead.from_rows([row(MAC), row("021122334455")]).macs == (MAC,)


@pytest.mark.parametrize("registry", [
    replace(REGISTRY, entry_id="entry-b"), replace(REGISTRY, complete=False),
    replace(REGISTRY, router_mac=None), replace(REGISTRY, router_mac=OTHER),
    replace(REGISTRY, clients=(CLIENT, replace(CLIENT, device_id="device-b"))),
    replace(REGISTRY, clients=(CLIENT, replace(CLIENT, mac=OTHER))),
    replace(REGISTRY, clients=(CLIENT, replace(CLIENT, mac=OTHER, device_id="device-b"))),
])
def test_registry_scope_and_ambiguity(registry):
    assert not evidence(poll(row()), registry).observation.reliable


@pytest.mark.parametrize("field, value, reason", [
    ("owned_by_entry", False, "shared_or_foreign_device"), ("client_only", False, "non_client_entities"),
    ("restored_mesh", True, "restored_mesh"), ("customized", True, "customized"),
    ("referenced", True, "referenced"), ("referenced", None, "registry_safety_unknown"),
    ("entity_ids", (), "registry_safety_unknown"),
])
def test_registry_protection_and_uncertainty(field, value, reason):
    observed = evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, **{field: value}),)))
    subject = CleanupEngine(CleanupOptions(rule1=True, offline_seconds=10), max_gap_seconds=20)
    subject.observe(observed.observation, now=0)
    decision = subject.observe(observed.observation, now=11).decisions[0]
    assert not decision.candidate
    if reason == "registry_safety_unknown":
        assert decision.reason == "protection_unknown"
        assert observed.observation.uncertain == (MAC,)
        assert MAC not in observed.observation.protected
    else:
        assert decision.reason == "protected"
        assert (MAC, reason) in observed.reasons


def test_unknown_registry_safety_does_not_release_excluded_client():
    subject, decision, _ = candidate()
    subject.record_removed(decision)
    subject.set_rediscovery_allowed(False)
    uncertain = replace(REGISTRY, clients=(replace(CLIENT, referenced=None),))
    subject.observe(evidence(poll(row(MAC, True)), uncertain).observation, now=12)
    assert subject.is_suppressed(MAC)
    subject.observe(evidence(poll(row(MAC, True), blocked=ProtectionRead((MAC,)), mesh=ProtectionRead())).observation,
                    now=13)
    assert not subject.is_suppressed(MAC)


def test_preflight_returns_only_exact_device_and_entities():
    subject, decision, observed = candidate()
    plan = prepare_removal(decision, subject, observed, evidence(poll(row())), entry_id=ENTRY)
    assert plan is not None
    assert (plan.entry_id, plan.mac, plan.device_id, plan.entity_ids) == (
        ENTRY, MAC, CLIENT.device_id, CLIENT.entity_ids
    )
    assert subject.diagnostics.cleaned_clients == 0


@pytest.mark.parametrize("fresh", [
    evidence(poll(row(MAC, True))), evidence(poll()), evidence(poll(row(), blocked=ProtectionRead((MAC,)))),
    evidence(poll(row(), mesh=ProtectionRead())), evidence(poll(row(), qualified=False)),
    evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, entity_ids=("sensor.new",)),))),
    evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, device_id="other"),))),
    evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, referenced=True),))),
    evidence(poll(row()), replace(REGISTRY, clients=(replace(CLIENT, referenced=None),))),
])
def test_preflight_vetoes_changed_evidence(fresh):
    subject, decision, observed = candidate()
    assert prepare_removal(decision, subject, observed, fresh, entry_id=ENTRY) is None


def test_preflight_vetoes_stale_simulation_and_foreign_entry():
    subject, decision, observed = candidate()
    assert prepare_removal(decision, subject, observed, observed, entry_id="entry-b") is None
    subject.observe(observed.observation, now=12)
    assert prepare_removal(decision, subject, observed, observed, entry_id=ENTRY) is None
    simulated, proposal, snapshot = candidate(simulation=True)
    assert prepare_removal(proposal, simulated, snapshot, snapshot, entry_id=ENTRY) is None


def test_qualified_online_coverage_can_establish_r1_offline_not_r2_inventory():
    subject, decision, observed = candidate(poll(online_coverage_qualified=True))
    assert decision.live_candidate
    assert observed.observation.offline == (MAC,)
    assert not observed.observation.online
    assert subject.observe(observed.observation, now=12).rule2_status == "disabled"
    with_r2 = CleanupEngine(CleanupOptions(rule2=True), max_gap_seconds=20)
    assert with_r2.observe(observed.observation, now=0).rule2_status == "inventory_unqualified"
    assert evidence(poll(row(MAC, True), online_coverage_qualified=True)).observation.offline == ()


def test_poll_capture_distinguishes_fallback_from_fresh_results():
    capture = PollCapture()
    status = SimpleNamespace(lan_macaddr=ROUTER, devices=[row()])
    calls = []
    rows = [row(OTHER)]

    def successful():
        calls.append("read")
        return rows

    def failed():
        raise OSError("read failed")

    assert capture.read("mesh", successful) is rows
    assert calls == ["read"]
    assert capture.read("reservations", list) == []
    with pytest.raises(OSError):
        capture.read("mesh", failed)
    assert not capture.evidence(session_ok=True, qualified=True).status_reliable
    capture.complete(status)
    result = capture.evidence(session_ok=True, qualified=True)
    assert result.status_reliable
    assert result.mesh.macs is None and result.blocked.macs is None
    assert result.reservations == EMPTY
    assert not capture.evidence(session_ok=False, qualified=True).status_reliable
    assert not capture.evidence(session_ok=True, qualified=False).status_reliable
    capture.reset()
    assert not capture.evidence(session_ok=True, qualified=True).status_reliable
    capture.complete(status)
    assert capture.evidence(session_ok=True, qualified=True).reservations.macs is None


def test_capture_freezes_rows_before_discovery_can_change_them():
    capture = PollCapture()
    device = row()
    status = SimpleNamespace(lan_macaddr=ROUTER, devices=[device])
    capture.complete(status)
    device.active = True
    status.devices.clear()
    assert capture.evidence(session_ok=True, qualified=True).offline == (MAC,)
