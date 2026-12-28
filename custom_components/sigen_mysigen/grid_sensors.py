"""Hand the six Gateway grid sensors over to Sigenergy ESS.

They are removed only on plants where Sigenergy ESS reads the same values
over Modbus, and only after the user confirmed a repair notice that names
the sensors to use instead. A connection that never had them does not get
them on such a plant. A user who chose to keep them keeps them: the notice is
then ignored in Home Assistant, which is also where that choice is stored.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from .const import (
    CONF_GRID_SENSORS_IN_MODBUS,
    CONF_PLANT_ENTRY_ID,
    DOMAIN,
    ISSUE_GRID_SENSORS,
)
from .coordinator import MySigenCoordinator
from .link import modbus_grid_entities, modbus_plant_values
from .overlap import GRID_SENSORS, modbus_has_grid_readings


def issue_id(entry: ConfigEntry) -> str:
    return f"{ISSUE_GRID_SENSORS}_{entry.entry_id}"


def _registered(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, er.RegistryEntry]:
    """The six sensors this connection still has, by key."""
    registry = er.async_get(hass)
    return {
        key: registry.async_get(entity_id)
        for key in GRID_SENSORS
        if (entity_id := registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{key}"
        ))
    }


def _user_keeps_them(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Whether the user ignored the notice, which means keep the sensors."""
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry))
    return issue is not None and issue.dismissed_version is not None


def _provided_by_modbus(hass: HomeAssistant, coordinator: MySigenCoordinator) -> bool:
    gateway = coordinator.data.gateway if coordinator.data else None
    if gateway is None:
        return False
    plant_entry_id = coordinator.config_entry.data[CONF_PLANT_ENTRY_ID]
    # All six must exist as entities too, so the notice can name them.
    return (
        modbus_has_grid_readings(gateway.values, modbus_plant_values(hass, plant_entry_id))
        and modbus_grid_entities(hass, plant_entry_id).keys() == GRID_SENSORS.keys()
    )


@callback
def async_hand_over(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the six sensors and remember that Sigenergy ESS has them."""
    registry = er.async_get(hass)
    for entity in _registered(hass, entry).values():
        registry.async_remove(entity.entity_id)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_GRID_SENSORS_IN_MODBUS: True}
    )


@callback
def async_grid_sensors_wanted(hass: HomeAssistant, coordinator: MySigenCoordinator) -> bool:
    """Whether to add the six sensors now."""
    entry = coordinator.config_entry
    if entry.data.get(CONF_GRID_SENSORS_IN_MODBUS):
        return False
    if _user_keeps_them(hass, entry):
        return True
    in_use = any(not entity.disabled for entity in _registered(hass, entry).values())
    if in_use or not _provided_by_modbus(hass, coordinator):
        return True
    # A new connection, or one where all six are disabled: nothing to warn about.
    async_hand_over(hass, entry)
    return False


@callback
def async_check_grid_sensors(hass: HomeAssistant, coordinator: MySigenCoordinator) -> bool:
    """Show the notice once Modbus has the values. True when there is no more to do."""
    entry = coordinator.config_entry
    if entry.data.get(CONF_GRID_SENSORS_IN_MODBUS):
        return True
    if not _provided_by_modbus(hass, coordinator):
        return False
    ours = _registered(hass, entry)
    if not ours:
        # Not added yet; adding them decides first.
        return False
    theirs = modbus_grid_entities(hass, entry.data[CONF_PLANT_ENTRY_ID])
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id(entry),
        data={"entry_id": entry.entry_id},
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ISSUE_GRID_SENSORS,
        translation_placeholders={
            "name": entry.title,
            "sensors": "\n".join(
                f"- `{entity.entity_id}` → `{theirs[key]}`" for key, entity in ours.items()
            ),
        },
    )
    return True
