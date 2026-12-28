"""The override the Start battery override button will start."""
from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import (
    AC_CHARGE_MODES,
    AC_PHASES,
    AI_STRATEGIES,
    CUSTOM_PROFILE_MODE,
    CONTROL_MODES,
    DC_CHARGE_MODES,
    OPERATING_MODE_NAMES,
    OPERATING_MODES,
    SMART_LOAD_MODE_NAMES,
    SOLAR_PRIORITIES,
    SmartLoad,
    smart_load_mode_name,
)
from .commands import async_run_setting
from .const import CONF_OVERRIDE_MODE, CONF_PLANT_ENTRY_ID
from .control import (
    async_set_ac_charge_mode,
    async_set_ac_phases,
    async_set_ai_strategy,
    async_set_dc_charge_mode,
    async_set_operating_mode,
    async_set_smart_load_mode,
    async_set_solar_priority,
)
from .link import remote_ems_state
from .entity import MySigenEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the dropdown. Only set up while control is allowed."""
    coordinator = entry.runtime_data
    entities: list[SelectEntity] = [
        OverrideToStart(coordinator, "battery_override_to_start"),
        OperatingMode(coordinator, "operating_mode"),
        AiStrategy(coordinator, "ai_strategy"),
    ]
    if coordinator.has_dc_charger:
        entities.append(DcChargingMode(coordinator, "dc_charger_charging_mode"))
        entities.append(SolarPrioritySelect(coordinator, "solar_priority"))
    if coordinator.has_ac_charger:
        entities.append(AcChargingMode(coordinator, "ac_charger_charging_mode"))
        entities.append(AcPhases(coordinator, "ac_charger_phases"))
    entities.extend(SmartLoadModeSelect(coordinator, load) for load in coordinator.smart_loads)
    async_add_entities(entities)


class OverrideToStart(MySigenEntity, SelectEntity):
    """Stored in Home Assistant. Changing it sends nothing to the plant.

    The options are fixed keys; what the user reads comes from translations.
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(CONTROL_MODES)

    @property
    def available(self) -> bool:
        # A local setting; it does not depend on mySigen being reachable.
        return True

    @property
    def current_option(self) -> str:
        return self.coordinator.override_mode

    async def async_select_option(self, option: str) -> None:
        self.coordinator.set_option(CONF_OVERRIDE_MODE, option)
        self.async_write_ha_state()


class OperatingMode(MySigenEntity, SelectEntity):
    """How the plant runs day to day. It stays until changed back.

    The owner's custom profiles from the app are offered by name. A mode that
    cannot be chosen here, such as Remote EMS, is still shown while the plant
    runs in it; choosing it is refused. The `mode_code` attribute has mySigen's code, also for a mode
    the add-on has no name for.
    """

    _attr_entity_registry_enabled_default = False

    @property
    def options(self) -> list[str]:
        offered = self.coordinator.available_modes
        options = [key for key, code in OPERATING_MODES.items() if code in offered]
        options += self.coordinator.custom_profiles
        current = self.current_option
        if current is not None and current not in options:
            options.append(current)
        return options

    @property
    def available(self) -> bool:
        # Unavailable until the plant has listed the modes it offers.
        return (
            super().available
            and self.coordinator.operating_mode is not None
            and (
                bool(self.coordinator.custom_profiles)
                or any(code in self.coordinator.available_modes for code in OPERATING_MODES.values())
            )
        )

    @property
    def current_option(self) -> str | None:
        mode = self.coordinator.current_mode
        if mode is None:
            return None
        if mode.code == CUSTOM_PROFILE_MODE:
            for name, profile_id in self.coordinator.custom_profiles.items():
                if profile_id == mode.profile_id:
                    return name
        code = mode.code
        return next((key for key, value in OPERATING_MODE_NAMES.items() if value == code), None)

    @property
    def extra_state_attributes(self) -> dict[str, int | None]:
        return {"mode_code": self.coordinator.operating_mode}

    async def async_select_option(self, option: str) -> None:
        plant_entry_id = self.coordinator.config_entry.data[CONF_PLANT_ENTRY_ID]
        await async_run_setting(
            self.coordinator,
            async_set_operating_mode(
                self.coordinator,
                mode=option,
                remote_ems=lambda: remote_ems_state(self.hass, plant_entry_id),
            ),
        )


class DcChargingMode(MySigenEntity, SelectEntity):
    """Chooses how the DC charger charges. It stays until changed back."""

    _attr_entity_registry_enabled_default = False
    _attr_options = list(DC_CHARGE_MODES)

    @property
    def available(self) -> bool:
        mode = self.coordinator.dc_charge_mode
        return super().available and mode is not None and mode.mode is not None

    @property
    def current_option(self) -> str | None:
        mode = self.coordinator.dc_charge_mode
        return mode.mode if mode is not None else None

    async def async_select_option(self, option: str) -> None:
        await async_run_setting(
            self.coordinator, async_set_dc_charge_mode(self.coordinator, mode=option)
        )


class SolarPrioritySelect(MySigenEntity, SelectEntity):
    """Whether the DC charger or the battery gets surplus solar first.

    A setting for the whole plant. Unavailable unless mySigen lists both. The
    `device_order` attribute has mySigen's device codes, first served first.
    """

    _attr_entity_registry_enabled_default = False
    _attr_options = list(SOLAR_PRIORITIES)

    @property
    def available(self) -> bool:
        return super().available and self.current_option is not None

    @property
    def current_option(self) -> str | None:
        priority = self.coordinator.solar_priority
        return priority.first if priority is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, list[int]]:
        priority = self.coordinator.solar_priority
        return {"device_order": priority.order if priority is not None else []}

    async def async_select_option(self, option: str) -> None:
        await async_run_setting(
            self.coordinator, async_set_solar_priority(self.coordinator, first=option)
        )


class AiStrategy(MySigenEntity, SelectEntity):
    """Sigen AI's strategy preference. It stays until changed back.

    Unavailable unless the plant runs in Sigen AI mode.
    """

    _attr_entity_registry_enabled_default = False
    _attr_options = list(AI_STRATEGIES)

    @property
    def available(self) -> bool:
        settings = self.coordinator.ai_settings
        return (
            super().available
            and self.coordinator.operating_mode == OPERATING_MODES["sigen_ai"]
            and settings is not None
            and settings.strategy is not None
        )

    @property
    def current_option(self) -> str | None:
        settings = self.coordinator.ai_settings
        code = settings.strategy if settings is not None else None
        return next((key for key, value in AI_STRATEGIES.items() if value == code), None)

    async def async_select_option(self, option: str) -> None:
        await async_run_setting(
            self.coordinator, async_set_ai_strategy(self.coordinator, strategy=option)
        )


class AcChargingMode(MySigenEntity, SelectEntity):
    """Chooses how the AC charger charges. It stays until changed back.

    Offers the modes the charger lists; all three until it has.
    """

    _attr_entity_registry_enabled_default = False

    @property
    def options(self) -> list[str]:
        offered = self.coordinator.ac_supported_modes
        return [key for key, code in AC_CHARGE_MODES.items() if not offered or code in offered]

    @property
    def available(self) -> bool:
        mode = self.coordinator.ac_charge_mode
        return super().available and mode is not None and mode.mode is not None

    @property
    def current_option(self) -> str | None:
        mode = self.coordinator.ac_charge_mode
        return mode.mode if mode is not None else None

    async def async_select_option(self, option: str) -> None:
        await async_run_setting(
            self.coordinator, async_set_ac_charge_mode(self.coordinator, mode=option)
        )


class AcPhases(MySigenEntity, SelectEntity):
    """How many phases the AC charger uses. It stays until changed back.

    The phases are one extra read every ten minutes, so they are only read
    while this is enabled.
    """

    _attr_entity_registry_enabled_default = False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.coordinator.ac_phases_shown = True
        await self.coordinator.async_request_refresh()

    async def async_will_remove_from_hass(self) -> None:
        self.coordinator.ac_phases_shown = False
        await super().async_will_remove_from_hass()

    @property
    def options(self) -> list[str]:
        output = self.coordinator.ac_output
        if output is None:
            return list(AC_PHASES)
        return [key for key in AC_PHASES if key in output.offered or key == output.phases]

    @property
    def available(self) -> bool:
        return super().available and self.current_option is not None

    @property
    def current_option(self) -> str | None:
        output = self.coordinator.ac_output
        return output.phases if output is not None else None

    async def async_select_option(self, option: str) -> None:
        await async_run_setting(
            self.coordinator, async_set_ac_phases(self.coordinator, phases=option)
        )


class SmartLoadModeSelect(MySigenEntity, SelectEntity):
    """Chooses whether mySigen runs a smart load by itself or by hand.

    Auto lets mySigen decide when the load runs; Manual is where its switch
    works. A mode with no name here is shown as unknown and left alone.
    """

    _attr_options = list(SMART_LOAD_MODE_NAMES.values())
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: Any, load: SmartLoad) -> None:
        super().__init__(
            coordinator, "smart_load_mode_select", f"smart_load_mode_select_{load.load_id}"
        )
        self._load = load
        self._attr_translation_placeholders = {"load": load.name}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.coordinator.shown_smart_load_modes.add(self.unique_id)
        await self.coordinator.async_request_refresh()

    async def async_will_remove_from_hass(self) -> None:
        self.coordinator.shown_smart_load_modes.discard(self.unique_id)
        await super().async_will_remove_from_hass()

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.smart_load_states.get(self._load.load_id) is not None
        )

    @property
    def current_option(self) -> str | None:
        state = self.coordinator.smart_load_states.get(self._load.load_id)
        return smart_load_mode_name(state.operation_mode) if state is not None else None

    async def async_select_option(self, option: str) -> None:
        await async_run_setting(
            self.coordinator,
            async_set_smart_load_mode(
                self.coordinator, load_id=self._load.load_id, manual=option == "manual"
            ),
        )
