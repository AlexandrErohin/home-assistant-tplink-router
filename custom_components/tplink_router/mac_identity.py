"""MAC identity normalization without Home Assistant dependencies."""
import re


_MAC_HEX_RE = re.compile(r"^[0-9A-Fa-f]{12}$")


def canonical_mac(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Invalid MAC address type")
    cleaned = value.strip().replace("-", "").replace(":", "").replace(".", "")
    if not _MAC_HEX_RE.fullmatch(cleaned):
        raise ValueError("Invalid MAC address")
    cleaned = cleaned.lower()
    return ":".join(cleaned[i:i + 2] for i in range(0, 12, 2))
