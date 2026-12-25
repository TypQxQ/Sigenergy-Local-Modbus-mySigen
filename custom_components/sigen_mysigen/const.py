"""Constants for the Sigenergy ESS mySigen cloud add-on."""
from __future__ import annotations

DOMAIN = "sigen_mysigen"

# The local Modbus integration this add-on extends.
MODBUS_DOMAIN = "sigen"
MIN_MODBUS_VERSION = "2.0.3"
# Keys the Modbus integration stores in its plant config entries.
MODBUS_CONF_DEVICE_TYPE = "device_type"
MODBUS_DEVICE_TYPE_PLANT = "plant"

CONF_PLANT_ENTRY_ID = "plant_entry_id"
CONF_REGION = "region"
DEFAULT_REGION = "eu"

# Set in the entry data once Sigenergy ESS provides the grid voltage and current
# of each phase over Modbus and the add-on's own six sensors are gone.
CONF_GRID_SENSORS_IN_MODBUS = "grid_sensors_in_modbus"
ISSUE_GRID_SENSORS = "grid_sensors_in_modbus"

# Seconds between mySigen reads. Stored in the entry options.
CONF_SCAN_INTERVAL = "scan_interval"
DEFAULT_SCAN_INTERVAL = 30
MIN_SCAN_INTERVAL = 15
MAX_SCAN_INTERVAL = 60

# Whether Home Assistant may start and cancel the battery override.
# Stored in the entry options; off unless the user switches it on.
CONF_ALLOW_CONTROL = "allow_control"
# Whether Home Assistant may also disconnect the plant from the grid. Needs
# allow_control as well; off unless the user switches it on.
CONF_ALLOW_GRID_DISCONNECT = "allow_grid_disconnect"

# What the Start battery override button uses. Stored in the entry options;
# changing them sends nothing to the plant.
CONF_OVERRIDE_MINUTES = "override_minutes"
CONF_OVERRIDE_MODE = "override_mode"
DEFAULT_OVERRIDE_MINUTES = 60
DEFAULT_OVERRIDE_MODE = "hold_battery"
# 0 means no limit.
CONF_OVERRIDE_POWER = "override_power_kw"
# The AC charger's last known max grid power, in kW: mySigen forgets it while
# grid charging is off, and needs it to switch grid charging on.
CONF_AC_GRID_POWER = "ac_grid_power"

# The Modbus integration's per-plant display language for entity names.
MODBUS_CONF_ENTITY_NAME_LANGUAGE = "entity_name_language"
MODBUS_ENTITY_NAME_LANGUAGE_AUTO = "auto"
ENTITY_NAME_LANGUAGES = ("da", "de", "en", "es", "fi", "fr", "it", "nb", "nl", "pl", "sv")

# This add-on's own name language, set under Reconfigure. "plant" follows
# the Sigenergy ESS plant's choice, so both read the same on the shared
# device; "auto" is the Home Assistant server language.
CONF_ENTITY_NAME_LANGUAGE = "entity_name_language"
ENTITY_NAME_LANGUAGE_PLANT = "plant"
ENTITY_NAME_LANGUAGE_AUTO = "auto"
ENTITY_NAME_LANGUAGE_OPTIONS = (
    ENTITY_NAME_LANGUAGE_PLANT, ENTITY_NAME_LANGUAGE_AUTO, *ENTITY_NAME_LANGUAGES,
)


def name_language(choice: str | None, plant_language: str | None) -> str | None:
    """The language for entity names, or None for the server language."""
    if choice not in ENTITY_NAME_LANGUAGE_OPTIONS or choice == ENTITY_NAME_LANGUAGE_PLANT:
        choice = plant_language
    return choice if choice in ENTITY_NAME_LANGUAGES else None
