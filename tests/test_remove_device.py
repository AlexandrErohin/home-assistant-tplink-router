from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.tplink_router import (
    REMOVAL_RELOAD_DELAY,
    async_remove_config_entry_device,
    )
from custom_components.tplink_router.const import DOMAIN
from custom_components.tplink_router.device_tracker import MESH_ID_MARKER

ENTRY_ID = "entry-1"
# The router reports MACs in this form; the device registry stores connections
# as format_mac() (lowercase, colons) and identifiers as given.
ROUTER_MAC = "68-7F-F0-6B-DA-AA"
SATELLITE_MAC = "5C-E9-31-27-C4-46"
ONLINE_MAC = "AA-BB-CC-00-00-01"
BLOCKED_MAC = "AA-BB-CC-00-00-02"
STALE_MAC = "AA-BB-CC-00-00-03"
OTHER_STALE_MAC = "AA-BB-CC-00-00-04"


def _coordinator(devices=(ONLINE_MAC,), mesh_nodes=(ROUTER_MAC, SATELLITE_MAC), blocked=(BLOCKED_MAC,),
                 status=True):
    def macs(values):
        return None if values is None else [SimpleNamespace(macaddr=mac) for mac in values]

    return SimpleNamespace(
        unique_id=ENTRY_ID,
        status=SimpleNamespace(lan_macaddr=ROUTER_MAC, devices=macs(devices)) if status else None,
        mesh_nodes=macs(mesh_nodes),
        blocked_devices=macs(blocked),
        removal_reload_unsub=None,
    )


def _add_entry(hass, coordinator, unique_id=ROUTER_MAC.lower()):
    entry = MockConfigEntry(domain=DOMAIN, entry_id=ENTRY_ID, unique_id=unique_id, title="Archer BE600")
    entry.add_to_hass(hass)
    hass.data.setdefault(DOMAIN, {})[ENTRY_ID] = coordinator
    return entry


def _client_device(hass, entry, mac):
    return dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, connections={(dr.CONNECTION_NETWORK_MAC, mac)}
    )


def _mesh_device(hass, entry, mac):
    """A satellite as the mesh node tracker registers it: identifier only, plus its tracker."""
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, mac)}
    )
    er.async_get(hass).async_get_or_create(
        "device_tracker", DOMAIN, f"{ENTRY_ID}_{DOMAIN}_{MESH_ID_MARKER}{mac}",
        config_entry=entry, device_id=device.id,
    )
    return device


def _cancel_pending_reload(coordinator):
    assert coordinator.removal_reload_unsub is not None
    coordinator.removal_reload_unsub()


async def _advance(hass, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    """Move the clock forward and run the timers that are now due."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_allows_removing_client_the_router_no_longer_reports(hass):
    coordinator = _coordinator()
    entry = _add_entry(hass, coordinator)

    assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, STALE_MAC)) is True
    _cancel_pending_reload(coordinator)


async def test_matches_identifier_in_router_format_against_reported_clients(hass):
    entry = _add_entry(hass, _coordinator(devices=[STALE_MAC]))
    device = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, STALE_MAC)})

    assert await async_remove_config_entry_device(hass, entry, device) is False


async def test_allows_removing_stale_device_known_only_by_identifier(hass):
    coordinator = _coordinator()
    entry = _add_entry(hass, coordinator)
    device = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, STALE_MAC)})

    assert await async_remove_config_entry_device(hass, entry, device) is True
    _cancel_pending_reload(coordinator)


async def test_refuses_router(hass):
    entry = _add_entry(hass, _coordinator())

    assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, ROUTER_MAC)) is False


async def test_refuses_router_without_mesh_or_status(hass):
    entry = _add_entry(hass, _coordinator(mesh_nodes=None, status=False))

    assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, ROUTER_MAC)) is False


async def test_refuses_router_reported_in_status_without_entry_unique_id(hass):
    entry = _add_entry(hass, _coordinator(mesh_nodes=None), unique_id=None)

    assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, ROUTER_MAC)) is False


async def test_refuses_mesh_node_without_tracker_entity(hass):
    # E.g. mesh node trackers disabled: the coordinator's mesh list still protects it.
    entry = _add_entry(hass, _coordinator())

    assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, SATELLITE_MAC)) is False


async def test_refuses_mesh_satellite(hass):
    entry = _add_entry(hass, _coordinator())

    assert await async_remove_config_entry_device(hass, entry, _mesh_device(hass, entry, SATELLITE_MAC)) is False


async def test_refuses_mesh_satellite_after_failed_mesh_fetch(hass):
    # A transient get_mesh_nodes failure leaves an empty list until the next poll.
    entry = _add_entry(hass, _coordinator(mesh_nodes=[]))

    assert await async_remove_config_entry_device(hass, entry, _mesh_device(hass, entry, SATELLITE_MAC)) is False


async def test_allows_removing_mesh_satellite_absent_from_successful_fetch(hass):
    # A successful list that no longer contains the satellite is authoritative.
    # The leftover tracker must not keep the device forever.
    coordinator = _coordinator(mesh_nodes=(ROUTER_MAC,))
    entry = _add_entry(hass, coordinator)

    assert await async_remove_config_entry_device(
        hass, entry, _mesh_device(hass, entry, SATELLITE_MAC)
    ) is True
    _cancel_pending_reload(coordinator)


async def test_refuses_client_the_router_currently_reports(hass):
    entry = _add_entry(hass, _coordinator())

    assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, ONLINE_MAC)) is False


async def test_refuses_blocked_client(hass):
    entry = _add_entry(hass, _coordinator())

    assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, BLOCKED_MAC)) is False


async def test_refuses_device_without_mac(hass):
    entry = _add_entry(hass, _coordinator())
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("other_domain", "abc")}
    )

    assert await async_remove_config_entry_device(hass, entry, device) is False


async def test_refuses_when_entry_not_loaded(hass):
    entry = _add_entry(hass, _coordinator())
    hass.data[DOMAIN].pop(ENTRY_ID)

    assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, STALE_MAC)) is False


async def test_handles_missing_optional_data(hass):
    coordinator = _coordinator(status=False, mesh_nodes=None, blocked=None)
    entry = _add_entry(hass, coordinator)

    assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, STALE_MAC)) is True
    _cancel_pending_reload(coordinator)


async def test_several_deletions_reload_once_after_the_last(hass, freezer: FrozenDateTimeFactory):
    entry = _add_entry(hass, _coordinator())
    entry.mock_state(hass, ConfigEntryState.LOADED)
    first = _client_device(hass, entry, STALE_MAC)
    second = _client_device(hass, entry, OTHER_STALE_MAC)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        assert await async_remove_config_entry_device(hass, entry, first) is True
        await _advance(hass, freezer, REMOVAL_RELOAD_DELAY - 2)
        assert await async_remove_config_entry_device(hass, entry, second) is True

        # Past the first deletion's delay: its reload was cancelled by the second deletion.
        await _advance(hass, freezer, 3)
        reload.assert_not_called()

        # Past the second deletion's delay.
        await _advance(hass, freezer, REMOVAL_RELOAD_DELAY)

    reload.assert_called_once_with(ENTRY_ID)
    assert hass.data[DOMAIN][ENTRY_ID].removal_reload_unsub is None


async def test_reload_skipped_when_entry_no_longer_loaded(hass, freezer: FrozenDateTimeFactory):
    entry = _add_entry(hass, _coordinator())
    entry.mock_state(hass, ConfigEntryState.LOADED)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, STALE_MAC)) is True
        entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
        await _advance(hass, freezer, REMOVAL_RELOAD_DELAY + 1)

    reload.assert_not_called()


def _patched_setup(coordinator):
    """Run the integration's real setup/unload path with a fake coordinator instead of a router."""
    async def fake_setup(hass_, entry_):
        hass_.data.setdefault(DOMAIN, {})[entry_.entry_id] = coordinator
        return True

    return patch("custom_components.tplink_router.async_setup_entry", side_effect=fake_setup)


async def test_unload_cancels_pending_reload(hass, freezer: FrozenDateTimeFactory, enable_custom_integrations):
    """A reload of the entry (unload, then setup) must not be followed by a second one."""
    coordinator = _coordinator()
    coordinator.async_stop = AsyncMock()
    entry = MockConfigEntry(domain=DOMAIN, entry_id=ENTRY_ID, unique_id=ROUTER_MAC.lower(), title="Archer BE600")
    entry.add_to_hass(hass)

    with _patched_setup(coordinator), patch.object(hass.config_entries, "async_schedule_reload") as reload:
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert await async_remove_config_entry_device(hass, entry, _client_device(hass, entry, STALE_MAC)) is True
        assert coordinator.removal_reload_unsub is not None

        assert await hass.config_entries.async_unload(entry.entry_id)
        assert coordinator.removal_reload_unsub is None
        # Set up again before the timer would fire: a leftover timer would reload the fresh entry.
        assert await hass.config_entries.async_setup(entry.entry_id)
        await _advance(hass, freezer, REMOVAL_RELOAD_DELAY + 1)

    coordinator.async_stop.assert_awaited_once()
    reload.assert_not_called()


async def test_delete_through_device_registry_websocket(
    hass, hass_ws_client, freezer: FrozenDateTimeFactory, enable_custom_integrations
):
    """End to end: the device page's Delete calls into the integration."""
    coordinator = _coordinator()
    coordinator.async_stop = AsyncMock()
    entry = MockConfigEntry(domain=DOMAIN, entry_id=ENTRY_ID, unique_id=ROUTER_MAC.lower(), title="Archer BE600")
    entry.add_to_hass(hass)

    with _patched_setup(coordinator):
        assert await hass.config_entries.async_setup(entry.entry_id)
        assert entry.supports_remove_device
        assert await async_setup_component(hass, "config", {})
        stale = _client_device(hass, entry, STALE_MAC)
        online = _client_device(hass, entry, ONLINE_MAC)
        client = await hass_ws_client(hass)

        with patch.object(hass.config_entries, "async_schedule_reload") as reload:
            await client.send_json_auto_id({
                "type": "config/device_registry/remove_config_entry",
                "config_entry_id": entry.entry_id,
                "device_id": online.id,
            })
            refused = await client.receive_json()

            await client.send_json_auto_id({
                "type": "config/device_registry/remove_config_entry",
                "config_entry_id": entry.entry_id,
                "device_id": stale.id,
            })
            removed = await client.receive_json()

            await _advance(hass, freezer, REMOVAL_RELOAD_DELAY + 1)

    assert refused["success"] is False
    assert removed["success"] is True
    devices = dr.async_get(hass)
    assert devices.async_get(stale.id) is None
    assert devices.async_get(online.id) is not None
    reload.assert_called_once_with(ENTRY_ID)
