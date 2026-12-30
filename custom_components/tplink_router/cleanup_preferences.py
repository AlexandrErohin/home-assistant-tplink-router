"""Entry-data preferences for cleanup, independent of evidence qualification."""

CONF_CLEANUP_RULE1 = "cleanup_rule1"
CONF_CLEANUP_RULE2 = "cleanup_rule2"
CONF_CLEANUP_SIMULATION = "cleanup_simulation"
CONF_CLEANUP_OFFLINE_SECONDS = "cleanup_offline_seconds"
CONF_CLEANUP_REDISCOVERY = "cleanup_rediscovery_allowed"
CONF_CLEANUP_AUTOMATIC = "cleanup_automatic_enabled"
CONF_CLEANUP_OBSERVED_ABSENCE = "cleanup_observed_absence"
DEFAULT_CLEANUP_OFFLINE_SECONDS = 86400


def prepare_rollout_preferences(data, current):
    """Changing the policy never arms live or automatic execution implicitly."""
    if (data.get(CONF_CLEANUP_OBSERVED_ABSENCE) is True) != (current.get(CONF_CLEANUP_OBSERVED_ABSENCE) is True):
        return {**data, CONF_CLEANUP_SIMULATION: True, CONF_CLEANUP_AUTOMATIC: False}
    return data


def preserve_rediscovery(data, current):
    """The options form does not own the diagnostic switch's setting."""
    return {**data, CONF_CLEANUP_REDISCOVERY: current.get(CONF_CLEANUP_REDISCOVERY, True)}


def rediscovery_only_change(before, after):
    """Skip a reload only for an isolated change of the rediscovery preference."""
    return (before != after and
            {k: v for k, v in before.items() if k != CONF_CLEANUP_REDISCOVERY} ==
            {k: v for k, v in after.items() if k != CONF_CLEANUP_REDISCOVERY})


async def async_set_rediscovery(hass, coordinator, entry, allowed):
    """Serialize setting changes with cleanup; never request router writes or release a MAC here."""
    if type(allowed) is not bool:
        raise ValueError("Invalid rediscovery preference")
    async with coordinator._lock:
        runtime = coordinator.cleanup_runtime
        if runtime is None or coordinator._should_stop_polling():
            raise RuntimeError("Cleanup runtime unavailable")
        if entry.data.get(CONF_CLEANUP_REDISCOVERY, True) != allowed:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_CLEANUP_REDISCOVERY: allowed})
        runtime.engine.set_rediscovery_allowed(allowed)


def preserve_cleanup_switches(data, current):
    return {**preserve_rediscovery(data, current), CONF_CLEANUP_AUTOMATIC: current.get(CONF_CLEANUP_AUTOMATIC, False)}


def cleanup_switches_only_change(before, after):
    keys = {CONF_CLEANUP_REDISCOVERY, CONF_CLEANUP_AUTOMATIC}
    return (before != after and {k: v for k, v in before.items() if k not in keys} ==
            {k: v for k, v in after.items() if k not in keys})


async def async_set_automatic_cleanup(hass, coordinator, entry, enabled):
    """Change only automatic execution; keep observations, history and manual requests."""
    if type(enabled) is not bool:
        raise ValueError("Invalid automatic cleanup preference")
    async with coordinator._lock:
        runtime = coordinator.cleanup_runtime
        if runtime is None or coordinator._should_stop_polling():
            raise RuntimeError("Cleanup runtime unavailable")
        if entry.data.get(CONF_CLEANUP_AUTOMATIC, False) != enabled:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_CLEANUP_AUTOMATIC: enabled})
        runtime.automatic_enabled = enabled
        runtime.notify_diagnostics()


def cleanup_entry_metadata(entry):
    """Snapshot reload-relevant entry fields; never log their contents."""
    return (
        dict(entry.options), entry.pref_disable_polling, entry.pref_disable_new_entities,
        entry.title, entry.unique_id, entry.version, entry.minor_version,
    )


async def async_cleanup_update_only(coordinator, entry):
    """Wait for the local setter before interpreting a possibly eager Core listener."""
    async with coordinator._lock:
        runtime = coordinator.cleanup_runtime
        previous = getattr(coordinator, "cleanup_entry_data", None)
        if (runtime is None or previous is None or coordinator._should_stop_polling()
                or getattr(coordinator, "cleanup_entry_metadata", None) != cleanup_entry_metadata(entry)):
            return False
        current = dict(entry.data)
        if not (previous == current or cleanup_switches_only_change(previous, current)):
            return False
        if (runtime.engine.options.rediscovery_allowed is not current.get(CONF_CLEANUP_REDISCOVERY, True)
                or runtime.automatic_enabled is not current.get(CONF_CLEANUP_AUTOMATIC, False)):
            return False
        coordinator.cleanup_entry_data = current
        return True
