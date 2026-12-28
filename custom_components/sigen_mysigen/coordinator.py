"""Polling of mySigen for one linked plant."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    AcChargeMode,
    AcOutput,
    BatteryExport,
    GridCurrentLimit,
    CurrentMode,
    DcChargeMode,
    DayPrices,
    DcChargeSetting,
    GridConnection,
    PeakShaving,
    CONTROL_MODES,
    MAX_AC_GRID_POWER_KW,
    MAX_OVERRIDE_MINUTES,
    MAX_POWER_LIMIT_KW,
    MIN_OVERRIDE_MINUTES,
    GatewayReadings,
    ModeChoices,
    MySigenAuthError,
    MySigenConnectionError,
    MySigenError,
    MySigenPermissionError,
    MySigenRateLimitError,
    MySigenSession,
    SignInGuard,
    OverrideStatus,
    SmartLoad,
    SmartLoadState,
    SolarPriority,
    prices_read_due,
    read_retry_wait,
    smart_load_read_due,
    StormWatch,
    AiSettings,
    normalize_serial,
    single_send_trace_config,
)
from .modules import INFO, ModuleReader
from .pv_names import (
    PvNameStore,
    async_send_pv_names,
    can_send_pv_names,
    find_pv_string_devices,
)
from .sign_in import SavedSignIn
from .const import (
    CONF_ALLOW_CONTROL,
    CONF_ALLOW_GRID_DISCONNECT,
    CONF_OVERRIDE_MINUTES,
    CONF_OVERRIDE_MODE,
    CONF_OVERRIDE_POWER,
    CONF_AC_GRID_POWER,
    CONF_PLANT_ENTRY_ID,
    DEFAULT_OVERRIDE_MINUTES,
    DEFAULT_OVERRIDE_MODE,
    CONF_REGION,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    MODBUS_DOMAIN,
)

_LOGGER = logging.getLogger(__name__)

_BACKOFF_START = 30.0
_BACKOFF_MAX = 900.0
# Settings that stay until changed are read this often; without control only
# peak shaving, the one shown read-only. A change reads them back at once.
_SETTINGS_INTERVAL = 600.0
# How often the station's charger list is read again.
_CHARGER_RECHECK = 3600.0
# How often the electricity prices are read. The list holds the coming prices
# too, so the add-on changes price by itself in between.
_PRICES_INTERVAL = 3600.0
# How often the operating modes and custom profiles are listed again.
_MODES_RECHECK = 3600.0
# A failed charger, Storm Watch or smart load read is tried again this soon,
# then after twice as long each time it fails again.
_READ_RETRY = 60.0
# How long "no Gateway" is trusted before mySigen is asked again. Long
# enough not to bother the service, short enough that a Gateway that was
# added, or an answer that was a temporary error, is picked up the same day.
_GATEWAY_RECHECK = 3600.0
# Reads that only feed entities that start disabled -> those entities, as
# (platform, key). Each is made only while one of them is enabled. Reads that
# feed an entity that starts enabled are not listed: they are always made.
_READ_FOR: dict[str, tuple[tuple[str, str], ...]] = {
    "mode_choices": (("select", "operating_mode"),),
    # The Sigen AI controls are available only in Sigen AI mode.
    "current_mode": (
        ("select", "operating_mode"), ("select", "ai_strategy"), ("switch", "vacation_mode"),
    ),
    "battery_export": (("switch", "battery_export"),),
    "grid_current_limit": (("number", "grid_current_limit"),),
    "ai_settings": (("select", "ai_strategy"), ("switch", "vacation_mode")),
    "grid_connection": (("switch", "grid_disconnect"),),
    "solar_priority": (("select", "solar_priority"),),
}


def _write_session(hass: HomeAssistant) -> Any:
    """Create the session used for changes; it never repeats a request.

    One per coordinator. Home Assistant closes it when the config entry is
    unloaded, so it must not be kept and reused across reloads.
    """
    session = async_create_clientsession(
        hass, trace_configs=[single_send_trace_config()]
    )
    # Second safeguard for the same thing, where aiohttp offers it.
    if hasattr(session, "_retry_connection"):
        session._retry_connection = False  # noqa: SLF001
    return session


@dataclass(frozen=True)
class MySigenData:
    """One poll. `gateway` is None when it gave no readings this time."""

    override: OverrideStatus
    gateway: GatewayReadings | None


def _retry_read_at(now: float, failures: int) -> float:
    """The read time to note after a failed read, so the next one comes early."""
    return now - _SETTINGS_INTERVAL + read_retry_wait(
        failures, start=_READ_RETRY, longest=_SETTINGS_INTERVAL,
    )


class MySigenCoordinator(DataUpdateCoordinator[MySigenData]):
    """Read the battery override and the Gateway at the configured interval."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        interval = min(MAX_SCAN_INTERVAL, max(MIN_SCAN_INTERVAL, int(interval)))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=timedelta(seconds=interval),
        )
        # As it was at setup: Reconfigure changes the entry before the reload.
        self._account = (entry.data[CONF_REGION], entry.data[CONF_USERNAME])
        self._saved_sign_in = SavedSignIn(hass, entry.data[CONF_PLANT_ENTRY_ID])
        self.session = MySigenSession(
            async_get_clientsession(hass),
            entry.data[CONF_REGION],
            entry.data[CONF_USERNAME],
            entry.data[CONF_PASSWORD],
            write_session=_write_session(hass),
            # Kept across setup attempts, like the rate limit below.
            guard=hass.data.setdefault(DOMAIN, {}).setdefault(
                f"{entry.entry_id}_sign_in", SignInGuard()
            ),
            save=self._async_save_sign_in,
        )
        self.last_success: datetime | None = None
        # Entity names in the plant's chosen language; None for Automatic.
        self.entity_name_translations: dict[str, str] | None = None
        # The plant's setting those names were loaded for.
        self.entity_name_language: str | None = None
        # Platforms set up for this entry, so unload matches setup.
        self.platforms: list[str] = []
        # One command at a time per connection.
        self.command_lock = asyncio.Lock()
        # How the last start or cancel ended, for the sensor and diagnostics.
        self.last_command: dict[str, str] | None = None
        # Settings that stay until changed (step C); None when not read.
        self.available_modes: frozenset[int] = frozenset()
        # The app's custom profiles: name -> profile ID.
        self.custom_profiles: dict[str, int] = {}
        self._modes_read_at = float("-inf")
        self.current_mode: CurrentMode | None = None
        self.battery_export: BatteryExport | None = None
        self.peak_shaving: PeakShaving | None = None
        self.grid_current_limit: GridCurrentLimit | None = None
        # Sigen AI vacation mode and strategy preference.
        self.ai_settings: AiSettings | None = None
        self.last_setting: dict[str, str] | None = None
        # Grid connection (step D); only read while disconnecting is allowed.
        self.grid_connection: GridConnection | None = None
        # True from a state between on and off until a settled answer arrives,
        # also through answers that could not be read.
        self._grid_following = False
        # Plant setting -> how its last read ended without a value.
        self.setting_problems: dict[str, str] = {}
        # DC charger (step E); read whenever mySigen lists a charger.
        self.dc_charge_mode: DcChargeMode | None = None
        self.dc_charge_setting: DcChargeSetting | None = None
        self.v2x_enabled: bool | None = None
        # Who gets surplus solar first; read while control is allowed.
        self.solar_priority: SolarPriority | None = None
        self.soc_range: tuple[int, int] | None = None
        # AC charger; read with the DC charger whenever mySigen lists one.
        self.ac_charge_mode: AcChargeMode | None = None
        # The mode codes the charger offers; read once, empty until then.
        self.ac_supported_modes: frozenset[int] = frozenset()
        self.ac_session_energy: float | None = None
        # Today's electricity prices; read only while a price sensor is enabled.
        self.prices: DayPrices | None = None
        self.shown_prices: set[str] = set()
        self._prices_read_at = float("-inf")
        # Failed reads in a row, and when to try again after them.
        self._prices_failures = 0
        self._prices_retry_at = 0.0
        # The AC charger's phases. Read only while the dropdown is enabled.
        self.ac_output: AcOutput | None = None
        self.ac_phases_shown = False
        self._ac_output_read_at = float("-inf")
        self._ac_output_failures = 0
        self._charger_read_at = float("-inf")
        # Charger reads in a row in which a value failed.
        self._charger_failures = 0
        # The charger list is read again this often; a change reloads the entry.
        self._station_reread_at = time.monotonic() + _CHARGER_RECHECK
        self._settings_read_at = float("-inf")
        # Smart loads on SigenStor and Gateway ports; listed at setup while
        # control is allowed, and checked again with the charger list.
        self.smart_loads: tuple[SmartLoad, ...] = ()
        # Load id -> state; a load missing here shows as unavailable.
        self.smart_load_states: dict[int, SmartLoadState] = {}
        # Loads whose switch is enabled in Home Assistant. The states are
        # read at every poll only while there is one.
        self.watched_smart_loads: set[int] = set()
        # Unique IDs of the enabled smart load mode sensors and selects. The
        # states are read every ten minutes while there is one and no switch
        # is watched. By entity, so a load's sensor and select each count.
        self.shown_smart_load_modes: set[str] = set()
        # When the smart loads' states were last read (time.monotonic()).
        self._smart_load_read_at = float("-inf")
        # Failed reads of them in a row.
        self._smart_load_failures = 0
        # Storm Watch; read only where mySigen shows it for the station. None
        # until read and after a failed read.
        self.storm_watch: StormWatch | None = None
        self._storm_read_at = float("-inf")
        self._storm_failures = 0
        # PV string names that earlier versions set, until handed over.
        self.pv_name_store = PvNameStore(
            hass, entry.entry_id, entry.data[CONF_PLANT_ENTRY_ID], DOMAIN
        )
        # Inverters whose names were read the last time, with how many names.
        self.pv_name_counts: dict[str, int] = {}
        # Whether Sigenergy ESS took them; None before the first attempt.
        self.pv_names_taken: bool | None = None
        # Battery modules; set up once the device tree has been read.
        self.modules = ModuleReader(())
        # Serial -> the module's device.
        self.module_devices: dict[str, dr.DeviceEntry] = {}
        # None until mySigen has answered: True with readings, False without.
        # While False the Gateway is asked once an hour, not on every poll.
        self.has_gateway: bool | None = None
        self._gateway_recheck_at = 0.0
        # Gateway sensors from an earlier start prove there is a Gateway; an
        # answer without readings then never switches the reads off.
        self.gateway_seen_before = any(
            entity.unique_id.startswith(f"{entry.entry_id}_gateway_grid_")
            for entity in er.async_entries_for_config_entry(
                er.async_get(hass), entry.entry_id
            )
        )
        # Counts override states published by commands, so a poll that was
        # already under way can tell its own reading is the older one.
        self._published = 0
        # True when mySigen refused the read itself, not the sign-in.
        self.permission_denied = False
        # Result of the startup station check, for diagnostics.
        self.link_problem: str | None = None
        # Kept outside the coordinator: a failed first refresh discards the
        # coordinator, and the next setup attempt must still honour the wait.
        self._limits: dict[str, float] = hass.data.setdefault(DOMAIN, {}).setdefault(
            entry.entry_id, {"blocked_until": 0.0, "streak": 0}
        )

    @property
    def link_verified(self) -> bool:
        """True when startup matched the account's station to the plant."""
        return self.link_problem is None

    @property
    def allow_control(self) -> bool:
        """True only when the user switched control on for this connection."""
        return self.config_entry.options.get(CONF_ALLOW_CONTROL) is True

    @property
    def allow_grid_disconnect(self) -> bool:
        """True only when control and grid disconnecting are both switched on."""
        return self.allow_control and (
            self.config_entry.options.get(CONF_ALLOW_GRID_DISCONNECT) is True
        )

    @property
    def override_minutes(self) -> int:
        """The duration the Start button uses, kept inside the allowed range."""
        try:
            minutes = int(self.config_entry.options.get(
                CONF_OVERRIDE_MINUTES, DEFAULT_OVERRIDE_MINUTES
            ))
        except (TypeError, ValueError):
            minutes = DEFAULT_OVERRIDE_MINUTES
        return min(MAX_OVERRIDE_MINUTES, max(MIN_OVERRIDE_MINUTES, minutes))

    @property
    def override_power_kw(self) -> float | None:
        """The power limit the Start button uses; None means no limit."""
        try:
            power = float(self.config_entry.options.get(CONF_OVERRIDE_POWER, 0))
        except (TypeError, ValueError):
            return None
        return power if 0 < power <= MAX_POWER_LIMIT_KW else None

    @property
    def override_mode(self) -> str:
        """The override the Start button starts."""
        mode = self.config_entry.options.get(CONF_OVERRIDE_MODE)
        return mode if mode in CONTROL_MODES else DEFAULT_OVERRIDE_MODE

    def set_option(self, key: str, value: Any) -> None:
        """Store a local setting. Nothing is sent and nothing is reloaded."""
        self.hass.config_entries.async_update_entry(
            self.config_entry, options={**self.config_entry.options, key: value}
        )

    def record_setting(self, action: str, result: str) -> None:
        """Remember how the last setting change ended, for diagnostics."""
        self.last_setting = {
            "action": action,
            "result": result,
            "at": dt_util.utcnow().isoformat(),
        }

    def _read_wanted(self, name: str) -> bool:
        """Whether an entity that shows this read is enabled.

        Taken from the entity registry, which knows it before the entities are
        added. Home Assistant reloads the entry when one is enabled.
        """
        registry = er.async_get(self.hass)
        for platform, key in _READ_FOR[name]:
            entity_id = registry.async_get_entity_id(
                platform, DOMAIN, f"{self.config_entry.entry_id}_{key}"
            )
            entity = registry.async_get(entity_id) if entity_id else None
            if entity is not None and not entity.disabled:
                return True
        return False

    def missing_reason(self, name: str) -> str | None:
        """Why a plant setting has no value, or None when it has one."""
        if getattr(self, name) is not None:
            return None
        return self.setting_problems.get(name, "not_read_yet")

    def read_settings_soon(self) -> None:
        """Read the settings again at the next poll."""
        self._settings_read_at = float("-inf")
        self._charger_read_at = float("-inf")
        self._ac_output_read_at = float("-inf")
        self._smart_load_read_at = float("-inf")

    @property
    def operating_mode(self) -> int | None:
        """The code of the operating mode in use."""
        return self.current_mode.code if self.current_mode is not None else None

    @property
    def ac_grid_power(self) -> float | None:
        """The last known max grid power for the AC charger, in kW."""
        try:
            power = float(self.config_entry.options.get(CONF_AC_GRID_POWER, 0))
        except (TypeError, ValueError):
            return None
        return power if 0 < power <= MAX_AC_GRID_POWER_KW else None

    def remember_ac_grid_power(self, power_kw: float | None) -> None:
        """Keep the power for when grid charging is switched on again."""
        if power_kw and power_kw != self.ac_grid_power:
            self.set_option(CONF_AC_GRID_POWER, power_kw)
            self.async_update_listeners()

    def _keep_mode_choices(self, choices: ModeChoices) -> None:
        """An answer without any mode is more likely a passing fault."""
        if choices.codes:
            self.available_modes = choices.codes
            self.custom_profiles = choices.profiles
            self._modes_read_at = time.monotonic()

    def publish_mode_choices(self, choices: ModeChoices) -> None:
        self._keep_mode_choices(choices)
        self.async_update_listeners()

    def publish_operating_mode(self, mode: CurrentMode) -> None:
        self.current_mode = mode
        self.async_update_listeners()

    def publish_battery_export(self, export: BatteryExport) -> None:
        self.battery_export = export
        self.async_update_listeners()

    def publish_peak_shaving(self, schedule: PeakShaving) -> None:
        self.peak_shaving = schedule
        self.async_update_listeners()

    def publish_grid_current_limit(self, limit: GridCurrentLimit) -> None:
        self.grid_current_limit = limit
        self.async_update_listeners()

    @property
    def has_dc_charger(self) -> bool:
        return self.session.dc_serial is not None

    @property
    def has_ac_charger(self) -> bool:
        return self.session.ac_serial is not None

    def publish_ac_charge_mode(self, value: AcChargeMode) -> None:
        self.ac_charge_mode = value
        self.remember_ac_grid_power(value.grid_power)
        self.async_update_listeners()

    def publish_ac_output(self, value: AcOutput) -> None:
        self.ac_output = value
        self.async_update_listeners()

    def publish_dc_charge_mode(self, value: DcChargeMode) -> None:
        self.dc_charge_mode = value
        self.async_update_listeners()

    def publish_dc_charge_setting(self, value: DcChargeSetting) -> None:
        self.dc_charge_setting = value
        self.async_update_listeners()

    def publish_solar_priority(self, value: SolarPriority) -> None:
        self.solar_priority = value
        self.async_update_listeners()

    def publish_v2x_enabled(self, value: bool) -> None:
        self.v2x_enabled = value
        self.async_update_listeners()

    def publish_ai_settings(self, value: AiSettings) -> None:
        self.ai_settings = value
        self.async_update_listeners()

    async def _async_read_storm_watch(self) -> None:
        """Read Storm Watch. A failing read clears it and is retried soon."""
        async with self.command_lock:
            if self.rate_limit_wait:
                return
            now = time.monotonic()
            self._storm_read_at = now
            try:
                self.storm_watch = await self.session.async_storm_watch()
                self._storm_failures = 0
            except (MySigenConnectionError, MySigenPermissionError) as err:
                # An old "no alert" must not stay on show.
                _LOGGER.debug("mySigen Storm Watch read failed: %s", err)
                self.storm_watch = None
                self._storm_failures += 1
                self._storm_read_at = _retry_read_at(now, self._storm_failures)

    async def async_update_pv_names(self) -> None:
        """Send the app's PV string names to Sigenergy ESS, which uses them.

        Nothing is read for a Sigenergy ESS that can't take them. Sign-in and rate-limit errors are raised; an inverter whose names
        cannot be read is left as it is.
        """
        if not can_send_pv_names(self.hass, MODBUS_DOMAIN):
            self.pv_names_taken = False
            return
        plant_entry_id = self.config_entry.data[CONF_PLANT_ENTRY_ID]
        devices = find_pv_string_devices(
            dr.async_get(self.hass), plant_entry_id, MODBUS_DOMAIN, normalize_serial
        )
        names: dict[str, dict[int, str]] = {}
        for serial in sorted({device.serial for device in devices}):
            try:
                found = await self.session.async_pv_names(serial)
            except (MySigenConnectionError, MySigenPermissionError) as err:
                _LOGGER.debug("mySigen PV string name read failed: %s", err)
                continue
            if found is not None:
                names[serial] = found
        self.pv_name_counts = {serial: len(found) for serial, found in names.items()}
        if names:
            self.pv_names_taken = await async_send_pv_names(
                self.hass, self.pv_name_store, plant_entry_id, MODBUS_DOMAIN, devices, names
            )

    def publish_smart_load(self, load_id: int, state: SmartLoadState) -> None:
        self.smart_load_states = {**self.smart_load_states, load_id: state}
        self.async_update_listeners()

    async def _async_read_smart_loads(self) -> None:
        """Read the smart loads' states. A failing read clears them."""
        async with self.command_lock:
            if self.rate_limit_wait:
                return
            now = time.monotonic()
            self._smart_load_read_at = now
            try:
                self.smart_load_states = await self.session.async_smart_load_states()
                self._smart_load_failures = 0
            except (MySigenConnectionError, MySigenPermissionError) as err:
                # mySigen no longer confirms the old states: show them as
                # unavailable rather than as current.
                _LOGGER.debug("mySigen smart load read failed: %s", err)
                self.smart_load_states = {}
                # Without an enabled switch the next read is ten minutes away.
                self._smart_load_failures += 1
                self._smart_load_read_at = _retry_read_at(now, self._smart_load_failures)

    async def _async_read_charger(self) -> None:
        """Read the chargers' settings. A failing read clears its value."""
        async with self.command_lock:
            if self.rate_limit_wait:
                return
            now = time.monotonic()
            self._charger_read_at = now
            reads = []
            if self.has_dc_charger:
                reads += [
                    ("dc_charge_mode", self.session.async_dc_charge_mode),
                    ("dc_charge_setting", self.session.async_dc_charge_setting),
                    ("v2x_enabled", self.session.async_v2x_enabled),
                ]
                if self.allow_control and self._read_wanted("solar_priority"):
                    reads.append(("solar_priority", self.session.async_solar_priority))
                else:
                    self.solar_priority = None
            if self.soc_range is None:
                # The charge limit's and both battery boost cut-offs' range.
                reads.append(("soc_range", self.session.async_soc_range))
            if self.has_ac_charger:
                reads += [
                    ("ac_charge_mode", self.session.async_ac_charge_mode),
                    ("ac_session_energy", self.session.async_ac_session_energy),
                ]
                if not self.ac_supported_modes:
                    reads.append(("ac_supported_modes", self.session.async_ac_supported_modes))
            failed = False
            for name, read in reads:
                try:
                    setattr(self, name, await read())
                except (MySigenConnectionError, MySigenPermissionError) as err:
                    # mySigen no longer confirms the old value: show it as
                    # unavailable rather than as current.
                    _LOGGER.debug("mySigen %s read failed: %s", name, err)
                    setattr(self, name, frozenset() if name == "ac_supported_modes" else None)
                    failed = True
            if self.allow_control and self.has_ac_charger and self.ac_charge_mode is not None:
                self.remember_ac_grid_power(self.ac_charge_mode.grid_power)
            self._charger_failures = self._charger_failures + 1 if failed else 0
            if failed:
                self._charger_read_at = _retry_read_at(now, self._charger_failures)

    async def _async_read_ac_output(self) -> None:
        """Read the AC charger's phases. A failing read clears them."""
        async with self.command_lock:
            if self.rate_limit_wait:
                return
            now = time.monotonic()
            self._ac_output_read_at = now
            try:
                self.ac_output = await self.session.async_ac_output()
                self._ac_output_failures = 0
            except (MySigenConnectionError, MySigenPermissionError) as err:
                _LOGGER.debug("mySigen AC charger phases read failed: %s", err)
                self.ac_output = None
                self._ac_output_failures += 1
                self._ac_output_read_at = _retry_read_at(now, self._ac_output_failures)

    @property
    def prices_known(self) -> bool:
        """Whether the price list covers this moment.

        A list read earlier today still applies after a failed read. One that
        has run out never does: its last price must not stand in for a later one.
        """
        now = dt_util.now().replace(tzinfo=None)
        return (
            self.prices is not None and self.prices.day == now.date()
            and now < self.prices.listed_until
        )

    def price_now(self, kind: str) -> float | None:
        """The buy or sell price per kWh that applies now."""
        if self.prices is None:
            return None
        point = self.prices.at(dt_util.now().replace(tzinfo=None))
        return getattr(point, kind) if point is not None else None

    async def _async_read_prices(self) -> None:
        """Read today's electricity prices."""
        async with self.command_lock:
            if self.rate_limit_wait:
                return
            now = time.monotonic()
            self._prices_read_at = now
            try:
                prices = await self.session.async_day_prices(dt_util.now().date())
                if prices is None:
                    raise MySigenConnectionError("no readable price list")
            except (MySigenConnectionError, MySigenPermissionError) as err:
                _LOGGER.debug("mySigen electricity price read failed: %s", err)
                self._prices_failures += 1
                self._prices_retry_at = now + read_retry_wait(
                    self._prices_failures, start=_READ_RETRY, longest=_SETTINGS_INTERVAL,
                )
                return
            self.prices = prices
            self._prices_failures = 0

    @property
    def _prices_due(self) -> bool:
        if not self.shown_prices:
            return False
        now = time.monotonic()
        if self._prices_failures:
            return now >= self._prices_retry_at
        return prices_read_due(
            self.prices, now=dt_util.now().replace(tzinfo=None),
            since_read=now - self._prices_read_at,
            interval=_PRICES_INTERVAL, shortest=_SETTINGS_INTERVAL,
        )

    async def _async_recheck_chargers(self) -> None:
        """Read the station's charger list again; reload when it changed.

        Holds the command lock, so a running command finishes against the
        charger it read.
        """
        async with self.command_lock:
            if self.rate_limit_wait:
                return
            self._station_reread_at = time.monotonic() + _CHARGER_RECHECK
            before = self.session.dc_serial
            ac_before = self.session.ac_serial
            storm_before = self.session.storm_watch_shown
            try:
                same_station = await self.session.async_read_station()
            except (MySigenConnectionError, MySigenPermissionError) as err:
                _LOGGER.debug("mySigen station read failed: %s", err)
                return
            if not same_station:
                # Not checked against the plant: block every change at once,
                # and let the reload check the new station from the start.
                self.link_problem = "station_changed"
                _LOGGER.warning("The mySigen account opens a different station now; reloading")
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
                return
            if self.session.dc_serial != before:
                _LOGGER.info("mySigen lists a different DC charger now; reloading")
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
                return
            if self.session.ac_serial != ac_before:
                _LOGGER.info("mySigen lists a different AC charger now; reloading")
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
                return
            if self.session.storm_watch_shown != storm_before:
                _LOGGER.info("mySigen shows Storm Watch differently now; reloading")
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
                return
            # Names set in the app since the last check.
            await self.async_update_pv_names()
            try:
                modules = await self.session.async_read_battery_modules()
            except (MySigenConnectionError, MySigenPermissionError) as err:
                _LOGGER.debug("mySigen device tree read failed: %s", err)
                return
            # An empty list is more likely a passing fault than every module
            # gone, so only a list with modules replaces the current one. A
            # module that moved keeps its serial but changes its position or
            # inverter, which its device shows, so whole records are compared.
            if modules and set(modules) != set(self.modules.modules):
                _LOGGER.info("mySigen lists different battery modules now; reloading")
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
                return
            # Also with control off: the mode sensors follow the list.
            try:
                loads = await self.session.async_smart_loads()
            except (MySigenConnectionError, MySigenPermissionError) as err:
                _LOGGER.debug("mySigen smart load list read failed: %s", err)
                return
            # The list comes with the generator and other devices, so an
            # answer that lists no smart load is still an answer.
            if set(loads) != set(self.smart_loads):
                _LOGGER.info("mySigen lists different smart loads now; reloading")
                self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    async def _async_read_module(self) -> None:
        """Read the battery module that is due, and name its device."""
        serial = await self.modules.async_read_next(self.session, time.monotonic())
        static = self.modules.data[INFO].get(serial) if serial else None
        if not static:
            return
        registry = dr.async_get(self.hass)
        # By the ID setup registered: identifiers are unique only per entry.
        placed = self.module_devices.get(serial)
        device = registry.async_get(placed.id) if placed is not None else None
        model, firmware = static.get("model"), static.get("firmware")
        if device is not None and (
            (model and device.model != model) or (firmware and device.sw_version != firmware)
        ):
            registry.async_update_device(
                device.id,
                model=model or device.model,
                sw_version=firmware or device.sw_version,
            )

    def publish_grid_connection(self, connection: GridConnection) -> None:
        self.grid_connection = connection
        self._grid_following = not connection.settled
        self.async_update_listeners()

    @property
    def _grid_changing(self) -> bool:
        """True while the plant is on its way off or back onto the grid."""
        return self.allow_grid_disconnect and self._grid_following

    async def _async_read_grid(self) -> None:
        """Read only the grid connection, while it is changing."""
        async with self.command_lock:
            if self.rate_limit_wait:
                return
            await self._async_read_grid_locked()

    async def _async_read_grid_locked(self) -> None:
        try:
            connection = await self.session.async_grid_connection()
        except (MySigenConnectionError, MySigenPermissionError) as err:
            _LOGGER.debug("mySigen grid connection read failed: %s", err)
            return
        self.grid_connection = connection
        if connection is not None:
            self._grid_following = not connection.settled

    async def _async_read_settings(self) -> None:
        """Read the settings step C shows. One failing read keeps its old value.

        Holds the command lock, so a read cannot overlap a change and then
        overwrite the value the change confirmed.
        """
        async with self.command_lock:
            # A change that held the lock may have run into a rate limit.
            # Skip this read; it is tried again at the next poll.
            if self.rate_limit_wait:
                return
            await self._async_read_settings_locked()

    @property
    def _modes_due(self) -> bool:
        """List the modes at first, hourly, and for a profile not known yet."""
        mode = self.current_mode
        return (
            not self.available_modes
            or time.monotonic() - self._modes_read_at >= _MODES_RECHECK
            or (
                mode is not None and mode.profile_id is not None
                and mode.profile_id not in self.custom_profiles.values()
            )
        )

    async def _async_read_settings_locked(self) -> None:
        self._settings_read_at = time.monotonic()
        if not self._read_wanted("mode_choices"):
            self.available_modes, self.custom_profiles = frozenset(), {}
        elif self.allow_control and self._modes_due:
            try:
                choices = await self.session.async_mode_choices()
            except (MySigenConnectionError, MySigenPermissionError) as err:
                _LOGGER.debug("mySigen mode list read failed: %s", err)
            else:
                self._keep_mode_choices(choices)
        reads = [("peak_shaving", self.session.async_peak_shaving)]
        if self.allow_control:
            # Shown only by controls, so not asked for without them.
            for name, read in (
                ("current_mode", self.session.async_current_mode),
                ("battery_export", self.session.async_battery_export),
                ("grid_current_limit", self.session.async_grid_current_limit),
                ("ai_settings", self.session.async_ai_settings),
            ):
                # The AI settings are read once at each start in any case: they
                # tell whether the plant gets the vacation mode switch.
                if self._read_wanted(name) or (
                    name == "ai_settings" and name not in self.setting_problems
                ):
                    reads.append((name, read))
                else:
                    # An old value must not stay on show in diagnostics.
                    setattr(self, name, None)
                    self.setting_problems[name] = "not_enabled"
        for name, read in reads:
            try:
                setattr(self, name, await read())
                self.setting_problems[name] = "not_reported"
            except MySigenPermissionError as err:
                _LOGGER.debug("mySigen %s read not allowed: %s", name, err)
                self.setting_problems[name] = "not_allowed"
            except MySigenConnectionError as err:
                _LOGGER.debug("mySigen %s read failed: %s", name, err)
                self.setting_problems[name] = "read_failed"
        if not self._read_wanted("grid_connection"):
            self.grid_connection = None
        elif self.allow_grid_disconnect:
            await self._async_read_grid_locked()

    def record_command(self, action: str, result: str) -> None:
        """Remember how a command ended and tell the entities."""
        self.last_command = {
            "action": action,
            "result": result,
            "at": dt_util.utcnow().isoformat(),
        }
        self.async_update_listeners()

    def publish_override(self, status: OverrideStatus) -> None:
        """Show a freshly read override state without waiting for a poll."""
        gateway = self.data.gateway if self.data else None
        self.last_success = dt_util.utcnow()
        self._published += 1
        self.async_set_updated_data(MySigenData(status, gateway))

    async def async_restore_sign_in(self) -> None:
        """Use the sign-in saved before the restart, if there is one."""
        self.session.restore(await self._saved_sign_in.async_load(*self._account))

    async def _async_save_sign_in(self, refresh_token: str) -> None:
        await self._saved_sign_in.async_save(*self._account, refresh_token)

    @property
    def rate_limit_wait(self) -> float:
        """Seconds left of the pause mySigen asked for; 0 when none."""
        return max(0.0, self._limits["blocked_until"] - time.monotonic())

    def note_rate_limit(self, err: MySigenRateLimitError) -> float:
        """Record a rate limit and return how long to stay quiet."""
        self._limits["streak"] += 1
        wait = err.retry_after or min(
            _BACKOFF_START * 2 ** (self._limits["streak"] - 1), _BACKOFF_MAX
        )
        self._limits["blocked_until"] = time.monotonic() + wait
        return wait

    async def _async_gateway(self) -> GatewayReadings | None:
        """Read the Gateway without letting it fail the whole poll."""
        if self.has_gateway is False and time.monotonic() < self._gateway_recheck_at:
            return None
        try:
            gateway = await self.session.async_gateway_readings()
        except MySigenPermissionError as err:
            _LOGGER.debug("mySigen Gateway read not allowed: %s", err)
            self._no_gateway_answer()
            return None
        except MySigenConnectionError as err:
            _LOGGER.debug("mySigen Gateway read failed: %s", err)
            if err.status is not None:
                # mySigen answered with an error. That may mean no Gateway or
                # a temporary fault, so it is asked again in an hour.
                self._no_gateway_answer()
            # Without an answer nothing is known yet; the next poll asks again.
            return None
        if gateway is not None:
            self.has_gateway = True
        else:
            self._no_gateway_answer()
        return gateway

    def _no_gateway_answer(self) -> None:
        """mySigen answered without Gateway readings: ask again in an hour."""
        if self.has_gateway is not True and not self.gateway_seen_before:
            self.has_gateway = False
            self._gateway_recheck_at = time.monotonic() + _GATEWAY_RECHECK

    async def _async_update_data(self) -> MySigenData:
        # Stay quiet while the service has asked for fewer requests.
        if self.rate_limit_wait:
            raise UpdateFailed("Waiting after a mySigen rate limit")
        published = self._published
        try:
            status = await self.session.async_override_status()
            gateway = await self._async_gateway()
            # Also with control off, for the peak shaving schedule.
            if time.monotonic() - self._settings_read_at >= _SETTINGS_INTERVAL:
                await self._async_read_settings()
            elif self._grid_changing:
                await self._async_read_grid()
            if (
                (self.has_dc_charger or self.has_ac_charger)
                and time.monotonic() - self._charger_read_at >= _SETTINGS_INTERVAL
            ):
                await self._async_read_charger()
            if (
                self.ac_phases_shown and self.has_ac_charger
                and time.monotonic() - self._ac_output_read_at >= _SETTINGS_INTERVAL
            ):
                await self._async_read_ac_output()
            if self._prices_due:
                await self._async_read_prices()
            if (
                self.session.storm_watch_shown
                and time.monotonic() - self._storm_read_at >= _SETTINGS_INTERVAL
            ):
                await self._async_read_storm_watch()
            if smart_load_read_due(
                allow_control=self.allow_control,
                loads=self.smart_loads,
                watched=self.watched_smart_loads,
                shown=self.shown_smart_load_modes,
                now=time.monotonic(),
                read_at=self._smart_load_read_at,
                interval=_SETTINGS_INTERVAL,
            ):
                await self._async_read_smart_loads()
            if self.modules.modules:
                await self._async_read_module()
            if time.monotonic() >= self._station_reread_at:
                await self._async_recheck_chargers()
        except MySigenAuthError as err:
            raise ConfigEntryAuthFailed(
                f"mySigen refused the stored account ({err})"
            ) from err
        except MySigenPermissionError as err:
            self.permission_denied = True
            raise UpdateFailed(f"mySigen did not allow this read ({err})") from err
        except MySigenRateLimitError as err:
            wait = self.note_rate_limit(err)
            raise UpdateFailed(f"mySigen rate limit, waiting {wait:.0f} s") from err
        except MySigenError as err:
            raise UpdateFailed(f"mySigen read failed: {err}") from err
        if self._published != published and self.data is not None:
            # A command read and published a newer state while this poll was
            # under way. Keep that one; this reading predates it.
            status = self.data.override
        self._limits["streak"] = 0
        self.permission_denied = False
        self.last_success = dt_util.utcnow()
        return MySigenData(status, gateway)
