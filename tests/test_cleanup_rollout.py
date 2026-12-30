import asyncio
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.tplink_router.cleanup_observation import (
    PollEvidence, ProtectionRead, RegistryClient, RegistryEvidence,
)
from custom_components.tplink_router.cleanup_preferences import prepare_rollout_preferences
from custom_components.tplink_router.cleanup_references import positive_reference
from custom_components.tplink_router.cleanup_rollout import rollout_evidence
from custom_components.tplink_router.cleanup_runtime import CleanupRuntime, cleanup_options
from custom_components.tplink_router.cleanup_transaction import RemovalTransaction
from custom_components.tplink_router.client_cleanup import CleanupEngine, CleanupOptions
from custom_components.tplink_router.client_cleanup_store import CleanupPersistence


ENTRY = "entry"
ROUTER = "00:00:5e:00:53:01"
HARDWARE = "00:00:5e:00:53:02"
A = "02:11:22:33:44:55"
B = "06:11:22:33:44:55"
C = "0a:11:22:33:44:55"
EMPTY = ProtectionRead(())
SOURCE = PollEvidence(ROUTER, (HARDWARE, C), (), True, EMPTY, EMPTY, EMPTY)
OPTIONS = CleanupOptions(rule1=True, simulation=False, offline_seconds=10)


def client(mac, **kw):
    fields = dict(mac=mac, device_id=mac, owned_by_entry=True, client_only=True, restored_mesh=False,
                  customized=False, referenced=False, entity_ids=("device_tracker." + mac.replace(":", ""),))
    return RegistryClient(**(fields | kw))


ROUTER_CLIENT = client(ROUTER, client_only=False, entity_ids=("sensor.router",))
BASE = (ROUTER_CLIENT, client(HARDWARE), client(A), client(B), client(C))
REG = RegistryEvidence(ENTRY, BASE, True, ROUTER)


def run(coro):
    return asyncio.run(coro)


def proposals(source=SOURCE, registry=REG, options=OPTIONS):
    engine = CleanupEngine(options, max_gap_seconds=20)
    evidence = rollout_evidence(source, registry, ENTRY)
    engine.observe(evidence.observation, now=0)
    before = engine.observe(evidence.observation, now=10)
    assert not any(d.candidate for d in before.decisions)
    return engine.observe(evidence.observation, now=11)


def test_multiple_absent_local_mac_candidates_only():
    result = proposals()
    assert {d.mac for d in result.decisions if d.live_candidate} == {A, B}
    assert result.rule2_status == "disabled"


@pytest.mark.parametrize("patch", [
    {"owned_by_entry": False}, {"owned_by_entry": None}, {"client_only": False}, {"client_only": None},
    {"restored_mesh": True}, {"restored_mesh": None}, {"customized": True}, {"customized": None},
    {"referenced": True}, {"referenced": None}, {"entity_ids": ("sensor.client",)},
])
def test_no_unknown_registry_clearance_or_positive_veto_is_overridden(patch):
    entries = tuple(replace(c, **patch) if c.mac == A else c for c in BASE)
    result = proposals(registry=replace(REG, clients=entries))
    assert {d.mac for d in result.decisions if d.live_candidate} == {B}


@pytest.mark.parametrize("source", [
    replace(SOURCE, online=()), replace(SOURCE, status_reliable=False), replace(SOURCE, mesh=ProtectionRead()),
    replace(SOURCE, reservations=ProtectionRead()), replace(SOURCE, blocked=ProtectionRead()),
    replace(SOURCE, online=(HARDWARE, HARDWARE)), replace(SOURCE, offline=(C,)),
    replace(SOURCE, router_mac=B), replace(SOURCE, online=("bad",)),
])
def test_incomplete_or_inconsistent_source_never_authorizes(source):
    assert not any(d.candidate for d in proposals(source=source).decisions)


@pytest.mark.parametrize("field", ["mesh", "reservations", "blocked"])
def test_router_protection_sources_veto_target(field):
    result = proposals(source=replace(SOURCE, **{field: ProtectionRead((A,))}))
    assert {d.mac for d in result.decisions if d.live_candidate} == {B}


@pytest.mark.parametrize("registry", [
    replace(REG, complete=False), replace(REG, entry_id="foreign"), replace(REG, router_mac=B),
    replace(REG, clients=BASE[1:]), replace(REG, clients=BASE + (client(A),)),
    replace(REG, clients=BASE + (client("0e:11:22:33:44:55", entity_ids=BASE[2].entity_ids),)),
])
def test_registry_structure_required(registry):
    assert not any(d.candidate for d in proposals(registry=registry).decisions)


def test_legacy_or_fresh_configuration_cannot_implicitly_arm_generalization():
    assert cleanup_options({"cleanup_simulation": False, "cleanup_rule1": True}).simulation
    assert cleanup_options({"cleanup_observed_absence": "true", "cleanup_simulation": False}).simulation
    data = {"cleanup_observed_absence": True, "cleanup_simulation": False, "cleanup_automatic_enabled": True}
    prepared = prepare_rollout_preferences(data, {})
    assert prepared["cleanup_simulation"] is True and prepared["cleanup_automatic_enabled"] is False
    assert cleanup_options(prepared).simulation
    assert prepare_rollout_preferences(data, prepared) == data
    assert not cleanup_options(data).simulation
    assert prepare_rollout_preferences({**data, "cleanup_observed_absence": False}, data)["cleanup_simulation"]


def test_static_reference_clearance_is_explicit_and_needs_every_check():
    device = SimpleNamespace(id="device")
    entry = SimpleNamespace(entity_id="device_tracker.x", id="uuid")
    empty = Mock(return_value=[])
    assert positive_reference(device, [entry], [empty], [empty]) is None
    assert positive_reference(device, [entry], [empty], [empty], clear_static=True) is False
    failed = Mock(side_effect=RuntimeError("failure"))
    assert positive_reference(device, [entry], [empty], [failed], clear_static=True) is None
    assert positive_reference(device, [entry], [empty], [lambda _: None], clear_static=True) is None
    assert positive_reference(device, [entry], [], [empty], clear_static=True) is None
    assert positive_reference(device, [SimpleNamespace(entity_id="device_tracker.x")],
                              [empty], [empty], clear_static=True) is None
    assert positive_reference(device, [entry], [failed], [lambda x: [1] if x == "uuid" else []],
                              clear_static=True) is True


class Store:
    def __init__(self):
        self.data = None

    async def async_load(self):
        return deepcopy(self.data)

    async def async_save(self, data):
        self.data = deepcopy(data)


async def setup(*, options=OPTIONS, automatic=False, generalized=True, store=None, journal=None, clients=BASE):
    clock = Mock(return_value=0)
    store = store or Store()
    journal = journal or Store()
    persistence = CleanupPersistence(store)
    engine = await persistence.async_load(options, max_gap_seconds=20)
    exists = list(clients)
    registry = lambda: replace(REG, clients=tuple(exists))
    remove = Mock(side_effect=lambda plan: exists.remove(next(c for c in exists if c.mac == plan.mac)))
    rt = CleanupRuntime(
        engine, persistence, RemovalTransaction(journal, ENTRY), registry, ENTRY, Mock(), clock=clock,
        receipt_absent=Mock(side_effect=lambda plan: not any(c.mac == plan.mac for c in exists)),
        refresh_evidence=AsyncMock(return_value=SOURCE), registry_remove=remove,
        lifecycle_ok=Mock(return_value=True), after_removal=Mock(), platform_absent=Mock(return_value=True),
        automatic_enabled=automatic, generalized=generalized, persisted_discovery=True,
        field_preview=True, preview_registry=registry,
    )
    rt.requested_simulation = options.simulation
    poll = Mock(continuity=0)
    poll.evidence.return_value = SOURCE
    await rt.async_start()
    await rt.async_observe(poll)
    clock.return_value = 11
    return SimpleNamespace(rt=rt, store=store, journal=journal, exists=exists, poll=poll, clock=clock)


def manual(c):
    return run(c.rt.async_manual_refresh(lambda: c.rt.async_observe(c.poll)))


def test_general_manual_drains_multiple_clients_in_one_cycle_and_preserves_history():
    c = run(setup())
    run(c.rt.async_observe(c.poll))
    c.rt.registry_remove.assert_not_called()
    assert c.rt.preview["generalized_cleanup"]["candidates"] == 2
    assert manual(c).removed == 2
    assert c.rt.preview["generalized_cleanup"]["candidates"] == 0
    assert c.journal.data == {}
    assert c.rt.is_discovery_excluded(A) and c.rt.is_discovery_excluded(B)
    assert c.rt.diagnostics.cleaned_clients == 2 and c.rt.diagnostics.excluded_clients == 2
    assert {x.mac for x in c.exists} == {ROUTER, HARDWARE, C}
    assert not c.rt.qualification.live
    assert c.rt.refresh_evidence.await_count == 2
    assert c.rt.registry_remove.call_count == 2
    assert manual(c).removed == 0


def test_automatic_batch_notifies_once_and_no_router_writes():
    c = run(setup(automatic=True))
    c.rt.notifier = Mock()
    run(c.rt.async_observe(c.poll))
    assert c.rt.registry_remove.call_count == 2
    assert c.rt.diagnostics.cleaned_clients == 2
    c.rt.notifier.assert_called_once()
    assert c.rt.notifier.call_args.args[0].removed == 2
    c.clock.return_value += 1
    run(c.rt.async_observe(c.poll))
    assert c.rt.registry_remove.call_count == 2
    c.rt.notifier.assert_called_once()


@pytest.mark.parametrize("options,generalized,automatic", [
    (replace(OPTIONS, simulation=True), True, True), (OPTIONS, False, True),
    (replace(OPTIONS, rule1=False), True, True),
])
def test_simulation_disabled_rule_or_unaccepted_policy_never_mutate(options, generalized, automatic):
    c = run(setup(options=options, generalized=generalized, automatic=automatic))
    assert manual(c).removed == 0
    c.rt.registry_remove.assert_not_called()
    c.rt.refresh_evidence.assert_not_awaited()


@pytest.mark.parametrize("change", ["online", "reference", "unknown", "entity", "policy", "failure", "protection"])
def test_fresh_revalidation_rejects_changed_target_or_authorization(change):
    c = run(setup())

    async def refresh():
        assert c.journal.data["phase"] == "intent"
        if change == "online":
            return replace(SOURCE, online=SOURCE.online + (A,))
        if change == "protection":
            return replace(SOURCE, mesh=ProtectionRead())
        if change in ("reference", "unknown", "entity"):
            patch = {"referenced": True} if change == "reference" else (
                {"referenced": None} if change == "unknown" else {"entity_ids": ("device_tracker.changed",)})
            c.exists[:] = [replace(x, **patch) if x.mac == A else x for x in c.exists]
        if change == "policy":
            c.rt.generalized = False
        if change == "failure":
            raise OSError("read failure")
        return SOURCE

    c.rt.refresh_evidence.side_effect = refresh
    assert manual(c).status == "removal_vetoed"
    c.rt.registry_remove.assert_not_called()
    assert c.journal.data == {} and c.rt.diagnostics.cleaned_clients == 0


def test_reconnect_resets_interval_and_failed_source_breaks_continuity():
    c = run(setup())
    c.poll.evidence.return_value = replace(SOURCE, online=SOURCE.online + (A, B))
    run(c.rt.async_observe(c.poll))
    c.poll.evidence.return_value = SOURCE
    c.clock.return_value = 12
    assert manual(c).removed == 0
    c.clock.return_value = 23
    c.poll.evidence.return_value = replace(SOURCE, blocked=ProtectionRead())
    assert manual(c).removed == 0
    c.clock.return_value = 24
    c.poll.evidence.return_value = SOURCE
    assert manual(c).removed == 0
    c.rt.registry_remove.assert_not_called()


@pytest.mark.parametrize("generalized", [False, True])
def test_persisted_exclusion_survives_reload_without_local_trial_and_only_releases_on_positive_online(generalized):
    c = run(setup())
    assert manual(c).removed == 2
    clients = tuple(c.exists)
    opts = replace(OPTIONS, rule1=False, simulation=True, rediscovery_allowed=False)
    after = run(setup(options=opts, generalized=generalized, store=c.store, journal=c.journal, clients=clients))
    assert after.rt.diagnostics.cleaned_clients == 2 and after.rt.is_discovery_excluded(A)
    after.poll.evidence.return_value = replace(SOURCE, online=SOURCE.online + (A,))
    run(after.rt.async_observe(after.poll))
    assert after.rt.is_discovery_excluded(A)
    after.rt.engine.set_rediscovery_allowed(True)
    after.poll.evidence.return_value = SOURCE
    run(after.rt.async_observe(after.poll))
    assert after.rt.is_discovery_excluded(A)
    after.poll.evidence.return_value = replace(SOURCE, online=SOURCE.online + (A,))
    run(after.rt.async_observe(after.poll))
    assert not after.rt.is_discovery_excluded(A)
    assert after.store.data["suppressed"] == [B] and after.store.data["cleaned"] == [A, B]
    after.rt.registry_remove.assert_not_called()


def test_positive_only_never_proposes_a_removal_even_if_rule1_is_enabled():
    engine = CleanupEngine(OPTIONS, max_gap_seconds=20)
    engine.record_confirmed_removal(A)
    evidence = rollout_evidence(SOURCE, replace(REG, clients=tuple(c for c in BASE if c.mac != A)),
                                ENTRY, positive_only=True)
    engine.observe(evidence.observation, now=0)
    assert not engine.observe(evidence.observation, now=11).decisions
    assert engine.is_suppressed(A)


def test_second_candidate_reconnect_stops_batch_and_preserves_first_receipt():
    from custom_components.tplink_router.cleanup_feedback import format_report

    c = run(setup())
    c.rt.refresh_evidence.side_effect = [SOURCE, replace(SOURCE, online=SOURCE.online + (B,))]
    report = manual(c)
    assert report.removed == 1 and report.status == "removal_vetoed"
    assert c.rt.registry_remove.call_count == 1
    assert c.rt.diagnostics.cleaned_clients == 1 and c.rt.is_discovery_excluded(A)
    assert {x.mac for x in c.exists} == {ROUTER, HARDWARE, B, C}
    assert c.journal.data == {}
    _, body = format_report(report)
    assert "1 device(s) removed" in body and "could not be completed" in body


def test_second_candidate_transaction_failure_keeps_first_confirmed_count_and_holds_target():
    c = run(setup())
    original = c.rt.registry_remove.side_effect

    def remove(plan):
        if plan.mac == B:
            raise OSError("second removal failed")
        original(plan)

    c.rt.registry_remove.side_effect = remove
    report = manual(c)
    assert report.removed == 1 and report.status == "observation_or_storage_error"
    assert c.rt.diagnostics.cleaned_clients == 1
    assert c.rt.is_discovery_excluded(A) and c.rt.is_discovery_held(B)
    assert c.journal.data["phase"] == "intent"
    assert c.journal.data["plan"]["mac"] == B
    assert c.rt.manual_cleanup_blocked


def test_batch_age_limit_stops_before_next_transaction():
    c = run(setup())

    def elapsed(plan):
        c.clock.return_value = 32

    c.rt.after_removal.side_effect = elapsed
    report = manual(c)
    assert report.removed == 1 and report.status == "removal_committed"
    assert c.rt.refresh_evidence.await_count == 1
    assert c.rt.registry_remove.call_count == 1
    assert c.journal.data == {}


def test_other_candidate_online_during_refresh_loses_old_decision():
    c = run(setup())
    c.rt.refresh_evidence.side_effect = [replace(SOURCE, online=SOURCE.online + (B,)), SOURCE]
    report = manual(c)
    assert report.removed == 1
    assert {x.mac for x in c.exists} == {ROUTER, HARDWARE, B, C}
    assert c.rt.preview["generalized_cleanup"]["candidates"] == 0
    assert B not in c.rt.engine.snapshot()["offline_seconds"]
    assert c.rt.refresh_evidence.await_count == 1
    c.rt.refresh_evidence.side_effect = None
    c.clock.return_value += 1
    assert manual(c).removed == 0
    assert c.rt.engine.snapshot()["offline_seconds"][B] == 0
    c.clock.return_value += 11
    assert manual(c).removed == 1


def test_simulation_candidate_count_is_preserved():
    c = run(setup(options=replace(OPTIONS, simulation=True)))
    assert manual(c).candidates == 2
    assert c.rt.preview["generalized_cleanup"]["candidates"] == 2
    c.rt.registry_remove.assert_not_called()


@pytest.mark.parametrize("generalized", [False, True])
@pytest.mark.parametrize("rediscovery", [False, True])
def test_partial_protection_read_allows_only_positive_rediscovery(generalized, rediscovery):
    c = run(setup())
    assert manual(c).removed == 2
    opts = replace(OPTIONS, rule1=True, rediscovery_allowed=rediscovery)
    after = run(setup(options=opts, generalized=generalized, store=c.store, journal=c.journal,
                      clients=tuple(c.exists)))
    after.poll.evidence.return_value = replace(SOURCE, online=SOURCE.online + (A,),
                                             mesh=ProtectionRead())
    run(after.rt.async_observe(after.poll))
    assert after.rt.is_discovery_excluded(A) is not rediscovery
    assert after.rt.is_discovery_excluded(B)
    assert after.rt.diagnostics.cleaned_clients == 2
    after.rt.registry_remove.assert_not_called()
    if rediscovery:
        assert after.store.data["suppressed"] == [B]


def test_positive_only_partial_evidence_never_authorizes_removal():
    source = replace(SOURCE, online=SOURCE.online + (A,), mesh=ProtectionRead())
    evidence = rollout_evidence(source, REG, ENTRY, positive_only=True)
    assert evidence.observation.reliable and not evidence.observation.protection_complete
    assert not evidence.observation.known and not evidence.observation.offline and not evidence.observation.uncertain
    assert not rollout_evidence(source, REG, ENTRY).observation.reliable


@pytest.mark.parametrize("positive", [True, False])
def test_startup_conflict_recovers_only_on_positive_protection(positive):
    c = run(setup())
    assert manual(c).removed == 2
    # A protected client was recreated while its exclusion remained stored.
    opts = replace(OPTIONS, rediscovery_allowed=False)
    after = run(setup(options=opts, generalized=True, store=c.store, journal=c.journal,
                      clients=tuple(c.exists) + (client(A),)))
    assert after.rt.status == "exclusion_registry_review"
    after.poll.evidence.return_value = replace(
        SOURCE, reservations=ProtectionRead((A,)) if positive else EMPTY, mesh=ProtectionRead(),
    )
    run(after.rt.async_observe(after.poll))
    assert after.rt.manual_cleanup_blocked is not positive
    assert after.rt.is_discovery_excluded(A) is not positive
    assert after.rt.is_discovery_excluded(B)
    assert after.rt.diagnostics.cleaned_clients == 2
    after.rt.registry_remove.assert_not_called()
    if positive:
        assert after.store.data["suppressed"] == [B]
        assert after.rt.status == "waiting_for_poll"


def test_reconciliation_storage_failure_remains_blocked():
    c = run(setup())
    assert manual(c).removed == 2
    opts = replace(OPTIONS, rediscovery_allowed=False)
    after = run(setup(options=opts, store=c.store, journal=c.journal,
                      clients=tuple(c.exists) + (client(A),)))
    assert after.rt.manual_cleanup_blocked
    after.poll.evidence.return_value = replace(SOURCE, reservations=ProtectionRead((A,)), mesh=ProtectionRead())
    after.rt.persistence.async_save = AsyncMock(side_effect=OSError("save failure"))
    run(after.rt.async_observe(after.poll))
    assert after.rt.status == "observation_or_storage_error"
    assert after.rt.is_discovery_excluded(A)
    assert after.rt.manual_cleanup_blocked
    after.rt.registry_remove.assert_not_called()


def test_invalid_observation_does_not_report_zero_eligible_candidates():
    c = run(setup())
    c.poll.evidence.return_value = replace(SOURCE, mesh=ProtectionRead())
    report = manual(c)
    assert report.candidates is None and report.removed == 0
    assert "candidates" not in c.rt.preview["generalized_cleanup"]
