import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from custom_components.tplink_router.cleanup_runtime import CleanupQualification, CleanupRuntime, cleanup_options
from custom_components.tplink_router.client_cleanup import CleanupOptions


def run(coro):
    return asyncio.run(coro)


def setup(*, enabled=True, suppressed=()):
    engine = Mock()
    engine.options = CleanupOptions(rule1=enabled)
    state = {"suppressed": list(suppressed), "cleaned": list(suppressed)}
    engine.snapshot.side_effect = lambda: {key: list(value) for key, value in state.items()}
    engine.is_suppressed.side_effect = lambda mac: mac in state["suppressed"]
    engine.observe.return_value = SimpleNamespace(status="ok", decisions=())
    persistence = Mock(async_save=AsyncMock())
    transaction = Mock(pending=AsyncMock(return_value=None))
    read_registry = Mock(return_value=SimpleNamespace(complete=True, entry_id="entry", clients=()))
    clock = Mock(return_value=0)
    runtime = CleanupRuntime(engine, persistence, transaction, read_registry, "entry", Mock(), clock=clock)
    poll = Mock(continuity=0)
    poll.evidence.return_value = SimpleNamespace(status_reliable=False)
    return runtime, poll, state, clock


def test_options_default_off_and_simulation_forced():
    assert cleanup_options({}) == CleanupOptions()
    options = cleanup_options({"cleanup_rule1": True, "cleanup_rule2": True, "cleanup_simulation": False,
                               "cleanup_rediscovery_allowed": False})
    assert options.rule1 and not options.rule2 and options.simulation and not options.rediscovery_allowed


def test_disabled_runtime_does_not_read_registry_or_save():
    runtime, poll, _, _ = setup(enabled=False)
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "disabled"
    runtime.read_registry.assert_not_called()
    runtime.persistence.async_save.assert_not_awaited()
    poll.evidence.assert_not_called()


def test_unqualified_poll_is_not_consumed():
    runtime, poll, _, _ = setup()
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "unqualified_observation"
    runtime.engine.observe.assert_not_called()
    poll.evidence.assert_called_once_with(qualified=False, online_coverage_qualified=False,
                                          qualified_protections=frozenset())


def test_pending_removal_blocks_observation_without_replay():
    runtime, poll, _, _ = setup()
    runtime.transaction.pending.return_value = object()
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "pending_removal_review"
    poll.evidence.assert_not_called()
    runtime.transaction.execute.assert_not_called()


def test_restored_exclusion_conflict_requires_review():
    runtime, poll, _, _ = setup(suppressed=("02:11:22:33:44:55",))
    runtime.read_registry.return_value.clients = (SimpleNamespace(mac="02:11:22:33:44:55"),)
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "exclusion_registry_review"
    poll.evidence.assert_not_called()


def test_storage_read_failure_keeps_runtime_closed():
    runtime, poll, _, _ = setup()
    runtime.transaction.pending.side_effect = OSError("read failure")
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "startup_evidence_error"
    poll.evidence.assert_not_called()


def qualify(runtime, poll, monkeypatch):
    runtime.qualification = CleanupQualification(True, True, frozenset({"mesh"}))
    poll.evidence.return_value = SimpleNamespace(status_reliable=True)
    monkeypatch.setattr("custom_components.tplink_router.cleanup_runtime.build_observation",
                        Mock(return_value=SimpleNamespace(observation="fresh")))


def test_qualified_poll_and_continuity(monkeypatch):
    runtime, poll, _, _ = setup()
    qualify(runtime, poll, monkeypatch)
    run(runtime.async_start())
    run(runtime.async_observe(poll))
    assert runtime.status == "ok"
    runtime.engine.observe.assert_called_once_with("fresh", now=0)
    count = runtime.engine.invalidate.call_count
    run(runtime.async_observe(poll))
    assert runtime.engine.invalidate.call_count == count
    poll.continuity += 1
    run(runtime.async_observe(poll))
    assert runtime.engine.invalidate.call_count == count + 1
    poll.evidence.assert_called_with(qualified=True, online_coverage_qualified=True,
                                     qualified_protections=frozenset({"mesh"}))


def test_checkpoint_and_immediate_exclusion_save(monkeypatch):
    runtime, poll, state, clock = setup(suppressed=("02:11:22:33:44:55",))
    qualify(runtime, poll, monkeypatch)
    run(runtime.async_start())
    clock.return_value = 299
    run(runtime.async_observe(poll))
    runtime.persistence.async_save.assert_not_awaited()
    clock.return_value = 300
    run(runtime.async_observe(poll))
    runtime.persistence.async_save.assert_awaited_once()
    state["suppressed"].clear()
    clock.return_value = 301
    run(runtime.async_observe(poll))
    assert runtime.persistence.async_save.await_count == 2


def test_save_failure_suspends_without_router_failure(monkeypatch):
    runtime, poll, _, clock = setup()
    qualify(runtime, poll, monkeypatch)
    run(runtime.async_start())
    runtime.persistence.async_save.side_effect = OSError("disk failure")
    clock.return_value = 300
    run(runtime.async_observe(poll))
    assert runtime.status == "observation_or_storage_error" and runtime.evaluation is None
    run(runtime.async_observe(poll))
    runtime.engine.observe.assert_called_once()


def test_pause_during_save_invalidates_evaluation(monkeypatch):
    runtime, poll, _, clock = setup()
    qualify(runtime, poll, monkeypatch)
    run(runtime.async_start())
    clock.return_value = 300

    async def pause(_):
        poll.continuity += 1
        runtime.invalidate()

    runtime.persistence.async_save.side_effect = pause
    run(runtime.async_observe(poll))
    assert runtime.evaluation is None and runtime.status == "waiting_for_poll"
