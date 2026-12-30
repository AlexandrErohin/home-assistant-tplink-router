"""Explicit operational policy for R1; not semantic source qualification."""
from dataclasses import replace

from .cleanup_observation import CleanupEvidence, build_observation
from .cleanup_preview import summarize_registry_comparison
from .client_cleanup import Observation


RAW_PROTECTIONS = frozenset({"mesh", "reservations", "blocked"})


def rollout_evidence(source, registry, entry_id, *, positive_only=False):
    """Use only structurally valid, fresh observations; never waive unknown registry checks.

    Absence-as-offline is an explicitly accepted operational assumption, not a
    proven exhaustive online list. Positive-only mode maintains prior exclusions
    independently of that acceptance, without authorizing any cleanup decision.
    """
    invalid = CleanupEvidence(Observation())
    comparison = summarize_registry_comparison(source, registry, entry_id)
    if (comparison["status"] != "unqualified" or not source.online
            or (not positive_only and comparison["unknown_protection_sources"])):
        return invalid
    clients = tuple(replace(client, client_only=False)
                    if not any(entity.startswith("device_tracker.") for entity in client.entity_ids)
                    else client for client in registry.clients)
    evidence = build_observation(replace(source, online_coverage_qualified=not positive_only),
                                 replace(registry, clients=clients), entry_id=entry_id)
    if (not evidence.observation.reliable
            or (not positive_only and not evidence.observation.protection_complete)):
        return invalid
    if positive_only:
        evidence = replace(evidence, observation=replace(evidence.observation, known=(), offline=(), uncertain=()))
    return evidence
