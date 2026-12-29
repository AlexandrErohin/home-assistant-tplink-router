import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from custom_components.tplink_router.cleanup_cycle import ProtectionRecovery, run_removal_batch


class Capture:
    def __init__(self):
        self.fresh = {}

    def read(self, source, getter):
        self.fresh[source] = None
        rows = getter()
        self.fresh[source] = rows
        return rows


def test_recovery_reprobes_missing_after_cooldown_without_fabricating_data():
    recovery = ProtectionRecovery()
    router = SimpleNamespace(get=Mock(side_effect=[OSError(), []]))
    logger = Mock()
    for _ in range(3):
        capture = Capture()
        assert recovery.read('reservations', router, 'get', None, logger, capture) is None
        assert capture.fresh.get('reservations') is None
    capture = Capture()
    assert recovery.read('reservations', router, 'get', None, logger, capture) == []
    assert capture.fresh['reservations'] == []
    assert router.get.call_count == 2


def test_failure_retains_display_cache_but_next_poll_retries_fresh():
    recovery = ProtectionRecovery()
    previous = [object()]
    router = SimpleNamespace(get=Mock(side_effect=[OSError(), [object()]]))
    capture = Capture()
    assert recovery.read('mesh', router, 'get', previous, Mock(), capture) is previous
    assert capture.fresh['mesh'] is None
    fresh = Capture()
    result = recovery.read('mesh', router, 'get', previous, Mock(), fresh)
    assert result is fresh.fresh['mesh'] and result != previous
    assert router.get.call_count == 2


@pytest.mark.parametrize('bad', [None, {}, False, 'invalid'])
def test_non_sequence_is_not_a_successful_recovery(bad):
    recovery = ProtectionRecovery()
    router = SimpleNamespace(get=Mock(return_value=bad))
    assert recovery.read('blocked', router, 'get', None, Mock(), Capture()) is None


def test_disabled_and_unsupported_sources_are_not_repeated():
    recovery = ProtectionRecovery()
    router = SimpleNamespace(get=Mock(side_effect=NotImplementedError()))
    for _ in range(10):
        assert recovery.read('disabled', router, 'get', None, Mock(), Capture(), enabled=False) is None
        assert recovery.read('blocked', router, 'get', None, Mock(), Capture()) is None
        assert recovery.read('missing', router, 'absent', None, Mock(), Capture()) is None
    router.get.assert_called_once()


@pytest.mark.parametrize('multiple,expected', [(True, [1, 2, 3]), (False, [1, 2])])
def test_serial_batch_skips_non_candidates_and_unplannable(multiple, expected):
    seen = []
    decisions = [SimpleNamespace(live_candidate=n != 0, number=n) for n in range(4)]

    async def attempt(decision):
        seen.append(decision.number)
        return None if decision.number == 1 else True

    asyncio.run(run_removal_batch(decisions, attempt, lambda: True, multiple=multiple))
    assert seen == expected


def test_batch_stops_at_veto_or_expired_cycle():
    seen = []
    decisions = [SimpleNamespace(live_candidate=True, number=n) for n in range(4)]

    async def attempt(decision):
        seen.append(decision.number)
        return decision.number != 1

    asyncio.run(run_removal_batch(decisions, attempt, lambda: True, multiple=True))
    assert seen == [0, 1]
    seen.clear()
    asyncio.run(run_removal_batch(decisions, attempt, lambda: len(seen) < 1, multiple=True))
    assert seen == [0]


def test_batch_exception_stops_remaining_candidates():
    seen = []

    async def attempt(decision):
        seen.append(decision.number)
        raise OSError('journal failure')

    decisions = [SimpleNamespace(live_candidate=True, number=n) for n in range(3)]
    with pytest.raises(OSError):
        asyncio.run(run_removal_batch(decisions, attempt, lambda: True, multiple=True))
    assert seen == [0]
