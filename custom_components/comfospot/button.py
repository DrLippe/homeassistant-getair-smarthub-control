"""System-wide filter replacement confirmation."""

from homeassistant.components.button import ButtonEntity
from homeassistant.exceptions import HomeAssistantError

from .client import ComfoSpotError
from .const import DOMAIN
from .entity import ComfoSpotEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([ComfoSpotFilterReset(coordinator)])


class ComfoSpotFilterReset(ComfoSpotEntity, ButtonEntity):
    """Reset all zone filter counters through the local hub."""

    _attr_name = "Filter wechseln"
    _attr_icon = "mdi:air-filter"

    def __init__(self, coordinator):
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_system_filter_reset"

    @property
    def available(self):
        zones = self.coordinator.data["zones"]
        return super().available and bool(zones) and all(
            zone.get("run_hours") is not None
            and zone.get("filter_change_hours") is not None
            for zone in zones.values()
        )

    async def async_press(self):
        try:
            await self.hass.async_add_executor_job(self.coordinator.api.reset_filters)
        except (OSError, ComfoSpotError) as err:
            raise HomeAssistantError(f"Filterwechsel konnte nicht vollständig bestätigt werden: {err}") from err
        finally:
            await self.coordinator.async_request_refresh()
