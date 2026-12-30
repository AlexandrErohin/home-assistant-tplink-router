"""Private per-entry persistence for client cleanup (not yet lifecycle-wired)."""
from __future__ import annotations

from typing import Protocol

from .client_cleanup import CleanupEngine, CleanupOptions


STORE_VERSION = 1


def cleanup_store_key(entry_id: str) -> str:
    return f"tplink_router.client_cleanup.{entry_id}"


class CleanupStorage(Protocol):
    async def async_load(self) -> dict | None: ...
    async def async_save(self, data: dict) -> None: ...
    async def async_remove(self) -> None: ...


class CleanupPersistence:
    """Propagate storage errors; the caller must suspend cleanup on failure."""

    def __init__(self, storage: CleanupStorage):
        self._storage = storage
        self._saved: dict | None = None

    async def async_load(self, options: CleanupOptions, *, max_gap_seconds: float) -> CleanupEngine:
        data = await self._storage.async_load()
        engine = CleanupEngine(options, max_gap_seconds=max_gap_seconds, state=data)
        self._saved = data
        return engine

    async def async_save(self, engine: CleanupEngine) -> None:
        data = engine.snapshot()
        if data != self._saved:
            await self._storage.async_save(data)
            self._saved = data

    async def async_remove(self) -> None:
        await self._storage.async_remove()
        self._saved = None


def create_cleanup_persistence(hass, entry_id: str) -> CleanupPersistence:
    # Same private HA Store mechanism as the existing Wi-Fi change store.
    from homeassistant.helpers.storage import Store

    return CleanupPersistence(Store(hass, STORE_VERSION, cleanup_store_key(entry_id), private=True))
