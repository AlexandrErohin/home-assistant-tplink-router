from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.tplink_router.cleanup_manual import CleanupRequestError, async_request_cleanup
from custom_components.tplink_router.cleanup_runtime import CleanupQualification
from test_cleanup_execution import run, setup


def coordinator(runtime):
    return SimpleNamespace(cleanup_runtime=runtime, scan_stopped_at=None,
                           _should_stop_polling=Mock(return_value=False), async_refresh=AsyncMock(),
                           last_update_success=True)


@pytest.mark.parametrize("rule1,rule2", [(True, False), (False, True), (True, True)])
def test_manual_button_requests_normal_poll_without_bypassing_gates(rule1, rule2):
    runtime, journal, _, exists, _ = setup(simulation=True, qualification=CleanupQualification())
    runtime.engine.options = replace(runtime.engine.options, rule1=rule1, rule2=rule2)
    coord = coordinator(runtime)
    before = runtime.engine.snapshot()
    run(async_request_cleanup(coord))
    coord.async_refresh.assert_awaited_once_with()
    assert runtime.engine.snapshot() == before and journal.data is None and exists
    runtime.registry_remove.assert_not_called()
    runtime.refresh_evidence.assert_not_awaited()
    assert runtime.engine.options.simulation and not runtime.qualification.live


@pytest.mark.parametrize("condition", ["disabled", "paused", "stopping", "missing", "suspended"])
def test_manual_button_refuses_invalid_lifecycle_or_disabled_rules(condition):
    runtime, _, _, _, _ = setup(simulation=True)
    coord = coordinator(runtime)
    if condition == "disabled":
        runtime.engine.options = replace(runtime.engine.options, rule1=False, rule2=False)
    elif condition == "paused":
        coord.scan_stopped_at = object()
    elif condition == "stopping":
        coord._should_stop_polling.return_value = True
    elif condition == "missing":
        coord.cleanup_runtime = None
    else:
        runtime._block("pending_removal_review")
    with pytest.raises(CleanupRequestError):
        run(async_request_cleanup(coord))
    coord.async_refresh.assert_not_awaited()
    runtime.registry_remove.assert_not_called()


def test_manual_request_does_not_swallow_refresh_failure():
    runtime, _, _, _, _ = setup(simulation=True)
    coord = coordinator(runtime)
    coord.async_refresh.side_effect = OSError("poll failure")
    with pytest.raises(OSError):
        run(async_request_cleanup(coord))
