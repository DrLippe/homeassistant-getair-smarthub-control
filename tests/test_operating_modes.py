"""Regression tests for native and integration-managed ventilation modes."""

from __future__ import annotations

import struct
import sys
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

import conftest  # noqa: F401 - install the Home Assistant test stubs

sys.path.insert(0, "custom_components")

from homeassistant.exceptions import HomeAssistantError

from comfospot.client import ComfoSpot, ComfoSpotError
from comfospot.const import (
    FAN_MODE_ALTERNATING,
    FAN_MODE_EXHAUST,
    FAN_MODE_PARTY,
    FAN_MODE_SUMMER,
    FAN_MODE_SUPPLY,
    FAN_MODE_TRAVEL,
    FAN_OPERATING_MODES,
    MAX_STAGE,
    MIN_STAGE,
    MODES,
    PID_MODE,
    PID_MODE_UNTIL,
    PID_SPEED,
    PRESET_NIGHT,
)
from comfospot.coordinator import ComfoSpotCoordinator
from comfospot.fan import ComfoSpotFan


class OperatingStateClientTests(unittest.TestCase):
    """Verify atomic direction/speed commands sent to the physical hub."""

    def setUp(self) -> None:
        self.api = ComfoSpot("192.168.178.57")
        self.connection = Mock()
        self.connection.is_alive.return_value = True
        self.connection.set_properties.return_value = {"result": 0}
        self.connection.state = {
            (10, PID_MODE): (6, b"\x01"),
            (10, PID_SPEED): (9, struct.pack("<f", 1.6)),
        }
        self.api._client = self.connection

    def test_native_airflow_change_preserves_the_current_speed(self) -> None:
        self.api.set_operating_state(10, MODES[FAN_MODE_EXHAUST])

        self.connection.set_properties.assert_called_once_with(
            10, [(6, PID_MODE, b"\x00")]
        )
        self.assertEqual(self.api._last_directions[10], 0)

    def test_party_command_sets_alternating_and_full_speed_atomically(self) -> None:
        self.api.set_operating_state(10, MODES[FAN_MODE_ALTERNATING], MAX_STAGE)

        self.connection.set_properties.assert_called_once_with(
            10,
            [
                (6, PID_MODE, b"\x02"),
                (9, PID_SPEED, struct.pack("<f", 4.0)),
            ],
        )

    def test_travel_command_sets_exactly_twelve_and_a_half_percent(self) -> None:
        self.api.set_operating_state(10, MODES[FAN_MODE_ALTERNATING], MIN_STAGE)

        properties = self.connection.set_properties.call_args.args[1]
        self.assertEqual(properties[0], (6, PID_MODE, b"\x02"))
        self.assertEqual(struct.unpack("<f", properties[1][2])[0], 0.5)

    def test_selecting_mode_from_night_restores_last_speed(self) -> None:
        self.connection.state[(10, PID_MODE)] = (6, b"\x10")
        self.connection.state[(10, PID_SPEED)] = (9, struct.pack("<f", 0.0))
        self.api._last_active_stages[10] = 1.6

        self.api.set_operating_state(10, MODES[FAN_MODE_SUPPLY])

        properties = self.connection.set_properties.call_args.args[1]
        self.assertEqual(properties[0], (10, PID_MODE_UNTIL, b"\x00" * 4))
        self.assertEqual(properties[1], (6, PID_MODE, b"\x01"))
        self.assertAlmostEqual(struct.unpack("<f", properties[2][2])[0], 1.6)

    def test_rejects_unknown_direction(self) -> None:
        with self.assertRaises(ComfoSpotError):
            self.api.set_operating_state(10, 3)

    def test_rejects_zero_stage_for_operating_mode(self) -> None:
        with self.assertRaises(ComfoSpotError):
            self.api.set_operating_state(10, 2, 0)

    def test_missing_gateway_reply_is_reported(self) -> None:
        self.connection.set_properties.return_value = None

        with self.assertRaises(ComfoSpotError):
            self.api.set_operating_state(10, 2, 4.0)


class _FakeHass:
    """Execute blocking hub calls immediately inside asynchronous tests."""

    async def async_add_executor_job(self, method, *args):
        return method(*args)


class OperatingModeCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    """Exercise persistence, fan presets, and local-time summer transitions."""

    def setUp(self) -> None:
        self.entry = SimpleNamespace(
            entry_id="test-entry",
            options={},
            async_on_unload=Mock(),
        )
        self.api = Mock()
        self.coordinator = ComfoSpotCoordinator(_FakeHass(), self.entry, self.api)
        self.coordinator.data = {
            "zones": {
                10: {"name": "Schlafzimmer", "speed": 1.6, "mode": 2},
                12: {"name": "Wohnzimmer", "speed": 2.0, "mode": 1},
            },
            "system": {},
        }

    def test_fan_exposes_exactly_the_six_requested_modes(self) -> None:
        fan = ComfoSpotFan(self.coordinator, 10)

        self.assertEqual(
            fan._attr_preset_modes,
            ["supply", "exhaust", "alternating", "party", "travel", "summer"],
        )
        self.assertEqual(tuple(fan._attr_preset_modes), FAN_OPERATING_MODES)

    def test_fan_reports_hardware_airflow_direction(self) -> None:
        self.coordinator.data["zones"][10]["mode"] = 0x31

        self.assertEqual(ComfoSpotFan(self.coordinator, 10).preset_mode, "supply")

    def test_fan_reports_exact_stage_as_state_attribute(self) -> None:
        self.assertEqual(
            ComfoSpotFan(self.coordinator, 10).extra_state_attributes,
            {"fan_stage": 1.6},
        )

    def test_stopped_fan_reports_no_operating_mode(self) -> None:
        self.coordinator.data["zones"][10]["speed"] = 0.0
        self.coordinator._operating_modes[10] = FAN_MODE_SUMMER

        self.assertIsNone(ComfoSpotFan(self.coordinator, 10).preset_mode)

    async def test_party_mode_sets_full_speed_and_persists_profile(self) -> None:
        await self.coordinator.async_set_operating_mode(10, FAN_MODE_PARTY)

        self.api.set_operating_state.assert_called_once_with(10, 2, 4.0)
        self.assertEqual(self.coordinator.operating_mode(10), FAN_MODE_PARTY)
        self.assertEqual(
            self.coordinator._mode_store.data, {"zones": {"10": "party"}}
        )

    async def test_travel_mode_sets_native_stage_zero_point_five(self) -> None:
        await self.coordinator.async_set_operating_mode(10, FAN_MODE_TRAVEL)

        self.api.set_operating_state.assert_called_once_with(10, 2, 0.5)
        self.assertEqual(self.coordinator.operating_mode(10), FAN_MODE_TRAVEL)

    async def test_native_supply_mode_clears_a_managed_profile(self) -> None:
        self.coordinator._operating_modes[10] = FAN_MODE_PARTY

        await self.coordinator.async_set_operating_mode(10, FAN_MODE_SUPPLY)

        self.api.set_operating_state.assert_called_once_with(10, 1, None)
        self.assertNotIn(10, self.coordinator._operating_modes)
        self.assertEqual(self.coordinator._mode_store.data, {"zones": {}})

    async def test_rejects_unsupported_operating_mode(self) -> None:
        with self.assertRaises(HomeAssistantError):
            await self.coordinator.async_set_operating_mode(10, "unsupported")

    async def test_manual_speed_change_ends_party_mode(self) -> None:
        self.coordinator._operating_modes[10] = FAN_MODE_PARTY

        await self.coordinator.async_set_stage(10, 1.6)

        self.api.set_stage.assert_called_once_with(10, 1.6)
        self.assertNotIn(10, self.coordinator._operating_modes)

    async def test_manual_direction_change_ends_summer_mode(self) -> None:
        self.coordinator._operating_modes[10] = FAN_MODE_SUMMER

        await self.coordinator.async_set_mode(10, 1)

        self.api.set_mode.assert_called_once_with(10, 1)
        self.assertNotIn(10, self.coordinator._operating_modes)

    async def test_switching_off_ends_the_managed_profile(self) -> None:
        self.coordinator._operating_modes[10] = FAN_MODE_TRAVEL

        await self.coordinator.async_set_preset(10, PRESET_NIGHT)

        self.api.set_preset.assert_called_once_with(10, PRESET_NIGHT, 60)
        self.assertNotIn(10, self.coordinator._operating_modes)

    async def test_fan_service_delegates_to_operating_mode_coordinator(self) -> None:
        fan = ComfoSpotFan(self.coordinator, 10)

        await fan.async_set_preset_mode(FAN_MODE_PARTY)

        self.api.set_operating_state.assert_called_once_with(10, 2, 4.0)
        self.assertEqual(self.coordinator.refresh_count, 1)

    def test_summer_schedule_boundaries(self) -> None:
        for hour, minute, expected in (
            (8, 59, 0),
            (9, 0, 2),
            (20, 59, 2),
            (21, 0, 0),
            (0, 0, 0),
        ):
            with self.subTest(hour=hour, minute=minute):
                self.assertEqual(
                    self.coordinator.summer_direction(
                        datetime(2026, 8, 24, hour, minute)
                    ),
                    expected,
                )

    @patch("comfospot.coordinator.dt_util.now")
    async def test_summer_activation_selects_daytime_alternating(self, now) -> None:
        now.return_value = datetime(2026, 8, 24, 12, 0)

        await self.coordinator.async_set_operating_mode(10, FAN_MODE_SUMMER)

        self.api.set_operating_state.assert_called_once_with(10, 2, None)
        self.assertEqual(self.coordinator.operating_mode(10), FAN_MODE_SUMMER)

    @patch("comfospot.coordinator.dt_util.now")
    async def test_summer_activation_selects_nighttime_exhaust(self, now) -> None:
        now.return_value = datetime(2026, 8, 24, 22, 0)

        await self.coordinator.async_set_operating_mode(10, FAN_MODE_SUMMER)

        self.api.set_operating_state.assert_called_once_with(10, 0, None)

    async def test_summer_transition_updates_only_summer_zones(self) -> None:
        self.coordinator._operating_modes = {
            10: FAN_MODE_SUMMER,
            12: FAN_MODE_PARTY,
        }

        await self.coordinator._async_apply_summer_modes(
            datetime(2026, 8, 24, 21, 0)
        )

        self.api.set_operating_state.assert_called_once_with(10, 0, None)
        self.assertEqual(self.coordinator.refresh_count, 1)

    async def test_summer_transition_skips_already_correct_direction(self) -> None:
        self.coordinator._operating_modes[10] = FAN_MODE_SUMMER

        await self.coordinator._async_apply_summer_modes(
            datetime(2026, 8, 24, 9, 0)
        )

        self.api.set_operating_state.assert_not_called()
        self.assertEqual(self.coordinator.refresh_count, 0)

    async def test_summer_transition_does_not_restart_stopped_fans(self) -> None:
        self.coordinator._operating_modes[10] = FAN_MODE_SUMMER
        self.coordinator.data["zones"][10]["speed"] = 0.0

        await self.coordinator._async_apply_summer_modes(
            datetime(2026, 8, 24, 21, 0)
        )

        self.api.set_operating_state.assert_not_called()

    @patch("comfospot.coordinator.dt_util.now")
    @patch("comfospot.coordinator.async_track_time_change")
    async def test_restart_restores_summer_profile_and_registers_schedule(
        self, track_time_change, now
    ) -> None:
        now.return_value = datetime(2026, 8, 24, 22, 0)
        unsubscribe = Mock()
        track_time_change.return_value = unsubscribe
        self.coordinator._mode_store.data = {
            "zones": {"10": "summer", "12": "invalid", "bad": "party"}
        }

        await self.coordinator.async_initialize_operating_modes()

        self.assertEqual(self.coordinator._operating_modes, {10: FAN_MODE_SUMMER})
        self.api.set_operating_state.assert_called_once_with(10, 0, None)
        track_time_change.assert_called_once_with(
            self.coordinator.hass,
            self.coordinator._async_apply_summer_modes,
            hour=(9, 21),
            minute=0,
            second=0,
        )
        self.entry.async_on_unload.assert_called_once_with(unsubscribe)


if __name__ == "__main__":
    unittest.main()
