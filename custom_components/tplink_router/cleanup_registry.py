"""Registry safety checks, journalled removal and client discovery holds."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Protocol

from .client_cleanup import CleanupEngine, Decision, canonical_mac
from .cleanup_observation import CleanupEvidence, RegistryClient, RegistryEvidence


def _custom_options(entity):
    options = entity.options
    if not options:
        return False
    if entity.entity_category is not None or entity.domain == "device_tracker":
        conversation = options.get("conversation")
        if (set(options) == {"conversation"} and conversation is not None
                and set(conversation) == {"should_expose"} and conversation["should_expose"] is False):
            return False
    return True


def _custom_aliases(aliases, computed_name):
    if not aliases:
        return False
    # Core's migration inserts one COMPUTED_NAME sentinel even for entities without custom aliases.
    return not (computed_name is not None and len(aliases) == 1 and aliases[0] is computed_name)


def _customized(device, entries, *, computed_name=None):
    if device.name_by_user or device.area_id or device.labels or device.disabled_by == "user":
        return True
    return any(item.name or item.icon or item.area_id or item.labels or item.categories
               or _custom_aliases(item.aliases, computed_name) or _custom_options(item)
               or item.disabled_by == "user" or item.hidden_by == "user" for item in entries)


def entity_id_customization(entries, regenerate_entity_id):
    """Treat non-default IDs as protected, including ambiguous historical IDs.

    Core can regenerate the current default without changing the registry.
    A mismatch is a conservative veto, not proof that the user renamed it.
    """
    if not callable(regenerate_entity_id):
        return None
    unknown = False
    for entry in entries:
        try:
            expected = regenerate_entity_id(entry)
            if not isinstance(expected, str) or not expected:
                unknown = True
            elif entry.entity_id != expected:
                return True
        except Exception:
            unknown = True
    return None if unknown else False


def positive_reference(device, entries, device_checks, entity_checks, *, clear_static=False, registry_checks=None):
    """A positive static reference protects the client even if other checks fail."""
    # Callers may provide a separate set of checks that accept registry UUIDs.
    registry_checks = entity_checks if registry_checks is None else registry_checks
    failed = not device_checks or not entity_checks or not registry_checks

    def found(checks, identifiers):
        nonlocal failed
        for check in checks:
            for identifier in identifiers:
                if not isinstance(identifier, str) or not identifier:
                    continue
                try:
                    result = check(identifier)
                    if result:
                        return True
                    if not isinstance(result, (bool, list, tuple, set, frozenset)):
                        failed = True
                except Exception:
                    failed = True
        return False

    if not isinstance(device.id, str) or not device.id:
        failed = True
    if found(device_checks, (device.id, getattr(device, "composite_device_id", None))):
        return True
    for entry in entries:
        registry_id = getattr(entry, "id", None)
        if (not isinstance(entry.entity_id, str) or not entry.entity_id
                or not isinstance(registry_id, str) or not registry_id):
            failed = True
        if found(entity_checks, (entry.entity_id,)) or found(registry_checks, (registry_id,)):
            return True
    return False if clear_static and not failed else None


def create_reference_reader(hass, *, clear_static=False):
    """Reuse the same static-reference helpers as Core search/related."""
    from functools import partial
    from homeassistant.components import automation, group, person, script
    from homeassistant.components.homeassistant import scene

    device_checks = tuple(partial(check, hass) for check in (
        automation.automations_with_device, script.scripts_with_device,
    ))
    entity_checks = tuple(partial(check, hass) for check in (
        automation.automations_with_entity, script.scripts_with_entity,
        group.groups_with_entity, person.persons_with_entity, scene.scenes_with_entity,
    ))
    # Core person lookup calls split_entity_id; groups and scenes also use entity IDs.
    # Only automation and script lookups can match raw registry UUID references.
    registry_checks = entity_checks[:2]
    return partial(positive_reference, device_checks=device_checks, entity_checks=entity_checks,
                   registry_checks=registry_checks, clear_static=clear_static)


@dataclass(frozen=True)
class RemovalPlan:
    entry_id: str
    mac: str
    device_id: str
    entity_ids: tuple[str, ...]


def prepare_removal(
    decision: Decision, engine: CleanupEngine, before: CleanupEvidence, fresh: CleanupEvidence,
    *, entry_id: str,
) -> RemovalPlan | None:
    """Reject simulation, stale identity and incomplete or changed safety evidence.

    The caller must take both snapshots in its serialized cleanup transaction.
    A plan is not permission to mutate; persistence and HA lifecycle checks remain
    the responsibility of the executor. R2 cannot produce plans yet.
    """
    if not entry_id or before.entry_id != entry_id or fresh.entry_id != entry_id:
        return None
    if decision.rule != "R1" or not engine.is_current_live_candidate(decision):
        return None
    for evidence in (before, fresh):
        obs = evidence.observation
        if obs.reliable is not True or obs.protection_complete is not True or obs.protected is None:
            return None
        if decision.mac not in obs.known or decision.mac not in obs.offline:
            return None
        if decision.mac in obs.online or decision.mac in obs.protected or decision.mac in obs.uncertain:
            return None
    old = [client for client in before.clients if canonical_mac(client.mac) == decision.mac]
    new = [client for client in fresh.clients if canonical_mac(client.mac) == decision.mac]
    if len(old) != 1 or len(new) != 1 or old[0] != new[0] or new[0].protection_reason() is not None:
        return None
    client = new[0]
    return RemovalPlan(entry_id, decision.mac, client.device_id, tuple(sorted(client.entity_ids)))


class RegistryDeletion:
    """Use public registry APIs; no state-only hiding or disabling.

    The caller must independently verify references, customizations, router
    protection, ownership and current offline evidence before calling remove.
    """

    def __init__(self, devices, entities, entries_for_device, children_for_device, all_devices, *,
                 computed_name=None, regenerate_entity_id=None):
        self.devices = devices
        self.entities = entities
        self.entries_for_device = entries_for_device
        self.children_for_device = children_for_device
        self.all_devices = all_devices
        self.computed_name = computed_name
        self.regenerate_entity_id = regenerate_entity_id

    def _entries(self, plan):
        return self.entries_for_device(self.entities, plan.device_id, include_disabled_entities=True)

    def _related(self, device_id):
        return bool(self.children_for_device(self.devices, device_id)) or any(
            item.via_device_id == device_id for item in self.all_devices()
        )

    def _matches(self, mac):
        return self.devices.async_get_devices(
            connections={("mac", mac)}, identifiers={("tplink_router", mac)},
        )

    def _client_only(self, device, entries, entry_id, mac, router_mac, wifi_keys):
        # Legacy client records can retain our own canonical MAC identifier.
        # Never accept foreign, additional or ambiguous identifiers.
        identifiers_ok = (not device.identifiers
                          or (device.identifiers == {("tplink_router", mac)}
                              and any(item.domain == "device_tracker" for item in entries)))
        return (device.config_entry_id == entry_id and identifiers_ok
                and device.connections == {("mac", mac)} and mac != router_mac
                and not self._related(device.id) and bool(entries)
                and all(_client_entity(item, entry_id, mac, wifi_keys) for item in entries))

    def read_evidence(
        self, entry_id, router_mac, wifi_keys, *, references=lambda device, entries: None,
        customization_complete=False,
    ) -> RegistryEvidence:
        """Registry ownership and identity are observed, not inferred from router rows.

        A non-default entity ID is a conservative customization veto. Failed
        default-ID or reference checks never establish negative clearance.
        """
        invalid = RegistryEvidence(entry_id)
        clients = []
        prefix = f"{entry_id}_tplink_router_"
        try:
            router_mac = canonical_mac(router_mac)
            for device in self.all_devices():
                if device.config_entry_id != entry_id:
                    continue
                entries = self.entries_for_device(self.entities, device.id, include_disabled_entities=True)
                identities = {canonical_mac(value) for kind, value in device.connections if kind == "mac"}
                identities.update(canonical_mac(value) for kind, value in device.identifiers
                                  if kind == "tplink_router")
                if len(identities) != 1:
                    return invalid
                mac = identities.pop()
                if int(mac[:2], 16) & 1 or mac == "00:00:00:00:00:00":
                    return invalid
                mesh = any(item.unique_id.startswith(prefix + "mesh_") for item in entries)
                matches = self._matches(mac)
                shared = (device.is_composite_device or device.composite_device_id is not None
                          or len(matches) != 1 or matches[0].id != device.id)
                client_only = self._client_only(device, entries, entry_id, mac, router_mac, wifi_keys)
                customized = _customized(device, entries, computed_name=self.computed_name)
                renamed = entity_id_customization(entries, self.regenerate_entity_id) if client_only else None
                customization = (True if customized or renamed is True
                                 else False if customization_complete is True and renamed is False else None)
                clients.append(RegistryClient(
                    mac, device.id, not shared, client_only, mesh, customization,
                    references(device, entries), tuple(sorted(item.entity_id for item in entries)),
                ))
        except (AttributeError, TypeError, ValueError, KeyError):
            return invalid
        return RegistryEvidence(entry_id, tuple(clients), True, router_mac)

    def remove(self, plan: RemovalPlan, *, router_mac, wifi_keys) -> None:
        device = self.devices.async_get(plan.device_id)
        entries = self._entries(plan)
        if (device is None or device.is_composite_device or device.composite_device_id is not None
                or canonical_mac(plan.mac) != plan.mac or int(plan.mac[:2], 16) & 3 != 2):
            raise ValueError("Protected or changed device")
        if (len(entries) != len(plan.entity_ids)
                or set(plan.entity_ids) != {item.entity_id for item in entries}):
            raise ValueError("Changed entity set")
        if not self._client_only(device, entries, plan.entry_id, plan.mac, canonical_mac(router_mac), wifi_keys):
            raise ValueError("Changed client ownership or identity")
        matches = self._matches(plan.mac)
        if len(matches) != 1 or matches[0].id != plan.device_id:
            raise ValueError("Shared or ambiguous MAC")
        for entity_id in plan.entity_ids:
            self.entities.async_remove(entity_id)
        if self._entries(plan) or any(
            self.entities.async_get(item) is not None for item in plan.entity_ids
        ):
            raise RuntimeError("Entity removal incomplete")
        self.devices.async_remove_device(plan.device_id)
        if not self.absent(plan):
            raise RuntimeError("Device removal incomplete")

    def absent(self, plan: RemovalPlan) -> bool:
        return (self.devices.async_get(plan.device_id) is None
                and not self._matches(plan.mac)
                and not self._entries(plan)
                and all(self.entities.async_get(item) is None for item in plan.entity_ids))


def _client_entity(entity, entry_id, mac, wifi_keys):
    prefix = f"{entry_id}_tplink_router_"
    if (entity.config_entry_id != entry_id or entity.platform != "tplink_router"
            or not entity.unique_id.startswith(prefix)):
        return False
    rest = entity.unique_id[len(prefix):]
    if entity.domain == "switch" and rest.startswith("blocked_"):
        rest = rest[len("blocked_"):]
    elif entity.domain == "sensor":
        rest = next((rest[:-len(key) - 1] for key in wifi_keys if rest.endswith("_" + key)), "")
    elif entity.domain != "device_tracker":
        return False
    try:
        return canonical_mac(rest) == mac
    except ValueError:
        return False


def create_registry_deletion(hass) -> RegistryDeletion:
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    return RegistryDeletion(devices, entities, er.async_entries_for_device,
                            dr.async_entries_for_parent_device, lambda: list(devices.devices),
                            computed_name=getattr(er, "COMPUTED_NAME", None),
                            regenerate_entity_id=getattr(entities, "async_regenerate_entity_id", None))


@dataclass(frozen=True)
class PendingRemoval:
    plan: RemovalPlan
    phase: str = "intent"

    def dump(self) -> dict:
        data = asdict(self.plan)
        data["entity_ids"] = list(self.plan.entity_ids)
        return {"plan": data, "phase": self.phase}

    @classmethod
    def load(cls, data: dict, entry_id: str) -> PendingRemoval:
        if (not isinstance(data, dict) or set(data) != {"plan", "phase"}
                or data["phase"] not in ("intent", "removed")):
            raise ValueError("Invalid removal journal")
        raw = data["plan"]
        if not isinstance(raw, dict) or set(raw) != {"entry_id", "mac", "device_id", "entity_ids"}:
            raise ValueError("Invalid removal plan")
        ids = raw["entity_ids"]
        mac = canonical_mac(raw["mac"])
        if (not entry_id or raw["entry_id"] != entry_id or mac != raw["mac"]
                or int(mac[:2], 16) & 3 != 2 or not isinstance(raw["device_id"], str)
                or not raw["device_id"] or not isinstance(ids, list) or not ids
                or any(not isinstance(item, str) or not item for item in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("Invalid removal identity")
        return cls(RemovalPlan(entry_id, mac, raw["device_id"], tuple(ids)), data["phase"])


class Journal(Protocol):
    async def async_load(self) -> dict | None: ...
    async def async_save(self, data: dict) -> None: ...
    async def async_remove(self) -> None: ...


class RemovalTransaction:
    """Caller holds the lifecycle lock and suspends discovery during mutation.

    Once written, the intent remains pending on interruption. Recovery never
    retries a deletion automatically. An intent without a receipt is ambiguous.
    """

    def __init__(self, journal: Journal, entry_id: str):
        self.journal = journal
        self.entry_id = entry_id

    async def pending(self) -> PendingRemoval | None:
        data = await self.journal.async_load()
        if data is None or data == {}:
            return None
        return PendingRemoval.load(data, self.entry_id)

    async def execute(
        self, plan: RemovalPlan, *, live_qualified: bool = False,
        revalidate: Callable[[], RemovalPlan | None],
        remove: Callable[[RemovalPlan], None], absent: Callable[[RemovalPlan], bool],
        refresh: Callable[[], Awaitable[bool]] | None = None,
    ) -> str:
        """No await between final revalidation, registry mutation and absence check."""
        if live_qualified is not True:
            return "closed"
        if await self.pending() is not None:
            return "pending_review"
        intent = PendingRemoval.load(PendingRemoval(plan).dump(), self.entry_id)
        if revalidate() != plan:
            return "vetoed"
        await self.journal.async_save(intent.dump())
        if refresh is not None and await refresh() is not True:
            await self.journal.async_save({})
            return "vetoed"
        if revalidate() != plan:
            await self.journal.async_save({})
            return "vetoed"
        remove(plan)
        if absent(plan) is not True:
            return "pending_review"
        await self.journal.async_save(PendingRemoval(plan, "removed").dump())
        return "removed_pending_commit"

    async def async_finish(
        self, *, absent: Callable[[RemovalPlan], bool],
        persist_confirmed: Callable[[RemovalPlan], Awaitable[None]],
    ) -> str:
        """Idempotent receipt recovery; the caller must keep discovery suspended."""
        pending = await self.pending()
        if pending is None:
            return "idle"
        if pending.phase != "removed" or absent(pending.plan) is not True:
            return "pending_review"
        await persist_confirmed(pending.plan)
        if absent(pending.plan) is not True:
            return "pending_review"
        await self.journal.async_save({})
        return "committed"

    async def async_remove(self) -> None:
        """Only on config-entry removal, never on a normal unload."""
        await self.journal.async_remove()


def create_removal_transaction(hass, entry_id: str) -> RemovalTransaction:
    from homeassistant.helpers.storage import Store

    return RemovalTransaction(Store(hass, 1, f"tplink_router.cleanup_removal.{entry_id}", private=True), entry_id)


def client_discovery_allowed(coordinator, mac):
    """Only filter durable exclusions, never router or mesh infrastructure.

    Positive current or cached protection is a conservative bypass, not a
    qualified release of the stored exclusion. Normal online status alone is
    not protection: the global rediscovery switch governs that case.
    """
    runtime = getattr(coordinator, "cleanup_runtime", None)
    if runtime is None:
        return True
    if runtime.is_discovery_held(mac) is True:
        return False
    if runtime.is_discovery_excluded(mac) is not True:
        return True
    identity = canonical_mac(mac)

    def matches(raw):
        try:
            return canonical_mac(raw) == identity
        except ValueError:
            return False

    if matches(getattr(getattr(coordinator, "status", None), "lan_macaddr", None)):
        return True
    for name in ("mesh_nodes", "reservations", "blocked_devices"):
        rows = getattr(coordinator, name, None)
        if isinstance(rows, (list, tuple)) and any(matches(getattr(row, "macaddr", None)) for row in rows):
            return True
    return False


def registry_exclusions_clear(devices, entries, entry_id, macs):
    """Check device matches and orphan client entity identities, not display IDs."""
    try:
        identities = {canonical_mac(mac) for mac in macs}
        if not identities:
            return True
        if devices.async_get_devices(
            connections={("mac", mac) for mac in identities},
            identifiers={("tplink_router", mac) for mac in identities},
        ):
            return False
        prefix = f"{entry_id}_tplink_router_"
        for entry in entries:
            if entry.config_entry_id != entry_id or entry.platform != "tplink_router":
                continue
            if not entry.unique_id.startswith(prefix):
                continue
            rest = entry.unique_id[len(prefix):]
            for marker in ("mesh_", "blocked_"):
                if rest.startswith(marker):
                    rest = rest[len(marker):]
                    break
            try:
                mac = canonical_mac(rest.split("_", 1)[0])
            except ValueError:
                continue
            if mac in identities:
                return False
        return True
    except (AttributeError, TypeError, ValueError):
        return False


class CleanupPlatformCaches:
    def __init__(self):
        self._caches = {}

    def register(self, cache):
        token = object()
        self._caches[token] = cache

        def unregister():
            self._caches.pop(token, None)

        return unregister

    def forget(self, mac):
        identity = canonical_mac(mac)
        for cache in self._caches.values():
            for key in tuple(cache):
                raw = key[0] if isinstance(key, tuple) else key
                try:
                    matches = canonical_mac(raw) == identity
                except ValueError:
                    matches = False
                if matches:
                    if isinstance(cache, set):
                        cache.discard(key)
                    else:
                        cache.pop(key, None)


def register_client_cache(coordinator, entry, cache):
    caches = getattr(coordinator, "cleanup_platform_caches", None)
    if isinstance(caches, CleanupPlatformCaches):
        entry.async_on_unload(caches.register(cache))


def platform_entities_absent(plan, platforms, states):
    """Registry removal triggers Core entity teardown asynchronously."""
    return all(states.get(entity_id) is None and all(
        entity_id not in platform.entities for platform in platforms
    ) for entity_id in plan.entity_ids)
