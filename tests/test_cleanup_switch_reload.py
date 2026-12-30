import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.tplink_router.cleanup_preferences import (
    CONF_CLEANUP_AUTOMATIC, CONF_CLEANUP_REDISCOVERY, async_cleanup_update_only,
    async_set_automatic_cleanup, async_set_rediscovery, cleanup_entry_metadata,
)


def setup():
    entry = SimpleNamespace(data={'host': 'router'}, options={}, pref_disable_polling=False,
                            pref_disable_new_entities=False, title='router', unique_id='mac',
                            version=1, minor_version=1)
    options = SimpleNamespace(rediscovery_allowed=True)
    engine = SimpleNamespace(options=options,
                             set_rediscovery_allowed=lambda value: setattr(options, 'rediscovery_allowed', value))
    rt = SimpleNamespace(automatic_enabled=False, engine=engine, notify_diagnostics=Mock())
    coordinator = SimpleNamespace(cleanup_runtime=rt, _lock=asyncio.Lock(), _should_stop_polling=lambda: False,
                                  cleanup_entry_data=dict(entry.data),
                                  cleanup_entry_metadata=cleanup_entry_metadata(entry))
    return entry, coordinator


@pytest.mark.parametrize('key,setter,values', [
    (CONF_CLEANUP_AUTOMATIC, async_set_automatic_cleanup, [True, False]),
    (CONF_CLEANUP_REDISCOVERY, async_set_rediscovery, [False, True]),
])
def test_listener_waits_for_setter_and_accepts_duplicate_callbacks(key, setter, values):
    async def scenario():
        entry, coordinator = setup()
        tasks = []

        def update(entry, *, data):
            entry.data = data
            # Eager execution must suspend at the existing lock before inspecting runtime state.
            tasks.append(asyncio.Task(async_cleanup_update_only(coordinator, entry),
                                      loop=asyncio.get_running_loop(), eager_start=True))
            assert not tasks[-1].done()

        hass = SimpleNamespace(config_entries=SimpleNamespace(async_update_entry=update))
        for value in values:
            await setter(hass, coordinator, entry, value)
            assert await tasks[-1] is True
            assert entry.data[key] is value
            assert await async_cleanup_update_only(coordinator, entry) is True
        assert len(tasks) == 2

    asyncio.run(scenario())


@pytest.mark.parametrize('change', ['host', 'options', 'polling', 'runtime_mismatch', 'stopping'])
def test_real_configuration_changes_still_reload(change):
    async def scenario():
        entry, coordinator = setup()
        if change == 'host':
            entry.data['host'] = 'another'
        elif change == 'options':
            entry.options['other'] = True
        elif change == 'polling':
            entry.pref_disable_polling = True
        elif change == 'runtime_mismatch':
            entry.data[CONF_CLEANUP_AUTOMATIC] = True
        else:
            coordinator._should_stop_polling = lambda: True
        assert await async_cleanup_update_only(coordinator, entry) is False

    asyncio.run(scenario())
