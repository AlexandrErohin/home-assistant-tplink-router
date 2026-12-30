"""Read-only static reference checks; dynamic/dashboard references are not exhaustive."""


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
