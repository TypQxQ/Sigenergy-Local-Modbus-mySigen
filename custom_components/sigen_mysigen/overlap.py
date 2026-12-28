"""The six Gateway grid sensors that Modbus V2.10 can replace.

Sigenergy ESS reads the grid voltage and current of each phase over Modbus
where the plant's firmware has them. On those plants the add-on's own six are
duplicates. Nothing here needs Home Assistant.
"""
from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any

PHASES = ("a", "b", "c")
# The add-on's entity key -> the Modbus integration's key for the same value.
GRID_SENSORS: dict[str, str] = {
    **{f"gateway_grid_voltage_{p}": f"plant_grid_sensor_phase_{p}_voltage" for p in PHASES},
    **{f"gateway_grid_current_{p}": f"plant_grid_sensor_phase_{p}_current" for p in PHASES},
}

# A phase below this is not in use, or the grid is down: nothing to compare.
_LIVE_VOLTAGE = 50.0
# The two are read at different moments, so allow some difference.
_VOLTAGE_TOLERANCE = 0.1
# Above this is a register's "no value" marker rather than a current.
_MAX_CURRENT = 10_000.0


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def modbus_has_grid_readings(cloud: Mapping[str, Any], modbus: Mapping[str, Any]) -> bool:
    """Whether Modbus gives the same phases as mySigen's Gateway readings.

    `cloud` holds mySigen's readings (`voltage_a`), `modbus` the Modbus
    integration's plant values. Every phase that is live in mySigen needs a
    matching Modbus voltage and a believable current. The values are compared,
    not the firmware version: older firmware and some models never fill these
    registers, and a zero or a marker value there must not count.
    """
    live = False
    for phase in PHASES:
        voltage = _number(cloud.get(f"voltage_{phase}"))
        if voltage is None or voltage < _LIVE_VOLTAGE:
            continue
        live = True
        other = _number(modbus.get(f"plant_grid_sensor_phase_{phase}_voltage"))
        if other is None or abs(other - voltage) > voltage * _VOLTAGE_TOLERANCE:
            return False
        current = _number(modbus.get(f"plant_grid_sensor_phase_{phase}_current"))
        if current is None or abs(current) > _MAX_CURRENT:
            return False
    return live
