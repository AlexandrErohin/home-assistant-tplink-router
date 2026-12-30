"""Bounded cleanup cycles and recovery of optional protection reads."""


async def run_removal_batch(decisions, attempt, can_continue, *, multiple=False):
    """Drain current candidates serially; None skips, False stops, True commits."""
    for decision in decisions:
        if not decision.live_candidate:
            continue
        if not can_continue():
            break
        outcome = await attempt(decision)
        if outcome is False or (outcome is True and not multiple):
            break


class ProtectionRecovery:
    """Retry unknown optional reads without treating a cached value as fresh evidence."""

    def __init__(self):
        self._cooldown = {}
        self._unsupported = set()

    def read(self, source, router, method, previous, logger, capture, *, enabled=True):
        if not enabled or source in self._unsupported:
            return previous
        if previous is None and self._cooldown.get(source, 0) > 0:
            self._cooldown[source] -= 1
            return previous
        getter = getattr(router, method, None)
        if not callable(getter):
            self._unsupported.add(source)
            return previous
        try:
            rows = capture.read(source, getter) if capture is not None else getter()
        except NotImplementedError:
            self._unsupported.add(source)
            return previous
        except Exception:
            logger.debug("TP-Link protection read failed: %s", source, exc_info=True)
            rows = None
        if not isinstance(rows, (list, tuple)):
            # Missing sources are probed at most once every three ordinary polls.
            # Previously working sources are retried on the next poll.
            self._cooldown[source] = 2 if previous is None else 0
            return previous
        self._cooldown.pop(source, None)
        return rows
