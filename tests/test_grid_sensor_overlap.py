"""When Modbus V2.10 replaces the add-on's six grid sensors, and why a setting is unknown."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest

from test_api_login import api
from test_settings import PEAK

_PATH = Path(__file__).resolve().parents[1] / "custom_components/sigen_mysigen/overlap.py"
_SPEC = importlib.util.spec_from_file_location("sigen_mysigen_overlap", _PATH)
overlap = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(overlap)

CLOUD = {"voltage_a": 231.0, "voltage_b": 229.5, "voltage_c": 233.1,
         "current_a": 4.2, "current_b": 0.0, "current_c": 6.1}


def modbus(**changes):
    values = {
        "plant_grid_sensor_phase_a_voltage": 230.4, "plant_grid_sensor_phase_a_current": 4.0,
        "plant_grid_sensor_phase_b_voltage": 230.1, "plant_grid_sensor_phase_b_current": 0.0,
        "plant_grid_sensor_phase_c_voltage": 232.0, "plant_grid_sensor_phase_c_current": -5.9,
    }
    values.update({f"plant_grid_sensor_phase_{key}": value for key, value in changes.items()})
    return values


class TestModbusHasGridReadings(unittest.TestCase):
    def test_the_same_phases_on_both_sides(self):
        self.assertTrue(overlap.modbus_has_grid_readings(CLOUD, modbus()))

    def test_older_firmware_never_counts(self):
        for values in (
            {},
            modbus(b_voltage=None),
            modbus(b_current=None),
            modbus(a_voltage=0.0),
            # The registers' "no value" markers, after the gain of 100.
            modbus(a_voltage=0xFFFFFFFF / 100),
            modbus(a_current=0x7FFFFFFF / 100),
            modbus(a_voltage=float("nan")),
            modbus(a_voltage="230"),
            modbus(c_voltage=180.0),
        ):
            self.assertFalse(overlap.modbus_has_grid_readings(CLOUD, values), values)

    def test_a_single_phase_plant_needs_only_its_phase(self):
        cloud = {"voltage_a": 240.0, "voltage_b": 0.0}
        values = {"plant_grid_sensor_phase_a_voltage": 239.0,
                  "plant_grid_sensor_phase_a_current": 1.0}
        self.assertTrue(overlap.modbus_has_grid_readings(cloud, values))

    def test_nothing_is_decided_without_a_live_grid(self):
        dead = {key: 0.0 for key in CLOUD}
        self.assertFalse(overlap.modbus_has_grid_readings(dead, modbus()))
        self.assertFalse(overlap.modbus_has_grid_readings({}, modbus()))


class TestLimitReason(unittest.TestCase):
    def test_each_reason(self):
        slot = PEAK["settingList"][0]
        for rows, reason in (
            ([slot], None),
            ([], "no_time_slot"),
            ([slot, slot], "several_time_slots"),
            ([{**slot, "peakPower": None}], "limit_not_reported"),
            # A limit of 0 kW is a value.
            ([{**slot, "peakPower": 0.0}], None),
        ):
            peak = api.parse_peak_shaving({**PEAK, "settingList": rows})
            self.assertEqual(peak.single_limit_problem, reason)


if __name__ == "__main__":
    unittest.main()
