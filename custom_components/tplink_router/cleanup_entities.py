"""Router-scoped local controls and diagnostics; no router configuration writes."""
from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .cleanup_runtime import (
    CONF_CLEANUP_RULE1, CleanupReport, CleanupRequestError, async_request_cleanup,
    async_set_automatic_cleanup, async_set_rediscovery,
)
from .const import DOMAIN
from .entity_ids import TPLinkStableObjectIdMixin


def cleanup_controls_enabled(coordinator, entry) -> bool:
    """Show cleanup controls only after the user enables the cleanup rule."""
    return (
        getattr(coordinator, "cleanup_runtime", None) is not None
        and entry.data.get(CONF_CLEANUP_RULE1, False) is True
    )


CLEANUP_SENSOR_DESCRIPTIONS = (
    SensorEntityDescription(key="cleanup_cleaned_clients", translation_key="cleanup_cleaned_clients",
                            entity_category=EntityCategory.DIAGNOSTIC, icon="mdi:delete-outline"),
    SensorEntityDescription(key="cleanup_excluded_clients", translation_key="cleanup_excluded_clients",
                            entity_category=EntityCategory.DIAGNOSTIC, icon="mdi:cancel"),
    SensorEntityDescription(key="cleanup_excluded_online_clients", translation_key="cleanup_excluded_online_clients",
                            entity_category=EntityCategory.DIAGNOSTIC, icon="mdi:wifi"),
)
REDISCOVERY_DESCRIPTION = SwitchEntityDescription(
    key="cleanup_rediscovery_allowed", translation_key="cleanup_rediscovery_allowed",
    entity_category=EntityCategory.DIAGNOSTIC, icon="mdi:refresh",
)


class CleanupDiagnosticSensor(TPLinkStableObjectIdMixin, CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, description):
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_{description.key}"

    @property
    def native_value(self):
        runtime = self.coordinator.cleanup_runtime
        if runtime is None:
            return None
        return getattr(runtime.diagnostics, self.entity_description.key.removeprefix("cleanup_"))

    @property
    def available(self):
        return self.native_value is not None

    @property
    def extra_state_attributes(self):
        runtime = self.coordinator.cleanup_runtime
        if runtime is None or self.entity_description.key != "cleanup_cleaned_clients":
            return None
        return {
            "cleanup_status": runtime.status,
            "rule1_requested": runtime.engine.options.rule1,
            "simulation_requested": runtime.requested_simulation,
            "simulation_effective": runtime.engine.options.simulation,
            "live_qualified": runtime.qualification.live,
            "observed_absence_policy": getattr(runtime, "generalized", False),
            "automatic_enabled": runtime.automatic_enabled,
            "field_preview": getattr(runtime, "preview", None),
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        runtime = self.coordinator.cleanup_runtime
        if runtime is not None:
            self.async_on_remove(runtime.add_diagnostic_listener(self.async_write_ha_state))


class CleanupRediscoverySwitch(TPLinkStableObjectIdMixin, CoordinatorEntity, SwitchEntity):
    _attr_has_entity_name = True
    entity_description = REDISCOVERY_DESCRIPTION

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self.entry = entry
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_{self.entity_description.key}"

    @property
    def is_on(self):
        runtime = self.coordinator.cleanup_runtime
        return runtime.engine.options.rediscovery_allowed if runtime is not None else None

    @property
    def available(self):
        return self.coordinator.cleanup_runtime is not None

    async def _set(self, allowed):
        try:
            await async_set_rediscovery(self.hass, self.coordinator, self.entry, allowed)
        except RuntimeError as err:
            raise HomeAssistantError(str(err)) from err
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        await self._set(True)

    async def async_turn_off(self, **kwargs):
        await self._set(False)


CLEANUP_BUTTON_DESCRIPTION = ButtonEntityDescription(
    key="cleanup_run", translation_key="cleanup_run",
    entity_category=EntityCategory.DIAGNOSTIC, icon="mdi:delete-sweep-outline",
)


class CleanupRunButton(TPLinkStableObjectIdMixin, CoordinatorEntity, ButtonEntity):
    _attr_has_entity_name = True
    entity_description = CLEANUP_BUTTON_DESCRIPTION

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.unique_id}_{DOMAIN}_{self.entity_description.key}"

    @property
    def available(self):
        return self.coordinator.cleanup_runtime is not None

    async def async_press(self):
        try:
            report = await async_request_cleanup(self.coordinator)
        except CleanupRequestError as err:
            runtime = self.coordinator.cleanup_runtime
            if runtime is not None:
                runtime.notify_report(CleanupReport(runtime.engine.options.simulation, "request_refused"))
            raise HomeAssistantError(str(err)) from err
        self.coordinator.cleanup_runtime.notify_report(report)


AUTOMATIC_CLEANUP_DESCRIPTION = SwitchEntityDescription(
    key="cleanup_automatic_enabled", translation_key="cleanup_automatic_enabled",
    entity_category=EntityCategory.DIAGNOSTIC, icon="mdi:delete-clock-outline",
)


class CleanupAutomaticSwitch(CleanupRediscoverySwitch):
    entity_description = AUTOMATIC_CLEANUP_DESCRIPTION

    @property
    def is_on(self):
        runtime = self.coordinator.cleanup_runtime
        return runtime.automatic_enabled if runtime is not None else None

    async def _set(self, enabled):
        try:
            await async_set_automatic_cleanup(self.hass, self.coordinator, self.entry, enabled)
        except RuntimeError as err:
            raise HomeAssistantError(str(err)) from err
        self.async_write_ha_state()
