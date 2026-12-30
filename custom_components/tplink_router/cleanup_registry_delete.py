"""Physical HA registry mutation, called only inside a qualified transaction."""
from .cleanup_customization import _customized, entity_id_customization
from .cleanup_observation import RegistryClient, RegistryEvidence
from .cleanup_removal import RemovalPlan
from .mac_identity import canonical_mac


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
