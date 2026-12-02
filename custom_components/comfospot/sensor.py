"""Sensor platform for ComfoSpot."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, IAQ_ACCURACY_STATES, FILTER_INTERVAL_HOURS
from .coordinator import ComfoSpotCoordinator
from .entity import ComfoSpotEntity, ComfoSpotZoneEntity


@dataclass(frozen=True, kw_only=True)
class ComfoSpotZoneSensorDescription(SensorEntityDescription):
    """Describes a per-zone sensor."""

    value_fn: Callable[[dict], float | None]


ZONE_SENSORS: tuple[ComfoSpotZoneSensorDescription, ...] = (
    ComfoSpotZoneSensorDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda z: z.get("temperature"),
    ),
    ComfoSpotZoneSensorDescription(
        key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda z: z.get("humidity"),
    ),
    ComfoSpotZoneSensorDescription(
        key="air_quality",
        name="Luftqualität",
        device_class=SensorDeviceClass.AQI,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("air_quality"),
    ),
    ComfoSpotZoneSensorDescription(
        key="run_hours",
        name="Betriebsstunden",
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("run_hours"),
    ),
    ComfoSpotZoneSensorDescription(
        key="filter_change_hours",
        name="Betriebsstunden beim letzten Filterwechsel",
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("filter_change_hours"),
    ),
    ComfoSpotZoneSensorDescription(
        key="target_humidity",
        name="Soll-Luftfeuchtigkeit",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("target_humidity"),
    ),
    ComfoSpotZoneSensorDescription(
        key="zone_number",
        name="Zonennummer",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("zone_number"),
    ),
    ComfoSpotZoneSensorDescription(
        key="time_profile",
        name="Zeitprofil",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("time_profile"),
    ),
    ComfoSpotZoneSensorDescription(
        key="use_voc",
        name="VOC-Automatik",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("use_voc"),
    ),
    ComfoSpotZoneSensorDescription(
        key="silent_automatic",
        name="Leise Automatik",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("silent_automatic"),
    ),
    ComfoSpotZoneSensorDescription(
        key="iaq_accuracy",
        name="Luftqualität Genauigkeit",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("iaq_accuracy"),
    ),
)


@dataclass(frozen=True, kw_only=True)
class ComfoSpotSystemSensorDescription(SensorEntityDescription):
    """Describes a system-wide sensor."""

    value_fn: Callable[[dict], float | int | str | None]


SYSTEM_SENSORS: tuple[ComfoSpotSystemSensorDescription, ...] = (
    ComfoSpotSystemSensorDescription(
        key="air_quality",
        translation_key="air_quality",
        device_class=SensorDeviceClass.AQI,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda s: s.get("air_quality"),
    ),
    ComfoSpotSystemSensorDescription(
        key="pressure",
        translation_key="pressure",
        device_class=SensorDeviceClass.ATMOSPHERIC_PRESSURE,
        native_unit_of_measurement=UnitOfPressure.HPA,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda s: s.get("pressure"),
    ),
    ComfoSpotSystemSensorDescription(
        key="run_hours",
        translation_key="run_hours",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: s.get("run_hours"),
    ),
    ComfoSpotSystemSensorDescription(
        key="iaq_accuracy",
        translation_key="iaq_accuracy",
        device_class=SensorDeviceClass.ENUM,
        options=list(IAQ_ACCURACY_STATES.values()),
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: IAQ_ACCURACY_STATES.get(s.get("iaq_accuracy")),
    ),
    ComfoSpotSystemSensorDescription(
        key="zone_count",
        name="Zonenanzahl",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("zone_count"),
    ),
    ComfoSpotSystemSensorDescription(
        key="mode_lock",
        name="Modussperre",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("mode_lock"),
    ),
    ComfoSpotSystemSensorDescription(
        key="notification",
        name="Systemmeldung",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda state: state.get("notification"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ComfoSpot sensors."""
    coordinator: ComfoSpotCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = []
    for addr in coordinator.data["zones"]:
        for desc in ZONE_SENSORS:
            entities.append(ComfoSpotZoneSensor(coordinator, addr, desc))
    for desc in SYSTEM_SENSORS:
        entities.append(ComfoSpotSystemSensor(coordinator, desc))
    entities.append(ComfoSpotFilterPerformance(coordinator))
    async_add_entities(entities)


class ComfoSpotZoneSensor(ComfoSpotZoneEntity, SensorEntity):
    """A per-zone sensor."""

    entity_description: ComfoSpotZoneSensorDescription

    def __init__(
        self,
        coordinator: ComfoSpotCoordinator,
        addr: str,
        description: ComfoSpotZoneSensorDescription,
    ) -> None:
        super().__init__(coordinator, addr)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.entry.entry_id}_zone_name_{addr}_{description.key}"

    @property
    def native_value(self) -> float | None:
        return self.entity_description.value_fn(self._zone)


class ComfoSpotSystemSensor(ComfoSpotEntity, SensorEntity):
    """A system-wide sensor."""

    entity_description: ComfoSpotSystemSensorDescription

    def __init__(
        self,
        coordinator: ComfoSpotCoordinator,
        description: ComfoSpotSystemSensorDescription,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.entry.entry_id}_system_{description.key}"

    @property
    def native_value(self) -> float | int | str | None:
        return self.entity_description.value_fn(self.coordinator.data["system"])


class ComfoSpotFilterPerformance(ComfoSpotEntity, SensorEntity):
    """System-wide remaining filter life, based on the most-used zone."""

    _attr_name = "Filterleistung"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_icon = "mdi:air-filter"
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator: ComfoSpotCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_system_filter_performance"

    @property
    def native_value(self) -> float | None:
        ages = []
        for zone in self.coordinator.data["zones"].values():
            hours = zone.get("run_hours")
            last = zone.get("filter_change_hours")
            if hours is None or last is None:
                return None
            ages.append(max(0, hours - last))
        if not ages:
            return None
        return max(0.0, 100.0 - max(ages) * 100.0 / FILTER_INTERVAL_HOURS)
