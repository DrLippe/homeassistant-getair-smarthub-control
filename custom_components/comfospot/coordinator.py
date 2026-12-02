"""DataUpdateCoordinator for ComfoSpot."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .client import ComfoSpot, ComfoSpotError
from .const import (
    CONF_BOOST_DURATION,
    CONF_NIGHT_DURATION,
    DEFAULT_BOOST_DURATION,
    DEFAULT_NIGHT_DURATION,
    DOMAIN,
    FAN_MODE_ALTERNATING,
    FAN_MODE_EXHAUST,
    FAN_MODE_PARTY,
    FAN_MODE_SUMMER,
    FAN_MODE_TRAVEL,
    FAN_OPERATING_MODES,
    MANAGED_FAN_MODES,
    MAX_STAGE,
    MIN_STAGE,
    MODES,
    MODES_INV,
    MODE_DIRECTION_MASK,
    MODE_STORAGE_VERSION,
    PRESET_BOOST,
    PRESET_NIGHT,
    SUMMER_DAY_START_HOUR,
    SUMMER_NIGHT_START_HOUR,
)

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=15)


class ComfoSpotCoordinator(DataUpdateCoordinator[dict]):
    """Polls the ComfoSpot and keeps the Flake connection alive."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: ComfoSpot) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.entry = entry
        self.api = api
        self._operating_modes: dict[str, str] = {}
        self._mode_store: Store[dict] = Store(
            hass,
            MODE_STORAGE_VERSION,
            f"{DOMAIN}.{entry.entry_id}.operating_modes",
        )

    async def async_initialize_operating_modes(self) -> None:
        """Restore managed profiles and schedule local-time summer changes."""
        stored = await self._mode_store.async_load()
        if isinstance(stored, dict):
            zones = stored.get("zones", {})
            if isinstance(zones, dict):
                for address, mode in zones.items():
                    if mode not in MANAGED_FAN_MODES:
                        continue
                    try:
                        if isinstance(address, str) and address in self.data.get("zones", {}):
                            self._operating_modes[address] = mode
                    except (TypeError, ValueError):
                        _LOGGER.warning(
                            "Ignoring invalid stored zone address %r", address
                        )

        await self._async_apply_summer_modes(dt_util.now())

        unsubscribe = async_track_time_change(
            self.hass,
            self._async_apply_summer_modes,
            hour=(SUMMER_DAY_START_HOUR, SUMMER_NIGHT_START_HOUR),
            minute=0,
            second=0,
        )
        self.entry.async_on_unload(unsubscribe)

    def operating_mode(self, addr: str) -> str | None:
        """Return the managed profile or the hardware's current airflow mode."""
        zone = self.data.get("zones", {}).get(addr, {})
        raw_mode = zone.get("mode")
        if raw_mode is None or zone.get("speed") == 0:
            return None

        managed_mode = self._operating_modes.get(addr)
        if managed_mode is not None:
            return managed_mode

        return MODES_INV.get(raw_mode & MODE_DIRECTION_MASK)

    @staticmethod
    def summer_direction(now: datetime) -> int:
        """Return alternating by day and exhaust during the overnight period."""
        if SUMMER_DAY_START_HOUR <= now.hour < SUMMER_NIGHT_START_HOUR:
            return MODES[FAN_MODE_ALTERNATING]
        return MODES[FAN_MODE_EXHAUST]

    async def async_set_operating_mode(self, addr: str, mode: str) -> None:
        """Apply native airflow modes or integration-managed fan profiles."""
        if mode not in FAN_OPERATING_MODES:
            raise HomeAssistantError(
                f"Unsupported ventilation operating mode: {mode}"
            )

        stage: float | None = None
        if mode == FAN_MODE_PARTY:
            direction = MODES[FAN_MODE_ALTERNATING]
            stage = MAX_STAGE
        elif mode == FAN_MODE_TRAVEL:
            direction = MODES[FAN_MODE_ALTERNATING]
            stage = MIN_STAGE
        elif mode == FAN_MODE_SUMMER:
            direction = self.summer_direction(dt_util.now())
        else:
            direction = MODES[mode]

        await self.hass.async_add_executor_job(
            self.api.set_operating_state, addr, direction, stage
        )

        if mode in MANAGED_FAN_MODES:
            self._operating_modes[addr] = mode
        else:
            self._operating_modes.pop(addr, None)
        await self._async_save_operating_modes()

    async def _async_save_operating_modes(self) -> None:
        """Persist integration-managed modes across Home Assistant restarts."""
        await self._mode_store.async_save(
            {"zones": {str(addr): mode for addr, mode in self._operating_modes.items()}}
        )

    async def _async_clear_operating_mode(self, addr: str) -> None:
        """Stop a managed profile after a manual speed or direction change."""
        if self._operating_modes.pop(addr, None) is not None:
            await self._async_save_operating_modes()

    async def _async_apply_summer_modes(self, now: datetime) -> None:
        """Update every zone currently controlled by the summer schedule."""
        summer_zones = [
            addr
            for addr, mode in self._operating_modes.items()
            if mode == FAN_MODE_SUMMER
            and self.data.get("zones", {}).get(addr, {}).get("speed", 0) > 0
        ]
        if not summer_zones:
            return

        direction = self.summer_direction(now)
        updated = False
        for addr in summer_zones:
            raw_mode = self.data["zones"][addr].get("mode")
            if (
                raw_mode is not None
                and (raw_mode & MODE_DIRECTION_MASK) == direction
            ):
                continue
            try:
                await self.hass.async_add_executor_job(
                    self.api.set_operating_state, addr, direction, None
                )
            except (ComfoSpotError, OSError) as err:
                _LOGGER.error(
                    "Unable to update summer ventilation mode for zone %s: %s",
                    addr,
                    err,
                )
                continue
            updated = True

        if updated:
            await self.async_request_refresh()

    async def _async_update_data(self) -> dict:
        try:
            return await self.hass.async_add_executor_job(self.api.update)
        except ComfoSpotError as err:
            raise UpdateFailed(str(err)) from err
        except OSError as err:
            raise UpdateFailed(f"Connection error: {err}") from err

    async def async_set_stage(self, addr: str, stage: float) -> None:
        """Set the fan stage for a zone (executor)."""
        await self.hass.async_add_executor_job(self.api.set_stage, addr, stage)
        await self._async_clear_operating_mode(addr)

    async def async_set_preset(self, addr: str, preset: str) -> None:
        """Set a vendor preset, using the configured duration when required."""
        duration: int | None = None
        if preset == PRESET_NIGHT:
            duration = self.entry.options.get(
                CONF_NIGHT_DURATION, DEFAULT_NIGHT_DURATION
            )
        elif preset == PRESET_BOOST:
            duration = self.entry.options.get(
                CONF_BOOST_DURATION, DEFAULT_BOOST_DURATION
            )
        await self.hass.async_add_executor_job(
            self.api.set_preset, addr, preset, duration
        )
        await self._async_clear_operating_mode(addr)

    async def async_set_mode(self, addr: str, mode: int) -> None:
        """Set the ventilation mode for a zone (executor)."""
        await self.hass.async_add_executor_job(self.api.set_mode, addr, mode)
        await self._async_clear_operating_mode(addr)

    async def async_set_target_temp(self, addr: str, temp: float) -> None:
        """Set the target temperature for a zone (executor)."""
        await self.hass.async_add_executor_job(self.api.set_target_temp, addr, temp)
