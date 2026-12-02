"""Fan platform for ComfoSpot."""
from __future__ import annotations

from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .client import percentage_to_stage, stage_to_percentage
from .const import DOMAIN, FAN_OPERATING_MODES, PRESET_NIGHT
from .coordinator import ComfoSpotCoordinator
from .entity import ComfoSpotZoneEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ComfoSpot fans."""
    coordinator: ComfoSpotCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        ComfoSpotFan(coordinator, addr) for addr in coordinator.data["zones"]
    )


class ComfoSpotFan(ComfoSpotZoneEntity, FanEntity):
    """A ComfoSpot ventilation zone as a fan."""

    _attr_name = None  # use the device/zone name
    _attr_translation_key = "ventilation"
    _attr_supported_features = (
        FanEntityFeature.SET_SPEED
        | FanEntityFeature.PRESET_MODE
        | FanEntityFeature.TURN_ON
        | FanEntityFeature.TURN_OFF
    )
    _attr_speed_count = 100
    _attr_preset_modes = list(FAN_OPERATING_MODES)

    def __init__(self, coordinator: ComfoSpotCoordinator, addr: str) -> None:
        super().__init__(coordinator, addr)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_zone_name_{addr}_fan"

    @property
    def _stage(self) -> float:
        speed = self._zone.get("speed")
        return float(speed) if speed is not None else 0.0

    @property
    def is_on(self) -> bool | None:
        speed = self._zone.get("speed")
        if speed is None:
            return None
        return speed > 0

    @property
    def percentage(self) -> int | None:
        speed = self._zone.get("speed")
        if speed is None:
            return None
        return stage_to_percentage(float(speed))

    @property
    def preset_mode(self) -> str | None:
        """Expose airflow direction and integration-managed operating modes."""
        return self.coordinator.operating_mode(self._addr)

    @property
    def extra_state_attributes(self) -> dict[str, float] | None:
        """Expose the exact native stage without percentage rounding."""
        speed = self._zone.get("speed")
        return None if speed is None else {"fan_stage": round(float(speed), 3)}

    async def async_set_percentage(self, percentage: int) -> None:
        if percentage <= 0:
            await self.coordinator.async_set_preset(self._addr, PRESET_NIGHT)
        else:
            speed = percentage_to_stage(percentage)
            await self.coordinator.async_set_stage(self._addr, speed)
        await self.coordinator.async_request_refresh()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Apply native ventilation or a party, travel, or summer profile."""
        await self.coordinator.async_set_operating_mode(self._addr, preset_mode)
        await self.coordinator.async_request_refresh()

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        if preset_mode is not None:
            await self.async_set_preset_mode(preset_mode)
            return
        if percentage is not None:
            speed = percentage_to_stage(percentage)
        else:
            speed = self._stage or self.coordinator.api.last_active_stage(self._addr)
        await self.coordinator.async_set_stage(self._addr, speed)
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_preset(self._addr, PRESET_NIGHT)
        await self.coordinator.async_request_refresh()
