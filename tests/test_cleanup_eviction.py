from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from custom_components.tplink_router.cleanup_discovery import client_discovery_allowed
from custom_components.tplink_router.cleanup_platforms import (
    CleanupPlatformCaches, platform_entities_absent, register_client_cache,
)
from test_cleanup_execution import CLIENT, MAC, SOURCE, run, setup
from test_cleanup_recovery_discovery import OTHER, PLAN, coordinator


def test_cache_eviction_matches_normalized_mac_only_and_unregisters():
    caches = CleanupPlatformCaches()
    trackers = {MAC.replace(':', '-'): object(), OTHER: object()}
    switches = {MAC: object(), OTHER: object()}
    sensors = {(MAC, 'rssi'), (MAC, 'band'), (OTHER, 'band')}
    caches.register(trackers)
    unregister = caches.register(switches)
    caches.register(sensors)
    unregister()
    caches.forget(MAC)
    assert list(trackers) == [OTHER]
    assert set(switches) == {MAC, OTHER}
    assert sensors == {(OTHER, 'band')}


def test_registration_is_entry_local_and_unload_unregisters():
    one = SimpleNamespace(cleanup_platform_caches=CleanupPlatformCaches())
    two = SimpleNamespace(cleanup_platform_caches=CleanupPlatformCaches())
    a, b = {MAC}, {MAC}
    entry = Mock()
    register_client_cache(one, entry, a)
    register_client_cache(two, Mock(), b)
    one.cleanup_platform_caches.forget(MAC)
    assert not a and b == {MAC}
    a.add(MAC)
    entry.async_on_unload.call_args.args[0]()
    one.cleanup_platform_caches.forget(MAC)
    assert a == {MAC}


def test_platform_and_state_must_both_be_absent():
    entity_id = PLAN.entity_ids[0]
    platform = SimpleNamespace(entities={entity_id: object()})
    assert not platform_entities_absent(PLAN, [platform], {})
    platform.entities.clear()
    assert not platform_entities_absent(PLAN, [platform], {entity_id: object()})
    assert platform_entities_absent(PLAN, [platform], {})


def test_two_clients_cleaned_in_successive_polls_without_resetting_age():
    rt, journal, poll, exists, clock = setup()
    other = replace(CLIENT, mac=OTHER, device_id='other', entity_ids=('device_tracker.other',))
    exists.append(other)
    source = replace(SOURCE, offline=(MAC, OTHER))
    poll.evidence.return_value = source
    rt.refresh_evidence.return_value = source
    rt.registry_remove.side_effect = lambda plan: exists.remove(next(c for c in exists if c.mac == plan.mac))
    rt.receipt_absent.side_effect = lambda plan: all(c.mac != plan.mac for c in exists)
    clock.return_value = 1
    run(rt.async_observe(poll))
    clock.return_value = 12
    run(rt.async_observe(poll))
    assert rt.engine.snapshot()['offline_seconds'][OTHER] == 11
    assert rt.engine.is_suppressed(MAC) and len(exists) == 1
    clock.return_value = 13
    run(rt.async_observe(poll))
    assert not exists and journal.data == {}
    assert rt.engine.diagnostics.cleaned_clients == 2
    assert rt.after_removal.call_count == 2


def test_retirement_blocks_recreation_even_on_positive_protection():
    rt, _, poll, _, _ = setup()
    rt.platform_absent.return_value = False
    run(rt.async_observe(poll))
    coord = SimpleNamespace(cleanup_runtime=rt, status=SimpleNamespace(lan_macaddr=SOURCE.router_mac),
                            blocked_devices=[SimpleNamespace(macaddr=MAC)])
    assert not client_discovery_allowed(coord, MAC)
    rt.platform_absent.return_value = True
    assert client_discovery_allowed(coord, MAC)


def test_cache_failure_keeps_hold_and_suspends_cleanup():
    rt, _, poll, _, _ = setup()
    rt.after_removal.side_effect = RuntimeError('cache failure')
    run(rt.async_observe(poll))
    assert rt.is_discovery_held(MAC)
    assert rt.status == 'observation_or_storage_error'


def test_bad_protection_row_does_not_release_all_exclusions():
    coord = coordinator()
    coord.mesh_nodes = [SimpleNamespace(macaddr='bad')]
    assert not client_discovery_allowed(coord, MAC)
    coord.mesh_nodes.append(SimpleNamespace(macaddr=MAC))
    assert client_discovery_allowed(coord, MAC)


def test_durable_exclusions_survive_startup_conflict():
    coord = coordinator()
    coord.cleanup_runtime._discovery_ready = False
    coord.cleanup_runtime._block('exclusion_registry_review')
    assert not client_discovery_allowed(coord, MAC)
    assert client_discovery_allowed(coord, OTHER)
