"""Manual cleanup request using the coordinator's normal polling path."""


class CleanupRequestError(RuntimeError):
    """The requested cleanup cycle cannot be started."""


def cleanup_request_error(coordinator):
    runtime = getattr(coordinator, "cleanup_runtime", None)
    if runtime is None or coordinator._should_stop_polling():
        return "Cleanup runtime unavailable"
    if coordinator.scan_stopped_at is not None:
        return "Router data fetching is paused"
    if runtime.manual_cleanup_blocked:
        return "Cleanup is suspended; review diagnostics"
    options = runtime.engine.options
    if not (options.rule1 or options.rule2):
        return "Enable at least one cleanup rule in the integration options"
    return None


async def async_request_cleanup(coordinator):
    """Request a fresh regular poll; never call the removal executor directly."""
    error = cleanup_request_error(coordinator)
    if error is not None:
        raise CleanupRequestError(error)
    # Core async_refresh serializes with the scheduled/debounced refresh lock.
    # A task-scoped request cannot leak into a later automatic poll.
    report = await coordinator.cleanup_runtime.async_manual_refresh(coordinator.async_refresh)
    if coordinator.last_update_success is False:
        raise CleanupRequestError("Router refresh failed; review diagnostics")
    return report
