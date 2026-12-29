import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.tplink_router.cleanup_manual import CleanupRequestError, async_request_cleanup
from custom_components.tplink_router.cleanup_preferences import (
    CONF_CLEANUP_AUTOMATIC, CONF_CLEANUP_REDISCOVERY, async_set_automatic_cleanup,
    cleanup_switches_only_change, preserve_cleanup_switches,
)
from test_cleanup_execution import MAC, run, setup
from test_cleanup_manual import coordinator


def test_automatic_off_tracks_age_but_manual_can_remove():
    rt, journal, poll, exists, clock = setup()
    rt.automatic_enabled = False
    run(rt.async_observe(poll))
    assert rt.engine.snapshot()['offline_seconds'][MAC] == 11
    assert exists and journal.data is None
    coord = coordinator(rt)

    async def refresh():
        await rt.async_observe(poll)

    coord.async_refresh.side_effect = refresh
    clock.return_value = 12
    run(async_request_cleanup(coord))
    assert not exists and journal.data == {} and not rt.automatic_enabled
    assert rt._manual_task is None


def test_manual_permission_is_not_shared_with_other_tasks():
    rt, journal, poll, exists, _ = setup()
    rt.automatic_enabled = False
    coord = coordinator(rt)

    async def refresh():
        assert rt.manual_request_active
        await asyncio.create_task(rt.async_observe(poll))
        with pytest.raises(CleanupRequestError):
            await asyncio.create_task(async_request_cleanup(coord))
        assert exists and journal.data is None

    coord.async_refresh.side_effect = refresh
    run(async_request_cleanup(coord))
    assert rt._manual_task is None


def test_manual_cancel_clears_scope():
    rt, _, _, _, _ = setup()
    coord = coordinator(rt)
    coord.async_refresh.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        run(async_request_cleanup(coord))
    assert rt._manual_task is None


def test_manual_refresh_failure_reported():
    rt, _, _, _, _ = setup()
    coord = coordinator(rt)
    coord.last_update_success = False
    with pytest.raises(CleanupRequestError):
        run(async_request_cleanup(coord))
    assert rt._manual_task is None


def test_manual_still_simulates_when_automatic_off():
    rt, journal, poll, exists, _ = setup(simulation=True)
    rt.automatic_enabled = False
    coord = coordinator(rt)

    async def refresh():
        await rt.async_observe(poll)

    coord.async_refresh.side_effect = refresh
    run(async_request_cleanup(coord))
    assert exists and journal.data is None
    rt.registry_remove.assert_not_called()


def test_switch_preserves_age_and_other_preferences():
    rt, _, poll, _, _ = setup(simulation=True)
    coord = SimpleNamespace(cleanup_runtime=rt, _lock=asyncio.Lock(), _should_stop_polling=lambda: False)
    entry = SimpleNamespace(data={CONF_CLEANUP_REDISCOVERY: False, 'host': 'router'})
    hass = Mock()
    hass.config_entries.async_update_entry.side_effect = lambda entry, *, data: setattr(entry, 'data', data)
    run(rt.async_observe(poll))
    before = rt.engine.snapshot()
    run(async_set_automatic_cleanup(hass, coord, entry, False))
    run(async_set_automatic_cleanup(hass, coord, entry, True))
    assert entry.data == {CONF_CLEANUP_REDISCOVERY: False, CONF_CLEANUP_AUTOMATIC: True, 'host': 'router'}
    assert rt.engine.snapshot() == before and rt.automatic_enabled
    rt.refresh_evidence.assert_not_awaited()


def test_switch_save_failure_does_not_change_runtime():
    rt, _, _, _, _ = setup()
    coord = SimpleNamespace(cleanup_runtime=rt, _lock=asyncio.Lock(), _should_stop_polling=lambda: False)
    entry = SimpleNamespace(data={CONF_CLEANUP_AUTOMATIC: True})
    hass = Mock()
    hass.config_entries.async_update_entry.side_effect = OSError('save failed')
    with pytest.raises(OSError):
        run(async_set_automatic_cleanup(hass, coord, entry, False))
    assert rt.automatic_enabled


def test_switch_preferences_preserved_and_only_switch_changes_skip_reload():
    old = {'host': 'router'}
    new = preserve_cleanup_switches(old, {CONF_CLEANUP_AUTOMATIC: True, CONF_CLEANUP_REDISCOVERY: False})
    assert new == {**old, CONF_CLEANUP_AUTOMATIC: True, CONF_CLEANUP_REDISCOVERY: False}
    assert preserve_cleanup_switches({}, {})[CONF_CLEANUP_AUTOMATIC] is False
    assert cleanup_switches_only_change(old, new)
    assert not cleanup_switches_only_change(old, old)
    assert not cleanup_switches_only_change(old, {**new, 'host': 'new'})
