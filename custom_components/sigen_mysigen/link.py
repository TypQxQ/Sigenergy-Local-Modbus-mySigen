"""Check that a mySigen account belongs to the linked Modbus plant.

The Modbus integration stores each inverter's serial number in the device
registry. The account is accepted only when mySigen lists at least one of
those serial numbers for its station.
"""
from __future__ import annotations

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .api import MySigenSession, normalize_serial
from .const import MODBUS_DOMAIN
from .overlap import GRID_SENSORS

LINK_OK = None
NO_LOCAL_SERIAL = "no_local_serial"
NO_CLOUD_SERIAL = "no_cloud_serial"
STATION_MISMATCH = "station_mismatch"


def match_station(local: set[str], cloud: set[str]) -> str | None:
    """Return None for a match, otherwise the reason the link is refused."""
    if not local:
        return NO_LOCAL_SERIAL
    if not cloud:
        return NO_CLOUD_SERIAL
    return LINK_OK if local & cloud else STATION_MISMATCH


def local_inverter_serials(hass: HomeAssistant, plant_entry_id: str) -> set[str]:
    """Serial numbers the Modbus integration read for this plant's inverters."""
    return {
        serial
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), plant_entry_id
        )
        if (serial := normalize_serial(device.serial_number))
    }


async def async_link_problem(
    hass: HomeAssistant, session: MySigenSession, plant_entry_id: str
) -> str | None:
    """Compare the plant with the account's station. Raises MySigenError."""
    local = local_inverter_serials(hass, plant_entry_id)
    if not local:
        # Nothing to compare with, so do not ask mySigen at all.
        return NO_LOCAL_SERIAL
    return match_station(local, await session.async_device_serials())


def remote_ems_state(hass: HomeAssistant, plant_entry_id: str) -> str | None:
    """Return "on" or "off" for the plant's Remote EMS switch, else None.

    None means the Modbus integration has no current reading, which must
    not be taken as off.
    """
    for entity in er.async_entries_for_config_entry(er.async_get(hass), plant_entry_id):
        if (
            entity.platform == MODBUS_DOMAIN
            and entity.domain == "switch"
            and entity.unique_id.endswith("_plant_remote_ems_enable")
        ):
            state = hass.states.get(entity.entity_id)
            if state and state.state in ("on", "off"):
                return state.state
            break
    # The switch may be disabled in Home Assistant. Its register is still
    # read, also when the Modbus connection is set to read-only.
    try:
        coordinator = hass.data[MODBUS_DOMAIN][plant_entry_id]["coordinator"]
        if not coordinator.last_update_success:
            return None
        value = coordinator.data["plant"]["plant_remote_ems_enable"]
    except (AttributeError, KeyError, TypeError):
        return None
    return {0: "off", 1: "on"}.get(value)


# "on_generator" is reported by Sigenergy ESS 2.1.1 and later.
_PLANT_GRID_STATES = {
    0: "on_grid", 1: "off_grid_auto", 2: "off_grid_manual", 3: "on_generator",
}


def plant_grid_state(hass: HomeAssistant, plant_entry_id: str) -> str | None:
    """Return the plant's grid connection as the Modbus integration reads it.

    "on_grid", "off_grid_auto" (an outage), "off_grid_manual" or
    "on_generator"; None when there is no current reading.
    """
    for entity in er.async_entries_for_config_entry(er.async_get(hass), plant_entry_id):
        if (
            entity.platform == MODBUS_DOMAIN
            and entity.domain == "sensor"
            and entity.unique_id.endswith("_plant_on_off_grid_status")
        ):
            state = hass.states.get(entity.entity_id)
            if state and state.state in _PLANT_GRID_STATES.values():
                return state.state
            break
    # The sensor may be disabled in Home Assistant; its register is still read.
    try:
        coordinator = hass.data[MODBUS_DOMAIN][plant_entry_id]["coordinator"]
        if not coordinator.last_update_success:
            return None
        value = coordinator.data["plant"]["plant_on_off_grid_status"]
    except (AttributeError, KeyError, TypeError):
        return None
    return _PLANT_GRID_STATES.get(value)


def modbus_plant_values(hass: HomeAssistant, plant_entry_id: str) -> dict:
    """The Modbus integration's latest plant values; empty without a reading.

    Registers are read whether or not their entities are enabled.
    """
    try:
        coordinator = hass.data[MODBUS_DOMAIN][plant_entry_id]["coordinator"]
        if not coordinator.last_update_success:
            return {}
        values = coordinator.data["plant"]
    except (AttributeError, KeyError, TypeError):
        return {}
    return values if isinstance(values, dict) else {}


def modbus_grid_entities(hass: HomeAssistant, plant_entry_id: str) -> dict[str, str]:
    """The add-on's grid sensor keys -> the Modbus entity with the same value."""
    found: dict[str, str] = {}
    for entity in er.async_entries_for_config_entry(er.async_get(hass), plant_entry_id):
        if entity.platform != MODBUS_DOMAIN or entity.domain != "sensor":
            continue
        for key, modbus_key in GRID_SENSORS.items():
            if entity.unique_id.endswith(f"_{modbus_key}"):
                found[key] = entity.entity_id
    return found
