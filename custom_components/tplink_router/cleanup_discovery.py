"""One discovery policy for client trackers, Wi-Fi sensors and blocked switches."""
from .mac_identity import canonical_mac


def client_discovery_allowed(coordinator, mac):
    """Only filter durable exclusions, never router or mesh infrastructure.

    Positive current or cached protection is a conservative bypass, not a
    qualified release of the stored exclusion. Normal online status alone is
    not protection: the global rediscovery switch governs that case.
    """
    runtime = getattr(coordinator, "cleanup_runtime", None)
    if runtime is None:
        return True
    if runtime.is_discovery_held(mac) is True:
        return False
    if runtime.is_discovery_excluded(mac) is not True:
        return True
    identity = canonical_mac(mac)

    def matches(raw):
        try:
            return canonical_mac(raw) == identity
        except ValueError:
            return False

    if matches(getattr(getattr(coordinator, "status", None), "lan_macaddr", None)):
        return True
    for name in ("mesh_nodes", "reservations", "blocked_devices"):
        rows = getattr(coordinator, name, None)
        if isinstance(rows, (list, tuple)) and any(matches(getattr(row, "macaddr", None)) for row in rows):
            return True
    return False


def registry_exclusions_clear(devices, entries, entry_id, macs):
    """Check device matches and orphan client entity identities, not display IDs."""
    try:
        identities = {canonical_mac(mac) for mac in macs}
        if not identities:
            return True
        if devices.async_get_devices(
            connections={("mac", mac) for mac in identities},
            identifiers={("tplink_router", mac) for mac in identities},
        ):
            return False
        prefix = f"{entry_id}_tplink_router_"
        for entry in entries:
            if entry.config_entry_id != entry_id or entry.platform != "tplink_router":
                continue
            if not entry.unique_id.startswith(prefix):
                continue
            rest = entry.unique_id[len(prefix):]
            for marker in ("mesh_", "blocked_"):
                if rest.startswith(marker):
                    rest = rest[len(marker):]
                    break
            try:
                mac = canonical_mac(rest.split("_", 1)[0])
            except ValueError:
                continue
            if mac in identities:
                return False
        return True
    except (AttributeError, TypeError, ValueError):
        return False
