import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.tplink_router.cleanup_preferences import (
    CONF_CLEANUP_REDISCOVERY, async_set_rediscovery, preserve_rediscovery, rediscovery_only_change,
)
from custom_components.tplink_router.cleanup_runtime import cleanup_options
from test_cleanup_execution import SOURCE, QUALIFIED, setup, run
from test_cleanup_recovery_discovery import MAC


def test_options_are_independent_and_simulation_is_forced():
    options = cleanup_options({"cleanup_rule1": False, "cleanup_rule2": True, "cleanup_simulation": False,
                               "cleanup_offline_seconds": 3600, CONF_CLEANUP_REDISCOVERY: False})
    assert not options.rule1 and not options.rule2 and options.simulation
    assert options.offline_seconds == 3600 and not options.rediscovery_allowed


def test_preserve_switch_when_options_submitted():
    assert preserve_rediscovery({"host": "router"}, {CONF_CLEANUP_REDISCOVERY: False}) == {
        "host": "router", CONF_CLEANUP_REDISCOVERY: False,
    }
    assert preserve_rediscovery({}, {}) == {CONF_CLEANUP_REDISCOVERY: True}


def test_skip_reload_only_for_isolated_setting_change():
    old = {"host": "router"}
    new = {**old, CONF_CLEANUP_REDISCOVERY: False}
    assert rediscovery_only_change(old, new)
    assert rediscovery_only_change(new, old)
    assert not rediscovery_only_change(old, old)
    assert not rediscovery_only_change(old, {**new, "host": "other"})


def test_switch_persists_without_router_request_or_timer_reset():
    runtime, _, _, _, _ = setup(simulation=True)
    entry = SimpleNamespace(data={"host": "router"})
    coordinator = SimpleNamespace(cleanup_runtime=runtime, _lock=asyncio.Lock(), _should_stop_polling=lambda: False)
    hass = Mock()
    hass.config_entries.async_update_entry.side_effect = lambda entry, *, data: setattr(entry, "data", data)
    before = runtime.engine.snapshot()
    run(async_set_rediscovery(hass, coordinator, entry, False))
    assert entry.data == {"host": "router", CONF_CLEANUP_REDISCOVERY: False}
    assert not runtime.engine.options.rediscovery_allowed
    assert runtime.engine.snapshot() == before
    runtime.refresh_evidence.assert_not_awaited()
    run(async_set_rediscovery(hass, coordinator, entry, False))
    hass.config_entries.async_update_entry.assert_called_once()


def test_switch_refuses_unavailable_runtime_and_storage_error():
    runtime, _, _, _, _ = setup(simulation=True)
    entry = SimpleNamespace(data={})
    coordinator = SimpleNamespace(cleanup_runtime=runtime, _lock=asyncio.Lock(), _should_stop_polling=lambda: True)
    hass = Mock()
    with pytest.raises(RuntimeError):
        run(async_set_rediscovery(hass, coordinator, entry, False))
    hass.config_entries.async_update_entry.assert_not_called()
    coordinator._should_stop_polling = lambda: False
    hass.config_entries.async_update_entry.side_effect = OSError("save failed")
    with pytest.raises(OSError):
        run(async_set_rediscovery(hass, coordinator, entry, False))
    assert runtime.engine.options.rediscovery_allowed


def test_online_diagnostic_requires_qualified_coverage_and_invalidates():
    runtime, _, poll, _, clock = setup(simulation=True)
    runtime.engine.record_confirmed_removal(MAC)
    runtime.engine.set_rediscovery_allowed(False)
    poll.evidence.return_value = replace(SOURCE, online=(MAC,), offline=())
    run(runtime.async_observe(poll))
    assert runtime.diagnostics.cleaned_clients == 1
    assert runtime.diagnostics.excluded_clients == 1
    assert runtime.diagnostics.excluded_online_clients is None
    runtime.qualification = replace(QUALIFIED, online_coverage=True)
    poll.evidence.return_value = replace(poll.evidence.return_value, online_coverage_qualified=True)
    clock.return_value += 1
    run(runtime.async_observe(poll))
    assert runtime.diagnostics.excluded_online_clients == 1
    listener = Mock()
    unsubscribe = runtime.add_diagnostic_listener(listener)
    runtime.invalidate()
    listener.assert_called_once()
    assert runtime.diagnostics.excluded_online_clients is None
    assert runtime.diagnostics.cleaned_clients == 1
    unsubscribe()
    runtime.invalidate()
    listener.assert_called_once()


def test_failed_exclusion_save_does_not_report_uncommitted_counts():
    runtime, _, poll, _, _ = setup(simulation=True)
    runtime.engine.record_confirmed_removal(MAC)
    runtime.persistence.async_save.side_effect = OSError("save failed")
    run(runtime.async_observe(poll))
    assert runtime.diagnostics.cleaned_clients == 0
    assert runtime.diagnostics.excluded_clients == 0
    assert runtime.diagnostics.excluded_online_clients is None
