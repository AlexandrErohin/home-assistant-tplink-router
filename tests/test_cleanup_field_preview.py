from dataclasses import replace

from custom_components.tplink_router.cleanup_observation import PollEvidence, ProtectionRead
from custom_components.tplink_router.cleanup_preview import summarize_capture
from custom_components.tplink_router.cleanup_runtime import CleanupQualification
from test_cleanup_execution import MAC, SOURCE, setup, run


def test_raw_capture_reports_counts_but_never_qualifies_sources():
    source = replace(SOURCE, online=("00:11:22:33:44:55",), offline=(MAC, "00:11:22:33:44:66"),
                     mesh=ProtectionRead())
    assert summarize_capture(source) == {
        "status": "unqualified", "reported_online": 1, "reported_inactive": 2,
        "reported_local_mac_inactive": 1, "mesh_records": None,
        "reservation_records": 0, "blocked_records": 0,
    }
    assert summarize_capture(PollEvidence()) == {"status": "unavailable"}


def test_field_preview_cannot_invoke_engine_or_removal_and_clears_on_failure():
    rt, journal, poll, exists, _ = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    before = rt.engine.snapshot()
    run(rt.async_observe(poll))
    assert rt.preview["reported_local_mac_inactive"] == 1
    assert rt.status == "unqualified_observation"
    assert rt.engine.snapshot() == {**before, "offline_seconds": {}} and rt.evaluation is None
    assert exists and journal.data is None
    rt.registry_remove.assert_not_called()
    rt.refresh_evidence.assert_not_awaited()
    rt.persistence.async_save.assert_not_awaited()
    rt.invalidate()
    assert rt.preview is None
