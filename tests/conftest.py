"""Shared fixtures and HA-stub setup for ComfoSpot tests.

All HA modules are stubbed here so that custom_components.comfospot.* can be
imported without a real Home Assistant installation.
"""
import sys
import types
from datetime import datetime
from enum import IntFlag


def _make_stub(*attrs, **kw_attrs):
    """Create a minimal stub module with the given attributes."""
    m = types.ModuleType("stub")
    for attr in attrs:
        setattr(m, attr, attr)  # e.g. PERCENTAGE = "PERCENTAGE"
    for k, v in kw_attrs.items():
        setattr(m, k, v)
    return m


# -- homeassistant stubs -------------------------------------------------
ha = types.ModuleType("homeassistant")
ha.core = _make_stub("HomeAssistant")
ha.config_entries = _make_stub("ConfigEntry")
ha.exceptions = _make_stub(
    ConfigEntryNotReady=type("ConfigEntryNotReady", (Exception,), {}),
    HomeAssistantError=type("HomeAssistantError", (Exception,), {}),
)
ha.const = _make_stub(
    "CONF_HOST", "CONF_PORT",
    PERCENTAGE="%",
    EntityCategory=type("EntityCategory", (), {"DIAGNOSTIC": "diagnostic"})(),
    UnitOfTemperature=type("UnitOfTemperature", (), {"CELSIUS": "°C"})(),
    UnitOfTime=type("UnitOfTime", (), {"HOURS": "h"})(),
    UnitOfPressure=type("UnitOfPressure", (), {"HPA": "hPa"})(),
    Platform=type("Platform", (), {
        "FAN": "fan", "NUMBER": "number", "SELECT": "select", "SENSOR": "sensor",
    })(),
)
ha.helpers = types.ModuleType("homeassistant.helpers")
ha.helpers.entity = _make_stub("Entity", DeviceInfo=dict)


class _DataUpdateCoordinator:
    def __init__(self, hass, _logger, **_kwargs):
        self.hass = hass
        self.data = {}
        self.refresh_count = 0

    def __class_getitem__(cls, item):
        return cls

    async def async_request_refresh(self):
        self.refresh_count += 1


class _CoordinatorEntity:
    def __init__(self, coordinator):
        self.coordinator = coordinator

    def __class_getitem__(cls, item):
        return cls

    @property
    def available(self):
        return True


class _Store:
    def __init__(self, _hass, _version, _key):
        self.data = None

    def __class_getitem__(cls, item):
        return cls

    async def async_load(self):
        return self.data

    async def async_save(self, data):
        self.data = data


ha.helpers.update_coordinator = _make_stub(
    UpdateFailed=type("UpdateFailed", (Exception,), {}),
    DataUpdateCoordinator=_DataUpdateCoordinator,
    CoordinatorEntity=_CoordinatorEntity,
)
ha.helpers.entity_platform = _make_stub("AddEntitiesCallback")
ha.helpers.entity_registry = types.ModuleType("homeassistant.helpers.entity_registry")
ha.helpers.event = _make_stub(
    async_track_time_change=lambda *_args, **_kwargs: lambda: None
)
ha.helpers.storage = _make_stub(Store=_Store)

ha.util = types.ModuleType("homeassistant.util")
ha.util.dt = _make_stub(now=datetime.now)

sensor_mod = types.ModuleType("homeassistant.components.sensor")
sensor_mod.SensorDeviceClass = type("SensorDeviceClass", (), {
    "AQI": "aqi",
    "ATMOSPHERIC_PRESSURE": "atmospheric_pressure",
    "HUMIDITY": "humidity",
    "TEMPERATURE": "temperature",
    "DURATION": "duration",
    "ENUM": "enum",
})()
sensor_mod.SensorEntity = object
sensor_mod.SensorEntityDescription = object
sensor_mod.SensorStateClass = type("SensorStateClass", (), {
    "MEASUREMENT": "measurement",
    "TOTAL_INCREASING": "total_increasing",
})()

class _FanEntityFeature(IntFlag):
    SET_SPEED = 1
    PRESET_MODE = 2
    TURN_ON = 4
    TURN_OFF = 8


fan_mod = _make_stub(
    "FanEntityDescription",
    FanEntity=type("FanEntity", (), {}),
    FanEntityFeature=_FanEntityFeature,
)
number_mod = _make_stub(
    "NumberEntity", "NumberEntityDescription",
    NumberMode=type("NumberMode", (), {"BOX": "box"})(),
    NumberDeviceClass=type("NumberDeviceClass", (), {"TEMPERATURE": "temperature"})(),
)
select_mod = _make_stub("SelectEntity", "SelectEntityDescription")

sys.modules.update({
    "homeassistant": ha,
    "homeassistant.core": ha.core,
    "homeassistant.config_entries": ha.config_entries,
    "homeassistant.exceptions": ha.exceptions,
    "homeassistant.const": ha.const,
    "homeassistant.helpers": ha.helpers,
    "homeassistant.helpers.entity": ha.helpers.entity,
    "homeassistant.helpers.update_coordinator": ha.helpers.update_coordinator,
    "homeassistant.helpers.entity_platform": ha.helpers.entity_platform,
    "homeassistant.helpers.entity_registry": ha.helpers.entity_registry,
    "homeassistant.helpers.event": ha.helpers.event,
    "homeassistant.helpers.storage": ha.helpers.storage,
    "homeassistant.util": ha.util,
    "homeassistant.util.dt": ha.util.dt,
    "homeassistant.components": types.ModuleType("homeassistant.components"),
    "homeassistant.components.sensor": sensor_mod,
    "homeassistant.components.fan": fan_mod,
    "homeassistant.components.number": number_mod,
    "homeassistant.components.select": select_mod,
})
