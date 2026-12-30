"""Distinguish Core-generated defaults from positive customization vetoes."""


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
