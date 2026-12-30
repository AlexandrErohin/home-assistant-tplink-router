from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.tplink_router.cleanup_feedback import format_report
from custom_components.tplink_router.cleanup_observation import ProtectionRead, PollEvidence
from custom_components.tplink_router.cleanup_preview import FieldSimulation
from custom_components.tplink_router.cleanup_registry_delete import _customized
from custom_components.tplink_router.cleanup_runtime import CleanupQualification
from custom_components.tplink_router.client_cleanup import CleanupOptions
from test_cleanup_execution import CLIENT, MAC, ROUTER, SOURCE, run, setup
from test_cleanup_registry_preview import evidence, OTHER_CLIENT


def entity(**kwargs):
    fields = dict(domain="device_tracker", entity_category="diagnostic", name=None, icon=None,
                  area_id=None, labels=set(), aliases=set(), categories={}, disabled_by=None, hidden_by=None,
                  options={"conversation": {"should_expose": False}})
    return SimpleNamespace(**{**fields, **kwargs})


def device(**kwargs):
    return SimpleNamespace(**{**dict(name_by_user=None, area_id=None, labels=set(), disabled_by=None), **kwargs})


@pytest.mark.parametrize("item", [
    entity(), entity(domain="sensor"), entity(domain="device_tracker", entity_category=None),
])
def test_core_default_non_exposure_is_not_a_positive_customization(item):
    assert not _customized(device(), [item])


@pytest.mark.parametrize("item", [
    entity(options={"conversation": {"should_expose": True}}),
    entity(options={"conversation": {"should_expose": 0}}),
    entity(options={"conversation": {"should_expose": False, "other": True}}),
    entity(options={"conversation": {"should_expose": False}, "other": {}}),
    entity(domain="switch", entity_category=None), entity(name="My device"), entity(hidden_by="user"),
])
def test_other_options_and_user_customizations_still_protect(item):
    assert _customized(device(), [item])


def test_device_customization_still_protects():
    assert _customized(device(area_id="area"), [entity()])


def simulation():
    return FieldSimulation(CleanupOptions(rule1=True, simulation=False, offline_seconds=10), 20)


def sample():
    return replace(SOURCE, online=(ROUTER,), offline=())


def registry():
    return evidence(replace(CLIENT, customized=None, referenced=None))


def test_missing_duration_is_indicative_and_reconnect_resets_it():
    sim = simulation()
    assert sim.observe(sample(), registry(), "entry", 0) == {
        "status": "indicative", "candidates": 0, "waiting": 1, "longest_seconds": 0,
    }
    assert sim.observe(sample(), registry(), "entry", 10)["candidates"] == 0
    assert sim.observe(sample(), registry(), "entry", 11)["candidates"] == 1
    assert sim.observe(replace(sample(), online=(ROUTER, MAC)), registry(), "entry", 12)["waiting"] == 0
    result = sim.observe(sample(), registry(), "entry", 13)
    assert result["candidates"] == 0 and result["longest_seconds"] == 0


@pytest.mark.parametrize("change", [
    {"customized": True}, {"referenced": True}, {"owned_by_entry": None}, {"client_only": False},
    {"restored_mesh": True},
])
def test_positive_veto_or_unknown_identity_still_prevents_indicative_candidate(change):
    sim = simulation()
    reg = evidence(replace(CLIENT, **change))
    sim.observe(sample(), reg, "entry", 0)
    result = sim.observe(sample(), reg, "entry", 11)
    assert result["candidates"] == 0 and result["waiting"] == 0


@pytest.mark.parametrize("bad", [PollEvidence(), replace(SOURCE, online=()),
                                 replace(sample(), blocked=ProtectionRead())])
def test_incomplete_capture_resets_indicative_age(bad):
    sim = simulation()
    sim.observe(sample(), registry(), "entry", 0)
    assert sim.observe(bad, registry(), "entry", 11) == {"status": "unavailable"}
    assert sim.observe(sample(), registry(), "entry", 12)["longest_seconds"] == 0


def test_reservation_and_gap_prevent_candidate():
    sim = simulation()
    source = replace(sample(), reservations=ProtectionRead((MAC,)))
    sim.observe(source, registry(), "entry", 0)
    assert sim.observe(source, registry(), "entry", 11)["waiting"] == 0
    assert sim.observe(sample(), registry(), "entry", 32)["longest_seconds"] == 0


def test_runtime_shadow_report_is_not_real_eligibility_and_never_mutates():
    rt, journal, poll, exists, clock = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    rt.preview_registry = Mock(return_value=evidence(CLIENT, OTHER_CLIENT))
    rt.field_simulation = FieldSimulation(rt.engine.options, rt.engine.max_gap_seconds)
    poll.evidence.return_value = sample()
    clock.return_value = 0
    run(rt.async_observe(poll))
    clock.return_value = 11
    run(rt.async_observe(poll))
    report = rt.report()
    assert report.candidates is None and report.indicative_candidates == 2 and report.simulation
    assert rt.evaluation is None and rt.engine.snapshot()["offline_seconds"] == {}
    assert journal.data is None and exists and not rt.qualification.live
    rt.registry_remove.assert_not_called()
    rt.refresh_evidence.assert_not_awaited()
    rt.persistence.async_save.assert_not_awaited()
    _, body = format_report(report)
    assert "Indicative simulation of removal of 2" in body and "Assuming complete" in body
    rt.invalidate()
    clock.return_value = 12
    run(rt.async_observe(poll))
    assert rt.report().indicative_candidates == 0
