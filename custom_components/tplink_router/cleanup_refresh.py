"""Strict, read-only revalidation session, used only for a live removal proposal."""
from .cleanup_observation import PollCapture


def capture_removal_evidence(router, request):
    """Read protections first, then activity, without using any cached payloads.

    The coordinator owns serialization. A failed read or logout cannot produce
    deletion evidence. Semantic source completeness is a separate qualification.
    """
    capture = PollCapture()

    def collect():
        capture.read("mesh", router.get_mesh_nodes)
        capture.read("reservations", router.get_ipv4_reservations)
        capture.read("blocked", router.get_blocked_devices)
        capture.complete(router.get_status())

    request(router, collect, capture.reset)
    return capture.evidence(session_ok=True, qualified=True)
