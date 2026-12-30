"""Forget client-only platform cache entries after a committed deletion."""
from .mac_identity import canonical_mac


class CleanupPlatformCaches:
    def __init__(self):
        self._caches = {}

    def register(self, cache):
        token = object()
        self._caches[token] = cache

        def unregister():
            self._caches.pop(token, None)

        return unregister

    def forget(self, mac):
        identity = canonical_mac(mac)
        for cache in self._caches.values():
            for key in tuple(cache):
                raw = key[0] if isinstance(key, tuple) else key
                try:
                    matches = canonical_mac(raw) == identity
                except ValueError:
                    matches = False
                if matches:
                    if isinstance(cache, set):
                        cache.discard(key)
                    else:
                        cache.pop(key, None)


def register_client_cache(coordinator, entry, cache):
    caches = getattr(coordinator, "cleanup_platform_caches", None)
    if isinstance(caches, CleanupPlatformCaches):
        entry.async_on_unload(caches.register(cache))


def platform_entities_absent(plan, platforms, states):
    """Registry removal triggers Core entity teardown asynchronously."""
    return all(states.get(entity_id) is None and all(
        entity_id not in platform.entities for platform in platforms
    ) for entity_id in plan.entity_ids)
