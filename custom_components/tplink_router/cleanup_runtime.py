"""Per-entry cleanup lifecycle, preferences, manual requests and feedback."""
from asyncio import current_task
from dataclasses import dataclass, replace
from time import monotonic

from .client_cleanup import CleanupDiagnostics, CleanupOptions, canonical_mac, create_cleanup_persistence
from .cleanup_observation import (
    FieldSimulation, RAW_PROTECTIONS, build_observation, rollout_evidence, setup_router_mac,
    summarize_capture, summarize_registry_comparison,
)
from .cleanup_registry import (
    create_reference_reader, create_registry_deletion, create_removal_transaction,
    platform_entities_absent, prepare_removal, registry_exclusions_clear,
)


@dataclass(frozen=True)
class CleanupQualification:
    status: bool = False
    online_coverage: bool = False
    protections: frozenset[str] = frozenset()
    discovery: bool = False
    live: bool = False


class CleanupRuntime:
    """Consume polls under the coordinator lock, before platform listeners.

    Live execution requires explicit authorization; ambiguous intents are never replayed.
    Normal router polling remains independent of cleanup storage failures.
    """

    def __init__(self, engine, persistence, transaction, read_registry, entry_id, logger,
                 *, qualification=CleanupQualification(), clock=monotonic,
                 exclusions_clear=None, receipt_absent=None, refresh_evidence=None,
                 registry_remove=None, lifecycle_ok=None, after_removal=None, platform_absent=None,
                 field_preview=False, automatic_enabled=False, notifier=None, preview_registry=None,
                 field_simulation=None, generalized=False, persisted_discovery=False):
        self.engine = engine
        self.persistence = persistence
        self.transaction = transaction
        self.read_registry = read_registry
        self.entry_id = entry_id
        self.logger = logger
        self.qualification = qualification
        self.clock = clock
        self.exclusions_clear = exclusions_clear
        self.receipt_absent = receipt_absent
        self.refresh_evidence = refresh_evidence
        self.registry_remove = registry_remove
        self.lifecycle_ok = lifecycle_ok
        self.after_removal = after_removal
        self.platform_absent = platform_absent
        self._retiring = {}
        self._inflight_mac = None
        self.status = "initializing"
        self.evaluation = None
        self._blocked = False
        self._discovery_ready = False
        self._generation = None
        self._last_save = clock()
        self._saved_exclusions = self._exclusions()
        self._online_qualified = False
        self._diagnostic_listeners = []
        self.requested_simulation = True
        self.field_preview = field_preview
        self.preview_registry = preview_registry
        self.field_simulation = field_simulation
        self.generalized = generalized is True
        self.persisted_discovery = persisted_discovery is True or self.generalized
        self.automatic_enabled = automatic_enabled
        self._manual_task = None
        self._manual_report = None
        self.notifier = notifier
        self._last_anomaly = None
        self._removed_this_cycle = 0
        self.preview = None

    @property
    def manual_request_active(self):
        return self._manual_task is not None and self._manual_task is current_task()

    async def async_manual_refresh(self, refresh):
        """Authorize only the task executing this serialized coordinator refresh."""
        if self._manual_task is not None:
            raise CleanupRequestError("A manual cleanup is already in progress")
        self._manual_task = current_task()
        self._manual_report = None
        try:
            await refresh()
            return self._manual_report or CleanupReport(self.engine.options.simulation, "no_observation")
        finally:
            self._manual_task = None
            self._manual_report = None

    @property
    def manual_cleanup_blocked(self):
        return self._blocked

    @property
    def diagnostics(self):
        suppressed, cleaned = self._saved_exclusions
        online = self.engine.diagnostics.excluded_online_clients if self._online_qualified else None
        return CleanupDiagnostics(len(cleaned), len(suppressed), online)

    def add_diagnostic_listener(self, callback):
        self._diagnostic_listeners.append(callback)

        def unsubscribe():
            if callback in self._diagnostic_listeners:
                self._diagnostic_listeners.remove(callback)

        return unsubscribe

    def _exclusions(self):
        snapshot = self.engine.snapshot()
        return snapshot["suppressed"], snapshot["cleaned"]

    def is_discovery_held(self, mac):
        """Do not recreate an entity until Core has completed its removal."""
        try:
            identity = canonical_mac(mac)
        except ValueError:
            return False
        if identity == self._inflight_mac:
            return True
        if identity not in self._retiring:
            return False
        plan = self._retiring[identity]
        if plan is not None:
            try:
                if self.platform_absent(plan) is True:
                    del self._retiring[identity]
                    return False
            except Exception:
                pass
        return True

    def is_discovery_excluded(self, mac):
        """Use durable exclusions plus the in-flight transaction hold."""
        try:
            identity = canonical_mac(mac)
            if not self.persisted_discovery and self.qualification.discovery is not True:
                return False
            return self.is_discovery_held(identity) or identity in self._saved_exclusions[0]
        except ValueError:
            return False

    async def _persist_receipt(self, plan):
        if plan.entry_id != self.entry_id:
            raise ValueError("Foreign removal receipt")
        self.engine.record_confirmed_removal(plan.mac)
        await self.persistence.async_save(self.engine)
        self._saved_exclusions = self._exclusions()
        self._last_save = self.clock()

    def invalidate(self):
        self.engine.invalidate()
        if self.field_simulation is not None:
            self.field_simulation.invalidate()
        self._online_qualified = False
        self.preview = None
        self.evaluation = None
        if not self._blocked:
            self.status = "waiting_for_poll"
        self.notify_diagnostics()

    def notify_diagnostics(self):
        for callback in tuple(self._diagnostic_listeners):
            try:
                callback()
            except Exception:
                self.logger.warning("TP-Link cleanup diagnostic update failed")

    def _block(self, reason):
        self._blocked = True
        self.status = reason
        self.invalidate()
        self.logger.warning("TP-Link cleanup suspended: %s", reason)

    async def async_start(self):
        """Check journal and restored registry before allowing any observations."""
        self._discovery_ready = False
        try:
            pending = await self.transaction.pending()
            if pending is not None:
                if getattr(pending, "phase", None) != "removed" or self.receipt_absent is None:
                    self._block("pending_removal_review")
                    return
                result = await self.transaction.async_finish(
                    absent=self.receipt_absent, persist_confirmed=self._persist_receipt,
                )
                if result != "committed":
                    self._block("pending_removal_review")
                    return
            if self._saved_exclusions[0] and not self._registry_exclusions_clear(self.read_registry()):
                self._block("exclusion_registry_review")
                return
            self._discovery_ready = True
            self.status = "waiting_for_poll"
        except Exception:
            self._block("startup_evidence_error")

    def _registry_exclusions_clear(self, registry):
        return (registry.complete is True and registry.entry_id == self.entry_id
                and not any(client.mac in self._saved_exclusions[0] for client in registry.clients)
                and (self.exclusions_clear is None or self.exclusions_clear(self._saved_exclusions[0]) is True))

    async def _recover_exclusion_conflict(self, poll):
        """Reconcile only durable exclusions; never delete during recovery."""
        generation = poll.continuity
        try:
            source = poll.evidence(qualified=True, qualified_protections=RAW_PROTECTIONS)
            registry = self.read_registry()
            if not await self._observe_committed_exclusions(source, registry):
                return
            if generation != poll.continuity or not self._registry_exclusions_clear(self.read_registry()):
                return
            self._blocked = False
            self._discovery_ready = True
            self.invalidate()
        except Exception:
            self._block("observation_or_storage_error")

    def _live_ready(self, poll):
        options = self.engine.options
        qualification = self.qualification
        if self.generalized:
            authorized = ((self.automatic_enabled is True or self.manual_request_active)
                          and options.rule1 is True and options.simulation is False
                          and self.requested_simulation is False)
        else:
            authorized = ((self.automatic_enabled is True or self.manual_request_active)
                          and options.rule1 is True and options.simulation is False
                          and qualification.live is True and qualification.discovery is True
                          and qualification.status is True
                          and {"mesh", "reservations", "blocked"} <= qualification.protections)
        return (
            not self._blocked and self._discovery_ready and self._generation == poll.continuity
            and authorized
            and all(callable(callback) for callback in (
                self.refresh_evidence, self.registry_remove, self.receipt_absent,
                self.lifecycle_ok, self.after_removal, self.platform_absent,
            )) and self.lifecycle_ok() is True
        )

    def _build_evidence(self, source):
        registry = self.read_registry()
        if self.generalized:
            return rollout_evidence(source, registry, self.entry_id)
        return build_observation(source, registry, entry_id=self.entry_id)

    async def _observe_committed_exclusions(self, source, registry):
        """Release exclusions on validated positive evidence, independently of deletion."""
        evidence = rollout_evidence(source, registry, self.entry_id, positive_only=True)
        if evidence.observation.reliable is not True:
            return False
        self.engine.observe(evidence.observation, now=self.clock())
        exclusions = self._exclusions()
        if exclusions != self._saved_exclusions:
            await self.persistence.async_save(self.engine)
            self._saved_exclusions = exclusions
            self._last_save = self.clock()
        return True

    def _plan_allowed(self, plan):
        return plan is not None

    async def _remove_candidates(self, poll, source, before, result, observed_at):
        """Reuse the original age limit; serialize individual journalled transactions."""
        def can_continue():
            return (self._live_ready(poll)
                    and 0 <= self.clock() - observed_at <= self.engine.max_gap_seconds)

        async def attempt(decision):
            return await self._remove_candidate(poll, source, before, decision, observed_at)

        await run_removal_batch(result.decisions, attempt, can_continue, multiple=self.generalized)
        if (self.generalized and self.preview is not None and result.status == "ok"
                and not self.engine.options.simulation):
            self.preview["generalized_cleanup"]["candidates"] = sum(
                self.engine.is_current_live_candidate(decision) for decision in result.decisions
            )

    async def _remove_candidate(self, poll, source, before, decision, observed_at):
        if not self._live_ready(poll):
            return False
        plan = prepare_removal(decision, self.engine, before, before, entry_id=self.entry_id)
        if not self._plan_allowed(plan):
            return None

        current = source
        started = observed_at
        qualification = self.qualification
        generalized = self.generalized

        def still_valid():
            return (self._live_ready(poll) and self.qualification == qualification
                    and self.generalized == generalized
                    and 0 <= self.clock() - started <= self.engine.max_gap_seconds)

        def revalidate():
            if not still_valid():
                return None
            fresh = self._build_evidence(current)
            target = prepare_removal(decision, self.engine, before, fresh, entry_id=self.entry_id)
            return target if self._plan_allowed(target) else None

        async def refresh():
            nonlocal current
            if not still_valid():
                return False
            try:
                fresh = await self.refresh_evidence()
                current = replace(fresh, online_coverage_qualified=self.qualification.online_coverage is True)
            except Exception:
                return False
            if current.status_reliable is not True or not still_valid():
                return False
            evidence = self._build_evidence(current)
            if evidence.observation.reliable is not True:
                return False
            # A different candidate can briefly reconnect during this transaction.
            # Do not let its old decision survive until the next removal.
            self.engine.note_online(evidence.observation.online)
            return still_valid()

        mutation_started = False

        def remove(target):
            nonlocal mutation_started
            if not still_valid() or not self._plan_allowed(target):
                raise ValueError("Cleanup authorization changed before mutation")
            mutation_started = True
            self.registry_remove(target)

        self._inflight_mac = plan.mac
        try:
            outcome = await self.transaction.execute(
                plan, live_qualified=True, revalidate=revalidate, refresh=refresh,
                remove=remove, absent=self.receipt_absent,
            )
        finally:
            if not mutation_started:
                self._inflight_mac = None
        if outcome == "vetoed":
            self._inflight_mac = None
            self.invalidate()
            self.status = "removal_vetoed"
            return False
        if outcome != "removed_pending_commit":
            self._block("pending_removal_review")
            return False
        outcome = await self.transaction.async_finish(
            absent=self.receipt_absent, persist_confirmed=self._persist_receipt,
        )
        if outcome != "committed":
            self._block("pending_removal_review")
            return False
        self._removed_this_cycle += 1
        # A failed cache eviction must keep the hold; Core may still be removing entities.
        self._retiring[plan.mac] = None
        self.after_removal(plan)
        self._retiring[plan.mac] = plan
        self._inflight_mac = None
        self.evaluation = None
        self.status = "removal_committed"
        if self.generalized and self.preview is not None:
            details = self.preview["generalized_cleanup"]
            details["candidates"] = max(0, details["candidates"] - 1)
        return True

    def report(self):
        preview = self.preview or {}
        candidates = None
        if self.status == "ok" and self.evaluation is not None:
            candidates = sum(decision.candidate for decision in self.evaluation.decisions)
        return CleanupReport(
            self.engine.options.simulation, self.status, candidates,
            self._removed_this_cycle, preview.get("reported_online"),
            preview.get("reported_inactive"), preview.get("reported_local_mac_inactive"),
            (preview.get("indicative_simulation") or {}).get("candidates"),
            (preview.get("indicative_simulation") or {}).get("waiting"),
        )

    def notify_report(self, report):
        if self.notifier is not None:
            try:
                self.notifier(report)
            except Exception:
                self.logger.warning("TP-Link cleanup notification failed")

    async def async_observe(self, poll):
        """Capture the result of this poll, not a later scheduled observation."""
        self._removed_this_cycle = 0
        await self._async_observe(poll)
        if self.manual_request_active:
            self._manual_report = self.report()
        elif self.automatic_enabled and self.engine.options.rule1:
            if self._removed_this_cycle:
                self.notify_report(self.report())
                if self._blocked:
                    self._last_anomaly = self.status
            elif self._blocked and self._last_anomaly != self.status:
                self._last_anomaly = self.status
                self.notify_report(self.report())

    async def _async_observe(self, poll):
        """Called exactly once per completed poll, not by entity listeners."""
        if self._blocked:
            if (self.status == "exclusion_registry_review"
                    and (self.persisted_discovery or self.qualification.discovery)):
                await self._recover_exclusion_conflict(poll)
            return
        if self._generation != poll.continuity:
            self.invalidate()
            self._generation = poll.continuity
        options = self.engine.options
        if not (options.rule1 or options.rule2 or self._exclusions()[0]):
            self.status = "disabled"
            return
        try:
            if not self.generalized and self.field_preview and not self.qualification.status:
                self.engine.invalidate()
                self.evaluation = None
                self._online_qualified = False
                raw = poll.evidence(
                    qualified=True, qualified_protections=RAW_PROTECTIONS,
                )
                self.preview = summarize_capture(raw)
                if self.preview_registry is not None:
                    comparison = {"status": "unavailable"}
                    indicative = {"status": "unavailable"}
                    registry = None
                    if raw.status_reliable is True:
                        try:
                            registry = self.preview_registry()
                            comparison = summarize_registry_comparison(raw, registry, self.entry_id)
                            if self.field_simulation is not None:
                                indicative = self.field_simulation.observe(raw, registry, self.entry_id, self.clock())
                        except Exception:
                            self.logger.warning("TP-Link registry comparison unavailable")
                    if self.field_simulation is not None:
                        if indicative["status"] != "indicative":
                            self.field_simulation.invalidate()
                        self.preview["indicative_simulation"] = indicative
                    self.preview["registry_comparison"] = comparison
                    if self.persisted_discovery and self._saved_exclusions[0] and registry is not None:
                        await self._observe_committed_exclusions(raw, registry)
                        if self._generation != poll.continuity:
                            self.invalidate()
                            return
                self.status = "unqualified_observation"
                return
            if self.generalized:
                source = poll.evidence(
                    qualified=True, qualified_protections=RAW_PROTECTIONS,
                )
            else:
                source = poll.evidence(
                    qualified=self.qualification.status,
                    online_coverage_qualified=self.qualification.online_coverage,
                    qualified_protections=self.qualification.protections,
                )
            if source.status_reliable is not True:
                self.invalidate()
                self.status = "unqualified_observation"
                return
            evidence = self._build_evidence(source)
            now = self.clock()
            self._online_qualified = False
            result = self.engine.observe(evidence.observation, now=now)
            if self.generalized and result.status != "ok" and self._saved_exclusions[0]:
                # Incomplete protection reads must block deletions, not reliable positive rediscovery.
                await self._observe_committed_exclusions(source, self.read_registry())
            self.status = result.status
            self.evaluation = result
            if self.generalized:
                self.preview = summarize_capture(source)
                self.preview["generalized_cleanup"] = {"status": result.status, "batch": True}
                if result.status == "ok":
                    decisions = result.decisions
                    self.preview["generalized_cleanup"].update(
                        candidates=sum(d.candidate for d in decisions),
                        waiting=sum(d.reason == "threshold_not_exceeded" for d in decisions),
                        protected=sum(d.reason == "protected" for d in decisions),
                        unknown=sum(d.reason == "protection_unknown" for d in decisions),
                        longest_seconds=int(max((d.offline_seconds for d in decisions if
                                                 d.candidate or d.reason == "threshold_not_exceeded"), default=0)),
                    )
            exclusions = self._exclusions()
            if exclusions != self._saved_exclusions or now - self._last_save >= 300:
                await self.persistence.async_save(self.engine)
                self._last_save = now
                self._saved_exclusions = exclusions
            if self._generation != poll.continuity:
                self.invalidate()
            else:
                self._online_qualified = (result.status == "ok" and (
                    self.generalized or getattr(source, "online_coverage_qualified", False) is True
                ))
                await self._remove_candidates(poll, source, evidence, result, now)
        except Exception:
            self._block("observation_or_storage_error")


def cleanup_options(data):
    """R1 live execution requires separately accepted observed-absence policy."""
    return CleanupOptions(
        rule1=data.get(CONF_CLEANUP_RULE1, False),
        rule2=False,
        simulation=(data.get(CONF_CLEANUP_OBSERVED_ABSENCE) is not True
                    or data.get(CONF_CLEANUP_SIMULATION, True) is not False),
        offline_seconds=data.get(CONF_CLEANUP_OFFLINE_SECONDS, DEFAULT_CLEANUP_OFFLINE_SECONDS),
        rediscovery_allowed=data.get(CONF_CLEANUP_REDISCOVERY, True),
    )


async def create_cleanup_runtime(hass, entry, logger, *, max_gap_seconds, coordinator=None):
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.entity_platform import async_get_platforms

    from .device_tracker import _wifi_sensor_keys

    registry = create_registry_deletion(hass)
    keys = _wifi_sensor_keys()
    router_mac = setup_router_mac(coordinator, registry.devices, entry.entry_id)
    generalized = entry.data.get(CONF_CLEANUP_OBSERVED_ABSENCE) is True and router_mac is not None
    options = cleanup_options(entry.data)
    if not generalized:
        options = replace(options, simulation=True)
    persistence = create_cleanup_persistence(hass, entry.entry_id)
    engine = await persistence.async_load(options, max_gap_seconds=max_gap_seconds)
    transaction = create_removal_transaction(hass, entry.entry_id)
    references = create_reference_reader(hass, clear_static=generalized)

    def read_registry():
        return registry.read_evidence(entry.entry_id, router_mac, keys, references=references,
                                      customization_complete=generalized)

    def exclusions_clear(macs):
        entries = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        return registry_exclusions_clear(registry.devices, entries, entry.entry_id, macs)

    def receipt_absent(plan):
        return registry.absent(plan) and exclusions_clear((plan.mac,))

    def lifecycle_ok():
        # Observation and registry deletes run after the poll releases the router lock.
        return (coordinator is not None
                and not coordinator._should_stop_polling() and coordinator.scan_stopped_at is None)

    def platform_absent(plan):
        return platform_entities_absent(plan, async_get_platforms(hass, "tplink_router"), hass.states)

    runtime = CleanupRuntime(
        engine, persistence, transaction, read_registry,
        entry.entry_id, logger, exclusions_clear=exclusions_clear, receipt_absent=receipt_absent,
        refresh_evidence=coordinator._async_cleanup_refresh if coordinator is not None else None,
        registry_remove=lambda plan: registry.remove(plan, router_mac=router_mac, wifi_keys=keys),
        lifecycle_ok=lifecycle_ok,
        after_removal=(lambda plan: coordinator.cleanup_platform_caches.forget(plan.mac))
        if coordinator is not None else None, platform_absent=platform_absent, field_preview=True,
        automatic_enabled=entry.data.get(CONF_CLEANUP_AUTOMATIC, False),
        notifier=await create_cleanup_notifier(hass, entry.entry_id, logger),
        preview_registry=read_registry,
        field_simulation=FieldSimulation(engine.options, max_gap_seconds),
        generalized=generalized, persisted_discovery=True,
    )
    runtime.requested_simulation = entry.data.get(CONF_CLEANUP_SIMULATION, True)
    await runtime.async_start()
    return runtime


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


class CleanupRequestError(RuntimeError):
    """The requested cleanup cycle cannot be started."""


def cleanup_request_error(coordinator):
    runtime = getattr(coordinator, "cleanup_runtime", None)
    if runtime is None or coordinator._should_stop_polling():
        return "Cleanup runtime unavailable"
    if coordinator.scan_stopped_at is not None:
        return "Router data fetching is paused"
    if runtime.manual_cleanup_blocked:
        return "Cleanup is suspended; review diagnostics"
    options = runtime.engine.options
    if not (options.rule1 or options.rule2):
        return "Enable at least one cleanup rule in the integration options"
    return None


async def async_request_cleanup(coordinator):
    """Request a fresh regular poll; never call the removal executor directly."""
    error = cleanup_request_error(coordinator)
    if error is not None:
        raise CleanupRequestError(error)
    # Core async_refresh serializes with the scheduled/debounced refresh lock.
    # A task-scoped request cannot leak into a later automatic poll.
    report = await coordinator.cleanup_runtime.async_manual_refresh(coordinator.async_refresh)
    if coordinator.last_update_success is False:
        raise CleanupRequestError("Router refresh failed; review diagnostics")
    return report


CONF_CLEANUP_RULE1 = "cleanup_rule1"
CONF_CLEANUP_RULE2 = "cleanup_rule2"
CONF_CLEANUP_SIMULATION = "cleanup_simulation"
CONF_CLEANUP_OFFLINE_SECONDS = "cleanup_offline_seconds"
CONF_CLEANUP_REDISCOVERY = "cleanup_rediscovery_allowed"
CONF_CLEANUP_AUTOMATIC = "cleanup_automatic_enabled"
CONF_CLEANUP_OBSERVED_ABSENCE = "cleanup_observed_absence"
DEFAULT_CLEANUP_OFFLINE_SECONDS = 86400


def prepare_rollout_preferences(data, current):
    """Changing the policy never arms live or automatic execution implicitly."""
    if (data.get(CONF_CLEANUP_OBSERVED_ABSENCE) is True) != (current.get(CONF_CLEANUP_OBSERVED_ABSENCE) is True):
        return {**data, CONF_CLEANUP_SIMULATION: True, CONF_CLEANUP_AUTOMATIC: False}
    return data


def preserve_rediscovery(data, current):
    """The options form does not own the diagnostic switch's setting."""
    return {**data, CONF_CLEANUP_REDISCOVERY: current.get(CONF_CLEANUP_REDISCOVERY, True)}


def rediscovery_only_change(before, after):
    """Skip a reload only for an isolated change of the rediscovery preference."""
    return (before != after and
            {k: v for k, v in before.items() if k != CONF_CLEANUP_REDISCOVERY} ==
            {k: v for k, v in after.items() if k != CONF_CLEANUP_REDISCOVERY})


async def async_set_rediscovery(hass, coordinator, entry, allowed):
    """Serialize setting changes with cleanup; never request router writes or release a MAC here."""
    if type(allowed) is not bool:
        raise ValueError("Invalid rediscovery preference")
    async with coordinator._lock:
        runtime = coordinator.cleanup_runtime
        if runtime is None or coordinator._should_stop_polling():
            raise RuntimeError("Cleanup runtime unavailable")
        if entry.data.get(CONF_CLEANUP_REDISCOVERY, True) != allowed:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_CLEANUP_REDISCOVERY: allowed})
        runtime.engine.set_rediscovery_allowed(allowed)


def preserve_cleanup_switches(data, current):
    return {**preserve_rediscovery(data, current), CONF_CLEANUP_AUTOMATIC: current.get(CONF_CLEANUP_AUTOMATIC, False)}


def cleanup_switches_only_change(before, after):
    keys = {CONF_CLEANUP_REDISCOVERY, CONF_CLEANUP_AUTOMATIC}
    return (before != after and {k: v for k, v in before.items() if k not in keys} ==
            {k: v for k, v in after.items() if k not in keys})


async def async_set_automatic_cleanup(hass, coordinator, entry, enabled):
    """Change only automatic execution; keep observations, history and manual requests."""
    if type(enabled) is not bool:
        raise ValueError("Invalid automatic cleanup preference")
    async with coordinator._lock:
        runtime = coordinator.cleanup_runtime
        if runtime is None or coordinator._should_stop_polling():
            raise RuntimeError("Cleanup runtime unavailable")
        if entry.data.get(CONF_CLEANUP_AUTOMATIC, False) != enabled:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_CLEANUP_AUTOMATIC: enabled})
        runtime.automatic_enabled = enabled
        runtime.notify_diagnostics()


def cleanup_entry_metadata(entry):
    """Snapshot reload-relevant entry fields; never log their contents."""
    return (
        dict(entry.options), entry.pref_disable_polling, entry.pref_disable_new_entities,
        entry.title, entry.unique_id, entry.version, entry.minor_version,
    )


async def async_cleanup_update_only(coordinator, entry):
    """Wait for the local setter before interpreting a possibly eager Core listener."""
    async with coordinator._lock:
        runtime = coordinator.cleanup_runtime
        previous = getattr(coordinator, "cleanup_entry_data", None)
        if (runtime is None or previous is None or coordinator._should_stop_polling()
                or getattr(coordinator, "cleanup_entry_metadata", None) != cleanup_entry_metadata(entry)):
            return False
        current = dict(entry.data)
        if not (previous == current or cleanup_switches_only_change(previous, current)):
            return False
        if (runtime.engine.options.rediscovery_allowed is not current.get(CONF_CLEANUP_REDISCOVERY, True)
                or runtime.automatic_enabled is not current.get(CONF_CLEANUP_AUTOMATIC, False)):
            return False
        coordinator.cleanup_entry_data = current
        return True


@dataclass(frozen=True)
class CleanupReport:
    simulation: bool
    status: str
    candidates: int | None = None
    removed: int = 0
    online: int | None = None
    inactive: int | None = None
    local_inactive: int | None = None
    indicative_candidates: int | None = None
    indicative_waiting: int | None = None


DEFAULT_MESSAGES = {
    "title": "TP-Link Router — Client cleanup",
    "simulation": "Simulation of removal of {count} devices. No actual deletion.",
    "simulation_unknown": ("Cleanup simulation: the number of eligible devices could not be determined. "
                           "No actual deletion."),
    "indicative": ("Indicative simulation of removal of {count} device(s). "
                   "{waiting} additional device(s) below the configured delay. "
                   "Assuming complete online coverage and no undetected protections. No actual deletion."),
    "removed": "{count} device(s) removed from Home Assistant.",
    "no_removal": "No device removed from Home Assistant.",
    "incomplete": "Cleanup could not be completed. Review the diagnostics. Status: {status}.",
    "observations": "Reported online: {online}; reported inactive: {inactive}; inactive local MACs: {local_inactive}.",
}


def format_report(report, messages=None):
    messages = messages or {}

    def render(key, **kwargs):
        template = messages.get(key, DEFAULT_MESSAGES[key])
        try:
            return template.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return DEFAULT_MESSAGES[key].format(**kwargs)

    if report.simulation and report.candidates is None and report.indicative_candidates is not None:
        body = render("indicative", count=report.indicative_candidates, waiting=report.indicative_waiting)
    elif report.simulation:
        body = (render("simulation", count=report.candidates) if report.candidates is not None
                else render("simulation_unknown"))
    elif report.removed > 0 or report.status == "removal_committed":
        body = render("removed", count=report.removed)
        if report.status != "removal_committed":
            body += "\n\n" + render("incomplete", status=report.status)
    elif report.status in {"ok", "removal_vetoed"}:
        body = render("no_removal")
    else:
        body = render("incomplete", status=report.status)
    if (report.simulation
            and report.status not in {"ok", "removal_committed", "removal_vetoed", "unqualified_observation"}):
        body += "\n\n" + render("incomplete", status=report.status)
    if all(value is not None for value in (report.online, report.inactive, report.local_inactive)):
        body += "\n\n" + render(
            "observations", online=report.online, inactive=report.inactive,
            local_inactive=report.local_inactive,
        )
    return render("title"), body


async def create_cleanup_notifier(hass, entry_id, logger):
    from homeassistant.components import persistent_notification
    from homeassistant.helpers.translation import async_get_translations

    try:
        translations = await async_get_translations(hass, hass.config.language, "common", {"tplink_router"})
    except Exception:
        logger.warning("TP-Link cleanup notification translations unavailable")
        translations = {}
    # hassfest allows only string values under translations "common".
    prefix = "component.tplink_router.common.cleanup_feedback_"
    messages = {key: translations[prefix + key] for key in DEFAULT_MESSAGES if prefix + key in translations}

    def notify(report):
        title, message = format_report(report, messages)
        persistent_notification.async_create(hass, message, title=title,
                                             notification_id=f"tplink_router_cleanup_{entry_id}")

    return notify
