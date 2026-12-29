"""Per-cycle feedback: unknown eligibility must never be displayed as zero."""
from dataclasses import dataclass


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
        body += "\n\n" + render("observations", online=report.online, inactive=report.inactive,
                                 local_inactive=report.local_inactive)
    return render("title"), body


async def create_cleanup_notifier(hass, entry_id, logger):
    from homeassistant.components import persistent_notification
    from homeassistant.helpers.translation import async_get_translations

    try:
        translations = await async_get_translations(hass, hass.config.language, "common", {"tplink_router"})
    except Exception:
        logger.warning("TP-Link cleanup notification translations unavailable")
        translations = {}
    prefix = "component.tplink_router.common.cleanup_feedback."
    messages = {key: translations[prefix + key] for key in DEFAULT_MESSAGES if prefix + key in translations}

    def notify(report):
        title, message = format_report(report, messages)
        persistent_notification.async_create(hass, message, title=title,
                                             notification_id=f"tplink_router_cleanup_{entry_id}")

    return notify
