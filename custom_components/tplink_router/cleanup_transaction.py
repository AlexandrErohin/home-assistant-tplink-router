"""Journalled registry removal with optional post-intent evidence refresh."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Protocol

from .cleanup_removal import RemovalPlan
from .mac_identity import canonical_mac


@dataclass(frozen=True)
class PendingRemoval:
    plan: RemovalPlan
    phase: str = "intent"

    def dump(self) -> dict:
        data = asdict(self.plan)
        data["entity_ids"] = list(self.plan.entity_ids)
        return {"plan": data, "phase": self.phase}

    @classmethod
    def load(cls, data: dict, entry_id: str) -> PendingRemoval:
        if (not isinstance(data, dict) or set(data) != {"plan", "phase"}
                or data["phase"] not in ("intent", "removed")):
            raise ValueError("Invalid removal journal")
        raw = data["plan"]
        if not isinstance(raw, dict) or set(raw) != {"entry_id", "mac", "device_id", "entity_ids"}:
            raise ValueError("Invalid removal plan")
        ids = raw["entity_ids"]
        mac = canonical_mac(raw["mac"])
        if (not entry_id or raw["entry_id"] != entry_id or mac != raw["mac"]
                or int(mac[:2], 16) & 3 != 2 or not isinstance(raw["device_id"], str)
                or not raw["device_id"] or not isinstance(ids, list) or not ids
                or any(not isinstance(item, str) or not item for item in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("Invalid removal identity")
        return cls(RemovalPlan(entry_id, mac, raw["device_id"], tuple(ids)), data["phase"])


class Journal(Protocol):
    async def async_load(self) -> dict | None: ...
    async def async_save(self, data: dict) -> None: ...
    async def async_remove(self) -> None: ...


class RemovalTransaction:
    """Caller holds the lifecycle lock and suspends discovery during mutation.

    Once written, the intent remains pending on interruption. Recovery never
    retries a deletion automatically. An intent without a receipt is ambiguous.
    """

    def __init__(self, journal: Journal, entry_id: str):
        self.journal = journal
        self.entry_id = entry_id

    async def pending(self) -> PendingRemoval | None:
        data = await self.journal.async_load()
        if data is None or data == {}:
            return None
        return PendingRemoval.load(data, self.entry_id)

    async def execute(
        self, plan: RemovalPlan, *, live_qualified: bool = False,
        revalidate: Callable[[], RemovalPlan | None],
        remove: Callable[[RemovalPlan], None], absent: Callable[[RemovalPlan], bool],
        refresh: Callable[[], Awaitable[bool]] | None = None,
    ) -> str:
        """No await between final revalidation, registry mutation and absence check."""
        if live_qualified is not True:
            return "closed"
        if await self.pending() is not None:
            return "pending_review"
        intent = PendingRemoval.load(PendingRemoval(plan).dump(), self.entry_id)
        if revalidate() != plan:
            return "vetoed"
        await self.journal.async_save(intent.dump())
        if refresh is not None and await refresh() is not True:
            await self.journal.async_save({})
            return "vetoed"
        if revalidate() != plan:
            await self.journal.async_save({})
            return "vetoed"
        remove(plan)
        if absent(plan) is not True:
            return "pending_review"
        await self.journal.async_save(PendingRemoval(plan, "removed").dump())
        return "removed_pending_commit"

    async def async_finish(
        self, *, absent: Callable[[RemovalPlan], bool],
        persist_confirmed: Callable[[RemovalPlan], Awaitable[None]],
    ) -> str:
        """Idempotent receipt recovery; the caller must keep discovery suspended."""
        pending = await self.pending()
        if pending is None:
            return "idle"
        if pending.phase != "removed" or absent(pending.plan) is not True:
            return "pending_review"
        await persist_confirmed(pending.plan)
        if absent(pending.plan) is not True:
            return "pending_review"
        await self.journal.async_save({})
        return "committed"

    async def async_remove(self) -> None:
        """Only on config-entry removal, never on a normal unload."""
        await self.journal.async_remove()


def create_removal_transaction(hass, entry_id: str) -> RemovalTransaction:
    from homeassistant.helpers.storage import Store

    return RemovalTransaction(Store(hass, 1, f"tplink_router.cleanup_removal.{entry_id}", private=True), entry_id)
