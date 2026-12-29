from unittest.mock import Mock

from custom_components.tplink_router.cleanup_feedback import CleanupReport, format_report
from custom_components.tplink_router.cleanup_manual import async_request_cleanup
from custom_components.tplink_router.cleanup_runtime import CleanupQualification, cleanup_options
from test_cleanup_execution import run, setup
from test_cleanup_manual import coordinator


def test_unknown_count_is_not_zero():
    _, body = format_report(CleanupReport(True, "unqualified_observation", online=48, inactive=0, local_inactive=0))
    assert "could not be determined" in body and "Reported online: 48" in body
    assert "removal of 0" not in body


def test_known_simulation_counts_and_translations():
    for count in (0, 3):
        _, body = format_report(CleanupReport(True, "ok", count), {"simulation": "Simulation de {count} appareils"})
        assert body == f"Simulation de {count} appareils"
    _, body = format_report(CleanupReport(True, "ok", 2), {"simulation": "{bad_placeholder}"})
    assert "removal of 2" in body


def test_manual_snapshot_does_not_inherit_later_poll():
    rt, _, poll, _, _ = setup(simulation=True)
    rt.automatic_enabled = False
    coord = coordinator(rt)

    async def refresh():
        await rt.async_observe(poll)
        rt.invalidate()

    coord.async_refresh.side_effect = refresh
    report = run(async_request_cleanup(coord))
    assert report.candidates == 1 and report.simulation and rt.evaluation is None
    assert rt._manual_report is None


def test_manual_no_observation_does_not_return_stale_preview():
    rt, _, poll, _, _ = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    run(rt.async_observe(poll))
    assert rt.preview is not None
    report = run(async_request_cleanup(coordinator(rt)))
    assert report.status == "no_observation" and report.candidates is None and report.online is None


def test_field_preview_report_is_not_a_simulated_candidate_count():
    rt, _, poll, _, _ = setup(simulation=True, qualification=CleanupQualification())
    rt.field_preview = True
    coord = coordinator(rt)

    async def refresh():
        await rt.async_observe(poll)

    coord.async_refresh.side_effect = refresh
    report = run(async_request_cleanup(coord))
    assert report.candidates is None and report.inactive == 1 and report.removed == 0


def test_automatic_reports_only_removal_and_new_blocked_status():
    rt, _, poll, _, _ = setup()
    rt.notifier = Mock()
    run(rt.async_observe(poll))
    report = rt.notifier.call_args.args[0]
    assert report.removed == 1 and not report.simulation
    rt._block("pending_removal_review")
    run(rt.async_observe(poll))
    run(rt.async_observe(poll))
    assert rt.notifier.call_count == 2
    assert rt.notifier.call_args.args[0].status == "pending_removal_review"


def test_simulation_does_not_spam_automatic_notifications():
    rt, _, poll, _, _ = setup(simulation=True)
    rt.notifier = Mock()
    run(rt.async_observe(poll))
    assert rt.report().candidates == 1
    rt.notifier.assert_not_called()
    rt.notifier.side_effect = RuntimeError("notification error")
    rt.notify_report(rt.report())
    assert rt.status == "ok"


def test_rule2_legacy_setting_is_inert():
    assert not cleanup_options({"cleanup_rule2": True}).rule2
