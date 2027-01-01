import asyncio
import json
from dataclasses import replace

import pytest

from custom_components.tplink_router.client_cleanup import (
    CleanupEngine,
    CleanupOptions,
    Observation,
    CleanupPersistence,
    cleanup_store_key,
    canonical_mac,
)


MAC = "02:11:22:33:44:55"
OTHER = "06:11:22:33:44:55"
OFFLINE = Observation(known=[MAC], offline=[MAC], protected=[], reliable=True)


def engine(**options):
    return CleanupEngine(CleanupOptions(rule1=True, **options), max_gap_seconds=3600)


def age(subject, observation=OFFLINE):
    for now in range(0, 86401, 3600):
        subject.observe(observation, now=now)
    return subject.observe(observation, now=86401)


def test_incomplete_coverage_holds_elapsed_offline_time():
    subject = engine(offline_seconds=10)
    subject.observe(OFFLINE, now=0)
    subject.observe(OFFLINE, now=11)
    held = subject.observe(replace(OFFLINE, online=[], offline=[], coverage_complete=False), now=12)
    assert held.status == "ok" and held.decisions == ()
    assert subject.snapshot()["offline_seconds"][MAC] == 11
    resumed = subject.observe(OFFLINE, now=13)
    assert resumed.decisions[0].candidate


def test_defaults_and_independent_rule2_gate():
    for options, r2 in [(CleanupOptions(), "disabled"), (CleanupOptions(rule2=True), "inventory_unqualified")]:
        subject = CleanupEngine(options, max_gap_seconds=3600)
        result = age(subject)
        assert result.rule2_status == r2
        assert result.decisions[0].reason == "disabled"
        assert subject.snapshot() == {"offline_seconds": {}, "suppressed": [], "cleaned": []}
    result = age(engine(rule2=True))
    assert result.rule2_status == "inventory_unqualified"
    assert result.decisions[0].candidate


@pytest.mark.parametrize("raw", ["021122334455", "02-11-22-33-44-55", "0211.2233.4455", " 02:11:22:33:44:55 "])
def test_normalization(raw):
    assert canonical_mac(raw) == MAC
    result = age(engine(), replace(OFFLINE, offline=[raw]))
    assert result.decisions[0].mac == MAC
    assert result.decisions[0].candidate


@pytest.mark.parametrize("raw", ["", "not-a-mac", "02:11:22:33:44", None, 123])
def test_invalid_identity_fails_closed(raw):
    subject = engine()
    age(subject)
    assert subject.observe(replace(OFFLINE, offline=[raw]), now=86402).status == "unreliable_observation"
    assert subject.snapshot()["offline_seconds"] == {}


@pytest.mark.parametrize("mac", ["00:11:22:33:44:55", "01:11:22:33:44:55", "03:11:22:33:44:55", "ff:ff:ff:ff:ff:ff"])
def test_universal_or_group_not_eligible(mac):
    result = age(engine(), replace(OFFLINE, known=[mac], offline=[mac]))
    assert result.decisions[0].reason == "not_local_unicast"


def test_strict_threshold_and_simulation():
    subject = engine()
    for now in range(0, 86400, 3600):
        subject.observe(OFFLINE, now=now)
    for now in (86399, 86400):
        assert subject.observe(OFFLINE, now=now).decisions[0].reason == "threshold_not_exceeded"
    decision = subject.observe(OFFLINE, now=86401).decisions[0]
    assert decision.candidate and not decision.live_candidate
    with pytest.raises(ValueError):
        subject.record_removed(decision)
    assert not subject.is_suppressed(MAC)


@pytest.mark.parametrize("observation", [
    replace(OFFLINE, reliable=False),
    replace(OFFLINE, offline=[]),
    replace(OFFLINE, offline=[], online=[MAC]),
    replace(OFFLINE, online=[MAC]),
    replace(OFFLINE, known=[MAC, "021122334455"]),
    replace(OFFLINE, offline=[MAC, "021122334455"]),
    replace(OFFLINE, known=[]),
])
def test_interruption_resets_continuity(observation):
    subject = engine()
    age(subject)
    subject.observe(observation, now=86402)
    decision = subject.observe(OFFLINE, now=86403).decisions[0]
    assert not decision.candidate and decision.offline_seconds == 0


@pytest.mark.parametrize("now", [86401 + 3601, 0, float("nan"), float("inf")])
def test_clock_gap_or_invalid_time(now):
    subject = engine()
    age(subject)
    result = subject.observe(OFFLINE, now=now)
    assert not any(decision.candidate for decision in result.decisions)


def test_configurable_threshold_and_max_gap():
    subject = CleanupEngine(CleanupOptions(rule1=True, offline_seconds=10), max_gap_seconds=10)
    subject.observe(OFFLINE, now=0)
    assert not subject.observe(OFFLINE, now=10).decisions[0].candidate
    assert subject.observe(OFFLINE, now=11).decisions[0].candidate
    subject.invalidate()
    assert not subject.observe(OFFLINE, now=12).decisions[0].candidate


@pytest.mark.parametrize("protected, reason", [(None, "protection_unknown"), ([MAC], "protected")])
def test_protection_overrides_age(protected, reason):
    result = age(engine(simulation=False), replace(OFFLINE, protected=protected))
    assert result.decisions[0].reason == reason
    assert not result.decisions[0].live_candidate


def test_ambiguous_protection_fails_closed():
    result = age(engine(simulation=False), replace(OFFLINE, protected=[MAC, "021122334455"]))
    assert result.status == "unreliable_observation"


def test_current_live_decision_and_reconnection():
    subject = engine(simulation=False)
    stale = age(subject).decisions[0]
    current = subject.observe(OFFLINE, now=86402).decisions[0]
    with pytest.raises(ValueError):
        subject.record_removed(stale)
    with pytest.raises(ValueError):
        subject.record_removed(replace(current))
    subject.record_removed(current)
    assert subject.is_suppressed("021122334455")
    assert not subject.is_suppressed(OTHER)
    assert subject.observe(OFFLINE, now=86403).decisions[0].reason == "already_removed"
    subject.observe(replace(OFFLINE, offline=[], online=[MAC]), now=86404)
    assert not subject.is_suppressed(MAC)
    assert subject.observe(OFFLINE, now=86405).decisions[0].offline_seconds == 0


def test_suppression_restart_and_positive_protection():
    subject = engine(simulation=False)
    subject.record_removed(age(subject).decisions[0])
    state = json.loads(json.dumps(subject.snapshot()))
    restored = CleanupEngine(subject.options, max_gap_seconds=3600, state=state)
    assert restored.is_suppressed(MAC)
    restored.observe(OFFLINE, now=1)
    assert restored.is_suppressed(MAC)
    restored.observe(replace(OFFLINE, protected=None), now=2)
    assert restored.is_suppressed(MAC)
    restored.invalidate()
    assert restored.is_suppressed(MAC)
    restored.observe(replace(OFFLINE, protected=[MAC]), now=3)
    assert restored.snapshot()["suppressed"] == []
    for options in (CleanupOptions(), CleanupOptions(rule1=True)):
        disabled = CleanupEngine(options, max_gap_seconds=3600, state=state)
        assert disabled.snapshot()["suppressed"] == [MAC]
        assert disabled.is_suppressed(MAC)


def test_restart_does_not_count_unobserved_time():
    subject = engine()
    age(subject)
    restored = CleanupEngine(subject.options, max_gap_seconds=3600, state=subject.snapshot())
    assert restored.snapshot()["offline_seconds"][MAC] == 86401
    assert restored.observe(OFFLINE, now=999999).decisions[0].offline_seconds == 0


@pytest.mark.parametrize("state", [
    {}, {"offline_seconds": {}, "suppressed": ["not-a-mac"]},
    {"offline_seconds": {MAC: -1}, "suppressed": []},
    {"offline_seconds": {MAC: True}, "suppressed": []},
    {"offline_seconds": {"021122334455": 1}, "suppressed": []},
    {"offline_seconds": {}, "suppressed": ["00:11:22:33:44:55"]},
    {"offline_seconds": {}, "suppressed": [MAC, MAC]},
])
def test_malformed_state_rejected(state):
    with pytest.raises(ValueError):
        CleanupEngine(CleanupOptions(rule1=True), max_gap_seconds=3600, state=state)


class MemoryStore:
    def __init__(self):
        self.data = None
        self.saves = 0
        self.fail = False

    async def async_load(self):
        if self.fail:
            raise OSError("read failed")
        return self.data

    async def async_save(self, data):
        if self.fail:
            raise OSError("write failed")
        self.data = json.loads(json.dumps(data))
        self.saves += 1

    async def async_remove(self):
        self.data = None


def test_persistence_roundtrip_isolation_and_removal():
    async def scenario():
        a, b = MemoryStore(), MemoryStore()
        first, second = CleanupPersistence(a), CleanupPersistence(b)
        options = CleanupOptions(rule1=True, simulation=False)
        subject = await first.async_load(options, max_gap_seconds=3600)
        subject.record_removed(age(subject).decisions[0])
        await first.async_save(subject)
        await first.async_save(subject)
        assert a.saves == 1 and b.data is None
        restored = await first.async_load(options, max_gap_seconds=3600)
        restored.observe(OFFLINE, now=1)
        assert restored.is_suppressed(MAC)
        unrelated = await second.async_load(options, max_gap_seconds=3600)
        assert unrelated.snapshot() == {"offline_seconds": {}, "suppressed": [], "cleaned": []}
        await first.async_remove()
        assert a.data is None
        assert cleanup_store_key("a") != cleanup_store_key("b")

    asyncio.run(scenario())


def test_storage_failure_is_not_swallowed_or_marked_saved():
    async def scenario():
        storage = MemoryStore()
        persistence = CleanupPersistence(storage)
        options = CleanupOptions(rule1=True)
        subject = await persistence.async_load(options, max_gap_seconds=3600)
        subject.observe(OFFLINE, now=1)
        storage.fail = True
        with pytest.raises(OSError):
            await persistence.async_save(subject)
        with pytest.raises(OSError):
            await persistence.async_load(options, max_gap_seconds=3600)
        storage.fail = False
        await persistence.async_save(subject)
        assert storage.saves == 1

    asyncio.run(scenario())


def test_rediscovery_switch_blocks_only_previously_removed_macs():
    subject = engine(simulation=False, rediscovery_allowed=False)
    subject.record_removed(age(subject).decisions[0])
    online = replace(OFFLINE, known=[], offline=[], online=[MAC, OTHER])
    subject.observe(online, now=86402)
    assert subject.is_suppressed(MAC)
    assert not subject.is_suppressed(OTHER)
    assert subject.diagnostics.cleaned_clients == 1
    assert subject.diagnostics.excluded_clients == 1
    assert subject.diagnostics.excluded_online_clients == 1
    subject.set_rediscovery_allowed(True)
    assert subject.is_suppressed(MAC)
    subject.observe(online, now=86403)
    assert not subject.is_suppressed(MAC)
    assert subject.diagnostics.cleaned_clients == 1
    assert subject.diagnostics.excluded_clients == 0
    assert subject.diagnostics.excluded_online_clients == 0
    subject.set_rediscovery_allowed(False)
    assert not subject.is_suppressed(MAC)


def test_switch_on_does_not_restore_offline_or_unobserved_clients():
    subject = engine(simulation=False, rediscovery_allowed=False)
    subject.record_removed(age(subject).decisions[0])
    subject.set_rediscovery_allowed(True)
    subject.observe(OFFLINE, now=86402)
    assert subject.is_suppressed(MAC)
    subject.observe(replace(OFFLINE, offline=[], online=[MAC], reliable=False), now=86403)
    assert subject.is_suppressed(MAC)
    assert subject.diagnostics.excluded_online_clients is None
    subject.observe(replace(OFFLINE, known=[], offline=[]), now=86404)
    assert subject.is_suppressed(MAC)


@pytest.mark.parametrize("options", [
    CleanupOptions(rediscovery_allowed=False),
    CleanupOptions(rule1=True, rediscovery_allowed=False),
    CleanupOptions(rule2=True, rediscovery_allowed=False),
])
def test_existing_exclusions_independent_of_rules_and_simulation(options):
    subject = engine(simulation=False, rediscovery_allowed=False)
    subject.record_removed(age(subject).decisions[0])
    restored = CleanupEngine(options, max_gap_seconds=3600, state=subject.snapshot())
    assert restored.diagnostics.excluded_online_clients is None
    restored.observe(replace(OFFLINE, known=[], offline=[], online=[MAC]), now=1)
    assert restored.is_suppressed(MAC)
    assert restored.diagnostics.excluded_online_clients == 1
    restored.set_rediscovery_allowed(True)
    restored.observe(replace(OFFLINE, known=[], offline=[], online=[MAC]), now=2)
    assert not restored.is_suppressed(MAC)


def test_protection_overrides_closed_switch():
    subject = engine(simulation=False, rediscovery_allowed=False)
    subject.record_removed(age(subject).decisions[0])
    subject.observe(replace(OFFLINE, offline=[], online=[MAC], protected=[MAC]), now=86402)
    assert not subject.is_suppressed(MAC)
    assert subject.diagnostics.cleaned_clients == 1
    assert subject.diagnostics.excluded_online_clients == 0


def test_history_counts_distinct_macs_across_repeat_removals_and_restart():
    subject = engine(simulation=False)
    subject.record_removed(age(subject).decisions[0])
    subject.observe(replace(OFFLINE, known=[], offline=[], online=[MAC]), now=86402)
    for now in range(90000, 176401, 3600):
        subject.observe(OFFLINE, now=now)
    subject.record_removed(subject.observe(OFFLINE, now=176401).decisions[0])
    assert subject.diagnostics.cleaned_clients == 1
    restored = CleanupEngine(subject.options, max_gap_seconds=3600, state=subject.snapshot())
    assert restored.diagnostics.cleaned_clients == 1
    assert restored.diagnostics.excluded_clients == 1
    assert restored.diagnostics.excluded_online_clients is None


def test_legacy_state_migration_and_validation():
    state = {"offline_seconds": {}, "suppressed": [MAC]}
    subject = CleanupEngine(CleanupOptions(), max_gap_seconds=3600, state=state)
    assert subject.snapshot()["cleaned"] == [MAC]
    for cleaned in ([], [MAC, MAC], ["bad"], "bad", [OTHER]):
        with pytest.raises(ValueError):
            CleanupEngine(CleanupOptions(), max_gap_seconds=3600, state={**state, "cleaned": cleaned})


def test_switch_requires_boolean():
    subject = engine()
    with pytest.raises(ValueError):
        subject.set_rediscovery_allowed("false")
    assert subject.options.rediscovery_allowed is True
