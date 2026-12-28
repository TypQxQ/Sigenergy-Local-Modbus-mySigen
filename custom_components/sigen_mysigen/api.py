"""Small mySigen client.

Request formats follow solidfox/sigenergy-cloud (MIT License,
https://github.com/solidfox/sigenergy-cloud) and the mySigen app. It signs
in and reads. Every request that changes the plant goes through
`_async_put` and is sent exactly once (see control.py for the rules).

Never log request bodies, response bodies, credentials or tokens.
"""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
import copy
from dataclasses import dataclass, field as dataclass_field, replace
from datetime import date, datetime, timedelta, timezone
import logging
import math
import re
import time
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

REGIONS: dict[str, str] = {
    "eu": "https://api-eu.sigencloud.com/",
    "aus": "https://api-aus.sigencloud.com/",
    "apac": "https://api-apac.sigencloud.com/",
    "us": "https://api-us.sigencloud.com/",
    "cn": "https://api-cn.sigencloud.com/",
}

OVERRIDE_MODES: dict[str, str] = {
    "0": "charging",
    "1": "discharging",
    "2": "hold_battery",
    "3": "self_consumption",
}

# Modes that may be started from Home Assistant. Others are added only
# after each has been verified on hardware.
CONTROL_MODES: tuple[str, ...] = (
    "hold_battery", "charging", "discharging", "self_consumption",
)
# Operating modes that may be chosen from Home Assistant, by the code mySigen
# uses. Remote EMS (7) belongs to the Modbus integration. The owner's custom
# profiles all have code 9 and are told apart by their profile ID.
OPERATING_MODES: dict[str, int] = {
    "sigen_ai": 1,
    "max_self_consumption": 0,
    "time_of_use": 2,
    "fully_fed_to_grid": 5,
}
CUSTOM_PROFILE_MODE = 9
# Every operating mode mySigen reports, by the app's names for them. Only
# OPERATING_MODES can be chosen by these names; the others are shown as they
# are, a custom profile by its own name when mySigen lists it.
OPERATING_MODE_NAMES: dict[str, int] = {
    **OPERATING_MODES,
    "force_charge": 3,
    "vpp": 6,
    "remote_ems": 7,
    "nbi": 8,
    "custom_profile": CUSTOM_PROFILE_MODE,
}
# The highest power of Sigenergy's AC chargers.
MAX_AC_GRID_POWER_KW = 22.0
MAX_PEAK_SHAVING_KW = 100.0
# Modes where a power limit applies.
POWER_MODES: tuple[str, ...] = ("charging", "discharging")
MAX_POWER_LIMIT_KW = 100.0
# What the app sends for "no limit" in the power modes.
_UNLIMITED_POWER = "4294967.295"
# The range the reference client enforces; wider ranges are unverified.
# The mySigen app accepts a custom override of 1 to 1440 minutes (24 hours).
MIN_OVERRIDE_MINUTES = 1
MAX_OVERRIDE_MINUTES = 1440

_TOKEN_PATH = "auth/oauth/token"
_STATION_PATH = "device/owner/station/home"
# The buy and sell prices of one day (`dt`), as the app's price curve shows them.
# Found through tomhollander's SigCompanion (Apache License 2.0,
# https://github.com/tomhollander/SigCompanion).
_PRICES_PATH = "electricity-price/api/price-preview/home/{station_id}"
# The misspelling is the service's own path.
_OVERRIDE_PATH = "device/energy-profile/instant/manunal/{station_id}"
_TOPOLOGY_PATH = "device/devicetreepanel/topology"
_AIO_PATH = "device/aio/by/station"
# One battery module each. Request formats follow sigenergy2mqtt
# (MIT License, https://github.com/seud0nym/sigenergy2mqtt).
_MODULE_STATIC_PATH = "device/sigen/device/static/info"
_MODULE_LIVE_PATH = "device/sigen/device/dynamic/info"
_MODULE_PACK_PATH = "device/device/pack/queryPackMergeInfo"
# mySigen answers the readings read with code 1000 unless the request names
# the app package that sends it; any name is accepted. The add-on names
# itself rather than posing as a Sigenergy app.
_PACKAGE_HEADER = {"sg-pkg": "sigen_mysigen"}
_GATEWAY_PATH = "device/gateway/{station_id}"
_OVERRIDE_WRITE_PATH = "device/energy-profile/instant/manunal"
_MODES_PATH = "device/energy-profile/mode/all/{station_id}"
_MODE_PATH = "device/energy-profile/mode/current/{station_id}"
_MODE_WRITE_PATH = "device/energy-profile/mode"
_EXPORT_PATH = "device/energy-profile/battery/export/limitation/{station_id}"
_EXPORT_WRITE_PATH = "device/energy-profile/battery/export/limitation"
_PEAK_PATH = "device/dischargesetting/peak/shaving/{station_id}"
_PEAK_WRITE_PATH = "device/dischargesetting/peak/shaving"
# The app's Grid Settings > Max Grid Connection Current. Amperes per phase.
_GRID_CURRENT_PATH = "device/energy-profile/parallel/off/grid/{station_id}"
_GRID_CURRENT_WRITE_PATH = "device/energy-profile/parallel/off/grid"
_GRID_STATUS_PATH = "device/gateway/gateway-status"
_GRID_WRITE_PATH = "device/gateway/ongrid-state/update"
# DC charger (step E). Taken from the solidfox clients and read on real
# chargers, battery boost included.
_DC_MODE_PATH = "device/charge/mode/dc"
_DC_SETTING_PATH = "device/dcevse/charge/setting"
# AC charger. The mode answer and its codes were read on two plants with a
# generation 1 Sigen AC charger, each mode set in the app in turn. The write
# is the app's own: the same request and settings object as the DC charger
# (`POST device/charge/mode/ac`), which the app builds in one function for
# both; no AC change has been captured yet.
_AC_MODE_PATH = "device/charge/mode/ac"
_AC_SUPPORT_PATH = "device/charge/mode/support/mode"
_AC_LIVE_PATH = "device/acevse/charge/realtime"
# The AC charger's phases. Found by YpsilonTM's sigenevcloud2mqtt (MIT License,
# https://github.com/YpsilonTM/homeassistant-addons); the rules for a change
# are the ones in the mySigen web app's code.
_AC_OUTPUT_PATH = "device/acevse/more-setting/{station_id}"
_AC_OUTPUT_WRITE_PATH = "device/acevse/more-setting"
_DC_V2X_PATH = "device/station-v2x/select"
# The station's energy profile, which holds who gets surplus solar first. The
# paths, codes and the form of the write follow sigenergy2mqtt (MIT License,
# https://github.com/seud0nym/sigenergy2mqtt). The write replaces the whole
# profile, export and import limits included.
_PROFILE_PATH = "device/energy-profile/setting/{station_id}"
_PROFILE_WRITE_PATH = "device/energy-profile/setting"
_DC_V2X_WRITE_PATH = "device/station-v2x/open-close"
# The levels the mySigen app allows on its charger pages, for the station; it
# limits the battery boost cut-off of both chargers to this range.
_SOC_RANGE_PATH = "device/charge/mode/soc/range"
# Smart loads on the SigenStor's and the Gateway's own ports. Captured from
# the mySigen web app on a real plant while a load was switched off and on.
_SMART_LOAD_LIST_PATH = "third-party-device/tp-device/manage/card/static-info"
_SMART_LOAD_STATE_PATH = "third-party-device/tp-device/manage/card/dynamic-info"
_SMART_LOAD_SWITCH_PATH = "third-party-device/tp-device/smart-loads/control-mode/manual/switch"
# Sets Auto (0) or Manual (1), with the values in the query string. As
# captured from the mySigen web app (aus region): note the "device/" prefix,
# unlike the switch path above. A GET on the same path reads the mode.
_SMART_LOAD_MODE_PATH = "device/tp-device/smart-loads/control-mode"
# Sigen AI settings: vacation mode and the strategy preference. Read from a
# real plant. Both changes were captured from the mySigen web app: vacation
# mode on and off, and each strategy in turn. Each left the other, and the
# operating mode, as it was.
_AI_SETTINGS_PATH = "simulation/strategy/get/aiSettingsInfo"
_AI_SETTINGS_WRITE_PATH = "simulation/strategy/modify/strategyMode"
# Loads Sigen AI is told about in advance, the app's Spike Load. Found by
# hanskusters' home-assistant-sigencloud (MIT License,
# https://github.com/hanskusters/home-assistant-sigencloud); the types and
# limits are the ones in the mySigen web app's code.
_PLANNED_LOADS_PATH = "prediction/aipv/prediction/get/automationLoadRecord/{station_id}"
_PLANNED_LOAD_ADD_PATH = "prediction/aipv/prediction/modify/predictLoad"
_PLANNED_LOAD_REMOVE_PATH = "prediction/aipv/prediction/del/automationLoad"
# Storm Watch's switch and current alerts. Read from a real plant; alert
# fields are from the mySigen web app's code.
_STORM_WATCH_PATH = "device/storm_watch/alert/status/query"
# PV string names set in the app, per inverter. Read from a real plant.
_PV_NAMES_PATH = "device/pvPanel/get/pv-name/{station_id}"
# AC charger, read for diagnostics only. Paths and parameters from the
# mySigen web app's code; no AC charger answer has been seen yet.
AC_CHARGER_DEVICE_TYPE = 6
AC_CHARGER_PROBES: tuple[tuple[str, str], ...] = (
    # A list of the charging mode codes the charger supports.
    ("supported_modes", "device/charge/mode/support/mode"),
    ("generation", "device/acevse/charger/generation"),
    # The two mode models the app reads, depending on the charger.
    ("charge_mode", "device/acevse/charge/mode"),
    ("charge_mode_ac", "device/charge/mode/ac"),
    ("live", "device/acevse/charge/realtime"),
    ("output", _AC_OUTPUT_PATH),
)
# Fields that hold codes and settings, kept as values in the diagnostics.
AC_CHARGER_KEEP = frozenset({
    "chargeMode", "enableFromPack", "cutoffSocFromPack", "enableFromGrid",
    "maxPowerFromGrid", "socLowerLimit", "socUpperLimit", "minKeepChargeTime",
    "maxGridChargePower", "pvEnergyStartPower", "maxPowerFromPack", "deviceType",
    "priority", "allowsDischargePower", "vehicleDischargeCutoffSoc",
    "minimumDischargeCutoffSoc", "maximumDischargeCutoffSoc", "seccRunState",
    "chargingStartMethod", "runningTime", "singleChargingPower",
    "timeRemainingOnCharging", "phaseType", "phaseAutoSwitch", "meterPhase",
    "isSupportThreePhase", "runStatus",
})
_LABEL_KEYS = ("paramKey", "key")
_NUMBER_WITH_UNIT = re.compile(r"(-?\d+(?:\.\d+)?)\s*([A-Za-z]*)")
# Rows of the Gateway answer that become readings. Labels are compared in
# lower case; the value must carry the unit given here.
_PHASES = ("a", "b", "c")
# gridSideInfoList: one row per value.
_GRID_FIELDS: dict[str, tuple[str, str]] = {
    **{f"phase {p} voltage": (f"voltage_{p}", "V") for p in _PHASES},
    **{f"phase {p} current": (f"current_{p}", "A") for p in _PHASES},
    **{
        f"maximum phase {p} voltage in the past minute": (f"voltage_max_{p}", "V")
        for p in _PHASES
    },
    **{
        f"minimum phase {p} voltage in the past minute": (f"voltage_min_{p}", "V")
        for p in _PHASES
    },
}
# generatorRealTimeInfoVOList: one row per quantity, one column per phase.
_GENERATOR_PHASE_ROWS: dict[str, tuple[str, str]] = {
    "voltage": ("generator_voltage", "V"),
    "current": ("generator_current", "A"),
    "active power": ("generator_power", "kW"),
}
# generatorSideInfoList: one row per value.
_GENERATOR_FIELDS: dict[str, tuple[str, str]] = {
    "active power": ("generator_power", "kW"),
    "voltage frequency": ("generator_frequency", "Hz"),
}
_GENERATOR_CONTACTOR = "generator side contactor status"
_PHASE_SEQUENCE = "voltage phase sequence"
_MEASUREMENT = re.compile(r"-?[\d.,]+\s*[A-Za-z%°/]{0,6}")
_CLIENT_ID = "sigen"
_CLIENT_SECRET = "sigen"
# The app's client credentials, sent as a Basic Authorization header.
_CLIENT_AUTH = "Basic " + base64.b64encode(
    f"{_CLIENT_ID}:{_CLIENT_SECRET}".encode()
).decode()
_PASSWORD_KEY = b"sigensigensigenp"
_REQUEST_TIMEOUT = 20
_TOKEN_MARGIN = 60
# mySigen dropped the session: 401, or 424 with code 1 "user credentials
# expired", as psi70y's Sig-Smart-Port-Control (MIT) found.
_SIGNED_OUT = (401, 424)
# Token answers about the emailed code, as diarmaidlindsay/sigenwatch (MIT)
# saw them in December 2026.
_CODE_REQUIRED = ("2001", "11005")
_CODE_EXPIRED = ("2002", "2003", "2004")
_CODE_RATE_LIMITED = "2005"
# After signing in again because the session was dropped, wait this long before
# doing it once more, then twice as long each time, so that repeated sign-ins
# can't lock the account. An hour without a drop starts over.
_SIGN_IN_WAIT = 60.0
_SIGN_IN_WAIT_MAX = 600.0
_SIGN_IN_CALM = 3600.0
_SUCCESS_CODES = (0, "0", None)
_RATE_LIMIT_CODES = (429, "429")


class MySigenError(Exception):
    """Base error for mySigen requests."""


class MySigenAuthError(MySigenError):
    """The service answered and refused these credentials."""

    def __init__(self, message: str = "", code: str | None = None) -> None:
        super().__init__(message)
        # mySigen's own code for the refusal, where it gave one.
        self.code = code


class MySigenCodeRequired(MySigenAuthError):
    """The password was right; mySigen wants the code it emailed."""

    def __init__(self, challenge_id: str, lifetime: float = 0.0) -> None:
        super().__init__("mySigen asks for an emailed code")
        # Part of the sign-in, so not in the message.
        self.challenge_id = challenge_id
        self.expires_at = time.monotonic() + lifetime


class MySigenCodeError(MySigenAuthError):
    """The emailed code was refused."""

    def __init__(self, message: str, *, expired: bool) -> None:
        super().__init__(message)
        # True when only a new sign-in, with a new code, can help.
        self.expired = expired


class _SessionDropped(MySigenAuthError):
    """mySigen answered a request as signed out."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class MySigenPermissionError(MySigenError):
    """The account is signed in but may not make this request."""


class MySigenRejectedError(MySigenError):
    """The service answered a change with an error; nothing was changed."""


class MySigenUnknownOutcome(MySigenError):
    """A change was sent and no usable answer came back."""


class _ResendBlocked(Exception):
    """Raised inside aiohttp when it is about to send a change again."""


def single_send_trace_config() -> aiohttp.TraceConfig:
    """Return a hook that lets a request use one connection attempt only.

    aiohttp repeats PUT requests once by itself when the connection drops,
    because PUT counts as safe to repeat. A timed override is not: a repeat
    could restart its duration. Every attempt first takes a connection, so
    refusing the second one stops the repeat before anything is sent.
    """

    async def on_connection(_session: Any, context: Any, _params: Any) -> None:
        counter = context.trace_request_ctx
        if isinstance(counter, dict):
            counter["attempts"] = counter.get("attempts", 0) + 1
            if counter["attempts"] > 1:
                raise _ResendBlocked

    config = aiohttp.TraceConfig()
    config.on_connection_create_start.append(on_connection)
    config.on_connection_reuseconn.append(on_connection)
    return config


class MySigenConnectionError(MySigenError):
    """The service could not be reached or gave an unusable answer."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class MySigenRateLimitError(MySigenError):
    """The service asked for fewer requests."""

    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__("rate limited")
        self.retry_after = retry_after


@dataclass(frozen=True)
class OverrideStatus:
    """The temporary battery override (Instant Manual Control)."""

    enabled: bool
    mode: str | None
    ends_at: datetime | None
    # False when mySigen did not state on or off in a recognisable way.
    # Such an answer is shown as off but is not proof that nothing runs.
    explicit: bool = True


@dataclass(frozen=True)
class GatewayReadings:
    """What the Gateway reports. A missing key means no reading."""

    values: dict[str, float]
    texts: dict[str, str]


def parse_measurement(text: Any, unit: str) -> float | None:
    """Read "231.40 V" as 231.4. Anything unexpected is no reading."""
    if not isinstance(text, str):
        return None
    match = _NUMBER_WITH_UNIT.fullmatch(text.strip())
    # A different unit (kV, mA) is refused instead of guessed at.
    if match is None or match.group(2).lower() != unit.lower():
        return None
    return float(match.group(1))


def _rows(data: dict[str, Any], name: str, label_key: str) -> list[tuple[str, dict]]:
    """Return (lower-case label, row) for the well-formed rows of one list."""
    rows = data.get(name)
    if not isinstance(rows, list):
        return []
    return [
        (str(row.get(label_key) or "").strip().lower(), row)
        for row in rows
        if isinstance(row, dict)
    ]


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def parse_gateway(data: Any) -> GatewayReadings | None:
    """Pick the readings the add-on uses out of the Gateway answer.

    Returns None when the answer has no grid-side voltage or current, which
    is how a system without a Gateway shows.
    """
    if not isinstance(data, dict):
        return None
    values: dict[str, float] = {}
    texts: dict[str, str] = {}

    def take(row_value: Any, key: str, unit: str) -> None:
        reading = parse_measurement(row_value, unit)
        if reading is not None:
            values[key] = reading

    for label, row in _rows(data, "gridSideInfoList", "paramKey"):
        if label in _GRID_FIELDS:
            take(row.get("paramValue"), *_GRID_FIELDS[label])
    if not values:
        return None

    for label, row in _rows(data, "newGridSideInfoList", "paramKey"):
        if label == _PHASE_SEQUENCE and (text := _text(row.get("paramValue"))):
            texts["phase_sequence"] = text
    for label, row in _rows(data, "generatorRealTimeInfoVOList", "key"):
        if label in _GENERATOR_PHASE_ROWS:
            key, unit = _GENERATOR_PHASE_ROWS[label]
            for phase in _PHASES:
                take(row.get(f"phase{phase.upper()}"), f"{key}_{phase}", unit)
    for label, row in _rows(data, "generatorSideInfoList", "paramKey"):
        if label in _GENERATOR_FIELDS:
            take(row.get("paramValue"), *_GENERATOR_FIELDS[label])
        elif label == _GENERATOR_CONTACTOR and (text := _text(row.get("paramValue"))):
            texts["generator_contactor"] = text.lower().replace(" ", "_")
    if firmware := _text(data.get("softVersion")):
        texts["firmware"] = firmware
    if model := _text(data.get("deviceModel")):
        texts["model"] = model
    return GatewayReadings(values, texts)


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_available_modes(data: Any) -> frozenset[int]:
    rows = data.get("defaultWorkingModes") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return frozenset()
    return frozenset(
        code for row in rows
        if isinstance(row, dict) and (code := _int_or_none(row.get("value"))) is not None
    )


def parse_custom_profiles(data: Any) -> dict[str, int]:
    """The owner's custom profiles from the app: name -> profile ID.

    A name used twice, or one that means something else in the operating mode
    dropdown, gets its ID added, so every profile can be told apart.
    """
    rows = data.get("energyProfileItems") if isinstance(data, dict) else None
    found = [
        (name, profile_id) for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict) and (name := _text(row.get("name"))) is not None
        and (profile_id := _int_or_none(row.get("profileId"))) is not None and profile_id >= 0
    ]
    names = [name for name, _profile_id in found]
    taken = {*OPERATING_MODE_NAMES, "unknown", "unavailable"}
    profiles: dict[str, int] = {}
    for name, profile_id in found:
        label = name
        if name in taken or names.count(name) > 1:
            # Also different from every name as given, and from earlier labels.
            while label in taken or label in names or label in profiles:
                label = f"{label} ({profile_id})"
        profiles[label] = profile_id
    return profiles


@dataclass(frozen=True)
class ModeChoices:
    """What the plant can be set to: the app's modes and the custom profiles."""

    codes: frozenset[int]
    profiles: dict[str, int]


@dataclass(frozen=True)
class CurrentMode:
    """The operating mode in use, and which custom profile when it is one."""

    code: int
    profile_id: int | None = None


def parse_current_mode(data: Any) -> CurrentMode | None:
    code = _int_or_none(data.get("currentMode")) if isinstance(data, dict) else None
    if code is None:
        return None
    return CurrentMode(
        code,
        _int_or_none(data.get("currentProfileId")) if code == CUSTOM_PROFILE_MODE else None,
    )


@dataclass(frozen=True)
class BatteryExport:
    """Whether the battery may export to the grid.

    mySigen stores a *limitation*: true means the battery is blocked from
    exporting. The add-on shows the opposite, "allowed", so the values are
    read and written through `allowed` and never used the other way round.
    """

    # The owner's limitation, as mySigen stores it.
    limited: bool
    # The limitation that applies now; an installer setting can override.
    limited_in_effect: bool | None
    # Sent back unchanged with every change.
    installer: Any = None

    @property
    def allowed(self) -> bool:
        return not self.limited

    @property
    def allowed_in_effect(self) -> bool | None:
        return None if self.limited_in_effect is None else not self.limited_in_effect


def parse_battery_export(data: Any) -> BatteryExport | None:
    if not isinstance(data, dict):
        return None
    effective = data.get("currentEnable")
    owner = data.get("ownerSetEnable")
    if owner is None and isinstance(effective, bool):
        # The owner never set a limitation, so there is none of theirs.
        owner = False
    if not isinstance(owner, bool):
        return None
    return BatteryExport(
        limited=owner,
        limited_in_effect=effective if isinstance(effective, bool) else None,
        installer=data.get("installerSetEnable"),
    )


@dataclass(frozen=True)
class PeakShaving:
    """The peak shaving schedule as mySigen returns it.

    Changes are made to a copy of the whole answer, so fields the add-on does
    not know about are written back unchanged.
    """

    raw: dict[str, Any]

    @property
    def enabled(self) -> bool | None:
        mode = _int_or_none(self.raw.get("controlMode"))
        return None if mode not in (0, 1) else mode == 1

    @property
    def slots(self) -> list[dict[str, Any]]:
        rows = self.raw.get("settingList")
        return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []

    @property
    def single_limit(self) -> float | None:
        """The limit when the schedule has exactly one time slot."""
        if len(self.slots) != 1:
            return None
        return _float_or_none(self.slots[0].get("peakPower"))

    @property
    def single_limit_problem(self) -> str | None:
        """Why there is no single limit to show, or None when there is one."""
        if not self.slots:
            return "no_time_slot"
        if len(self.slots) > 1:
            return "several_time_slots"
        return "limit_not_reported" if self.single_limit is None else None

    @property
    def reserved_soc(self) -> float | None:
        """The battery level kept for peak shaving, in %, as the app shows it."""
        return _float_or_none(self.raw.get("shavingSOC"))

    def slot_summaries(self) -> list[dict[str, Any]]:
        """Each time slot as the app shows it: days, start, end and limit.

        Days are mySigen's own numbers as listed in the slot ("1,2,...,7").
        """
        summaries = []
        for row in self.slots:
            days = [
                day for part in str(row.get("whichDay") or "").split(",")
                if (day := _int_or_none(part)) is not None
            ]
            start, end = row.get("startTime"), row.get("endTime")
            summaries.append({
                "days": days,
                "start": start if isinstance(start, str) else None,
                "end": end if isinstance(end, str) else None,
                "limit_kw": _float_or_none(row.get("peakPower")),
            })
        return summaries

    def with_enabled(self, enabled: bool) -> dict[str, Any]:
        return {**self.raw, "controlMode": 1 if enabled else 0}

    def with_reserved_soc(self, level: int) -> dict[str, Any]:
        return {**self.raw, "shavingSOC": float(level)}

    def with_limit(self, limit_kw: float) -> dict[str, Any]:
        rows = list(self.raw["settingList"])
        index = next(i for i, row in enumerate(rows) if isinstance(row, dict))
        rows[index] = {**rows[index], "peakPower": round(float(limit_kw), 1)}
        return {**self.raw, "settingList": rows}


# The app's owner value for "no owner limit": follow the installer's.
_NO_OWNER_LIMIT = 2147483.647


_UNREADABLE = object()


def _amperes(value: Any) -> Any:
    """Read "25.0" or 25 as amperes.

    Empty and the app's "no limit" value are None. Anything else that is not
    a positive number is _UNREADABLE, so an odd answer is never taken as
    "no limit".
    """
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return _UNREADABLE
    try:
        amps = float(value)
    except (TypeError, ValueError):
        return _UNREADABLE
    if amps != amps or amps <= 0:
        return _UNREADABLE
    return None if amps >= _NO_OWNER_LIMIT - 1 else amps


@dataclass(frozen=True)
class GridCurrentLimit:
    """The most current the plant may draw from the grid, per phase.

    The installer sets a ceiling; the owner may set a lower limit. The
    effective value is the one in use.
    """

    enabled: bool | None
    effective: float | None
    owner: float | None
    installer: float | None


_GRID_CURRENT_KEYS = (
    "enable", "currentLimitation", "ownerSetLimitation", "installerSetLimitation",
)


def parse_grid_current_limit(data: Any) -> GridCurrentLimit | None:
    """Read a complete answer; anything else is None, so nothing is sent.

    Every field must be there: a missing installer limit must not pass for
    "no ceiling". A plant without a limit answers with empty values and
    enable false; that is a real answer: no limit.
    """
    if not isinstance(data, dict) or not all(key in data for key in _GRID_CURRENT_KEYS):
        return None
    enabled = data["enable"]
    values = [_amperes(data[key]) for key in _GRID_CURRENT_KEYS[1:]]
    if not isinstance(enabled, bool) or _UNREADABLE in values:
        return None
    effective, owner, installer = values
    return GridCurrentLimit(
        enabled=enabled, effective=effective, owner=owner, installer=installer,
    )


def parse_peak_shaving(data: Any) -> PeakShaving | None:
    if not isinstance(data, dict):
        return None
    schedule = PeakShaving(dict(data))
    return schedule if schedule.enabled is not None else None


# DC charger chargeMode codes as solidfox's integration observed them.
DC_CHARGE_MODES = {"fast_charging": 0, "solar_surplus": 1, "bidirectional": 2}
# The levels the mySigen app assumes when mySigen leaves an end out.
DEFAULT_LEVEL_RANGE = (0, 100)
DEFAULT_FLOOR_RANGE = (20, 100)


def _level_range(low: Any, high: Any, default: tuple[int, int]) -> tuple[int, int]:
    """A range of vehicle charge levels; a missing or odd end takes the default."""
    low_value = _int_or_none(low)
    high_value = _int_or_none(high)
    low_value = default[0] if low_value is None else low_value
    high_value = default[1] if high_value is None else high_value
    if not 0 <= low_value < high_value <= 100:
        return default
    return low_value, high_value


def _flag(value: Any) -> bool | None:
    """A switch mySigen gives as true/false or 1/0; None for anything else."""
    if isinstance(value, bool):
        return value
    return {0: False, 1: True}.get(_int_or_none(value))


@dataclass(frozen=True)
class _ChargerSettings:
    """The charging settings object the app shares between the AC and DC charger.

    `device/charge/mode/ac` and `device/charge/mode/dc` answer, and take, the
    same object; the mySigen app reads and writes both in one function. The
    app ignores the object's `socLowerLimit` and `socUpperLimit`: it limits
    the battery boost cut-off to `device/charge/mode/soc/range` instead.
    """

    raw: dict[str, Any]

    @property
    def boost(self) -> bool | None:
        """Battery boost: the home battery helps charge the car."""
        return _flag(self.raw.get("enableFromPack"))

    @property
    def boost_cutoff(self) -> int | None:
        """The home battery level at which battery boost stops."""
        value = self.raw.get("cutoffSocFromPack")
        if isinstance(value, bool):
            return None
        try:
            level = round(float(value))
        except (TypeError, ValueError):
            return None
        return level if 0 <= level <= 100 else None

    def _as_given(self, name: str, value: bool) -> bool | int:
        """A switch in the form mySigen gave it: true/false or 1/0."""
        given = self.raw.get(name)
        return int(value) if isinstance(given, int) and not isinstance(given, bool) else value

    def _set_boost(
        self, body: dict[str, Any], boost: bool | None, boost_cutoff: int | None
    ) -> None:
        if boost is not None:
            body["enableFromPack"] = self._as_given("enableFromPack", boost)
        if boost_cutoff is not None:
            body["cutoffSocFromPack"] = float(boost_cutoff)


# Fields the app sends back with a mode change; written as they were read.
_DC_MODE_FIELDS = (
    "enableFromPack", "cutoffSocFromPack", "allowsDischargePower", "vehicleDischargeCutoffSoc",
)


@dataclass(frozen=True)
class DcChargeMode(_ChargerSettings):
    """The DC charger's mode, battery boost and V2X settings."""

    @property
    def mode(self) -> str | None:
        code = _int_or_none(self.raw.get("chargeMode"))
        return next((name for name, value in DC_CHARGE_MODES.items() if value == code), None)

    @property
    def discharge_floor(self) -> int | None:
        """The car stops supplying power at this charge level."""
        return _int_or_none(self.raw.get("vehicleDischargeCutoffSoc"))

    @property
    def floor_range(self) -> tuple[int, int]:
        """The levels the V2X floor may take, as the charger reports them.

        A missing end is 20 or 100 %, as the mySigen app reads it.
        """
        return _level_range(
            self.raw.get("minimumDischargeCutoffSoc"),
            self.raw.get("maximumDischargeCutoffSoc"),
            DEFAULT_FLOOR_RANGE,
        )

    def body(
        self,
        mode: str | None = None,
        discharge_floor: int | None = None,
        boost: bool | None = None,
        boost_cutoff: int | None = None,
    ) -> dict[str, Any]:
        """A change: the mode code plus the read fields, one of them changed."""
        body: dict[str, Any] = {
            key: self.raw[key] for key in _DC_MODE_FIELDS if self.raw.get(key) is not None
        }
        if discharge_floor is not None:
            body["vehicleDischargeCutoffSoc"] = int(discharge_floor)
        self._set_boost(body, boost, boost_cutoff)
        body["chargeMode"] = DC_CHARGE_MODES[mode] if mode else self.raw["chargeMode"]
        return body


def parse_dc_charge_mode(data: Any) -> DcChargeMode | None:
    if not isinstance(data, dict) or _int_or_none(data.get("chargeMode")) is None:
        return None
    return DcChargeMode(dict(data))


# Who gets surplus solar first -> its device code in the energy profile.
SOLAR_PRIORITIES = {"dc_charger": 5, "battery": 4}


@dataclass(frozen=True)
class SolarPriority:
    """The energy profile, of which only the surplus solar order is used.

    `raw` is the whole profile, because a change has to send all of it back.
    """

    raw: dict[str, Any] = dataclass_field(repr=False)

    @property
    def entries(self) -> list[dict[str, Any]]:
        """The Sigenergy devices sharing surplus solar, first served first."""
        entries = [
            entry for entry in self.raw["pvPriority"]
            if isinstance(entry, dict) and _int_or_none(entry.get("loadsType")) == 1
            and _int_or_none(entry.get("sgDeviceType")) is not None
            and _float_or_none(entry.get("priority")) is not None
        ]
        return sorted(entries, key=lambda entry: -float(entry["priority"]))

    @property
    def order(self) -> list[int]:
        """The device codes, first served first."""
        return [int(entry["sgDeviceType"]) for entry in self.entries]

    @property
    def _others(self) -> list[Any]:
        """The entries that are not shown here, such as smart loads."""
        own = self.entries
        return [entry for entry in self.raw["pvPriority"] if entry not in own]

    @property
    def first(self) -> str | None:
        """Which of the DC charger and the battery comes before the other.

        None unless the order holds each of them once, every Sigenergy device
        in it could be read and no two share a place: a change sends them all
        with a place each.
        """
        if any(
            isinstance(entry, dict) and _int_or_none(entry.get("loadsType")) == 1
            for entry in self._others
        ):
            return None
        order = self.order
        if len({float(entry["priority"]) for entry in self.entries}) != len(order):
            return None
        if any(order.count(code) != 1 for code in SOLAR_PRIORITIES.values()):
            return None
        return min(SOLAR_PRIORITIES, key=lambda name: order.index(SOLAR_PRIORITIES[name]))

    def body(self, first: str) -> dict[str, Any]:
        """The whole profile with the charger and battery in the asked order.

        Only those two trade places. The rest goes back as read, in the form
        the app sends: without the other loads' entries, which mySigen keeps,
        and without a preheating mode.
        """
        entries = self.entries
        # The numbers stay as read: they also place the entries left out here.
        places = [entry["priority"] for entry in entries]
        if self.first != first:
            one, two = (self.order.index(code) for code in SOLAR_PRIORITIES.values())
            entries[one], entries[two] = entries[two], entries[one]
        body = copy.deepcopy(self.raw)
        body.pop("isIndustry", None)
        body["pvPriority"] = [
            {
                "loadsType": 1,
                "sgDeviceType": int(entry["sgDeviceType"]),
                "smartLoadsPath": entry.get("smartLoadsPath"),
                "priority": place,
            }
            for entry, place in zip(entries, places, strict=True)
        ]
        if isinstance(body.get("packPreheatingInfoVO"), dict):
            body["packPreheatingInfoVO"]["preheatingMode"] = None
        return body

    def _around_the_two(self) -> tuple[Any, ...]:
        """The list without which of the charger and battery holds which place."""
        two = set(SOLAR_PRIORITIES.values())
        paths = {int(e["sgDeviceType"]): e.get("smartLoadsPath") for e in self.entries}
        return [None if code in two else code for code in self.order], paths, self._others

    def also_changed(self, before: SolarPriority) -> list[str]:
        """Names of the profile's other settings that differ from `before`."""
        names = (self.raw.keys() | before.raw.keys()) - {"pvPriority"}
        changed = sorted(name for name in names if self.raw.get(name) != before.raw.get(name))
        if self._around_the_two() != before._around_the_two():
            changed.append("pvPriority")
        return changed


def parse_solar_priority(data: Any) -> SolarPriority | None:
    if not isinstance(data, dict) or not isinstance(data.get("pvPriority"), list):
        return None
    return SolarPriority(dict(data))


@dataclass(frozen=True)
class DcChargeSetting:
    """Charging power allowed and the vehicle level charging stops at."""

    allowed_power: float
    stop_level: int


def parse_dc_charge_setting(data: Any) -> DcChargeSetting | None:
    if not isinstance(data, dict):
        return None
    level = _int_or_none(data.get("vehicleChargingCutoffSoc"))
    try:
        power = float(data.get("allowedChargePower"))
    except (TypeError, ValueError):
        return None
    if level is None or isinstance(data.get("allowedChargePower"), bool):
        return None
    return DcChargeSetting(allowed_power=power, stop_level=level)


def parse_v2x_enabled(data: Any) -> bool | None:
    """Whether the car may supply power (V2X)."""
    value = data.get("dischargeEnable") if isinstance(data, dict) else None
    if isinstance(value, bool):
        return value
    return {0: False, 1: True}.get(_int_or_none(value))


# AC charging modes by the code in `device/charge/mode/ac`, the same on both
# plants read: Fast charging, PV surplus charging, Sigen AI.
AC_CHARGE_MODES = {"fast_charging": 0, "solar_surplus": 1, "sigen_ai": 2}
# The fields of the app's charging settings object, sent back with a change.
_AC_MODE_FIELDS = (
    "chargeMode", "enableFromPack", "maxPowerFromGrid", "cutoffSocFromPack",
    "socLowerLimit", "socUpperLimit", "enableFromGrid", "elecUsePriority",
    "allowsDischargePower", "vehicleDischargeCutoffSoc",
    "minimumDischargeCutoffSoc", "maximumDischargeCutoffSoc",
)


@dataclass(frozen=True)
class AcChargeMode(_ChargerSettings):
    """The AC charger's mode, battery boost and grid charging settings.

    From `device/charge/mode/ac`. Grid charging was mapped by psi70y's
    Sig-Smart-Port-Control (MIT) on an EVAC 22: switching it on is ignored
    without a power above 0 in the same request, and off sets the power to 0.
    """

    @property
    def mode(self) -> str | None:
        code = _int_or_none(self.raw.get("chargeMode"))
        return next((name for name, value in AC_CHARGE_MODES.items() if value == code), None)

    @property
    def grid_charging(self) -> bool | None:
        """Whether the car may be charged from the grid."""
        return _flag(self.raw.get("enableFromGrid"))

    @property
    def grid_power(self) -> float | None:
        """The most grid power for the car, in kW; None while there is none."""
        power = _float_or_none(self.raw.get("maxPowerFromGrid"))
        return power if power is not None and 0 < power < float("inf") else None

    def body(
        self,
        mode: str | None = None,
        boost: bool | None = None,
        boost_cutoff: int | None = None,
        grid_power: float | None = None,
    ) -> dict[str, Any]:
        """A change: the settings as read, one of them changed.

        `grid_power` in kW also switches grid charging on; 0 switches it off.
        """
        body = {key: self.raw[key] for key in _AC_MODE_FIELDS if key in self.raw}
        if grid_power is not None:
            body["enableFromGrid"] = self._as_given("enableFromGrid", grid_power > 0)
            body["maxPowerFromGrid"] = round(float(grid_power), 1)
        if mode is not None:
            body["chargeMode"] = AC_CHARGE_MODES[mode]
        self._set_boost(body, boost, boost_cutoff)
        return body


def parse_ac_charge_mode(data: Any) -> AcChargeMode | None:
    if not isinstance(data, dict) or _int_or_none(data.get("chargeMode")) is None:
        return None
    return AcChargeMode(dict(data))


def parse_ac_supported_modes(data: Any) -> frozenset[int]:
    """The mode codes the AC charger offers; empty when not a list of codes."""
    if not isinstance(data, list):
        return frozenset()
    return frozenset(
        code for item in data
        if (code := _int_or_none(item)) is not None and code in AC_CHARGE_MODES.values()
    )


def parse_ac_session_energy(data: Any) -> float | None:
    """Energy of the current or last charging session, in kWh.

    mySigen calls it `singleChargingPower`, but on both plants read it rose
    with the energy charged and kept its value after the session ended.
    Both plants gave it at the top level; the app also reads a copy inside
    `acChargeRealTimeVO`, used when the top level has none.
    """
    if not isinstance(data, dict):
        return None
    nested = data.get("acChargeRealTimeVO")
    for source in (data, nested if isinstance(nested, dict) else {}):
        value = source.get("singleChargingPower")
        if isinstance(value, bool):
            continue
        try:
            energy = float(value)
        except (TypeError, ValueError):
            continue
        if energy >= 0:
            return energy
    return None


# How many phases the AC charger charges with. "auto" switches by itself.
AC_PHASES = ("one_phase", "three_phases", "auto")
_ONE_PHASE, _THREE_PHASES = 0, 1
# The charger's run status while a car is charging.
_AC_CHARGING = 3


@dataclass(frozen=True)
class AcOutput:
    """The phases the AC charger uses, from `device/acevse/more-setting`.

    As in the app, switching by itself only counts together with three phases.
    """

    raw: dict[str, Any]

    @property
    def phase_type(self) -> int | None:
        return _int_or_none(self.raw.get("phaseType"))

    @property
    def auto_switch(self) -> bool | None:
        """Whether switching by itself is on; None when it isn't offered."""
        return _flag(self.raw.get("phaseAutoSwitch"))

    @property
    def phases(self) -> str | None:
        if self.phase_type == _ONE_PHASE:
            return "one_phase"
        if self.phase_type == _THREE_PHASES:
            return "auto" if self.auto_switch else "three_phases"
        return None

    @property
    def offered(self) -> list[str]:
        """What the charger can be set to."""
        if _flag(self.raw.get("isSupportThreePhase")) is False:
            return ["one_phase"]
        return list(AC_PHASES if self.auto_switch is not None else AC_PHASES[:2])

    @property
    def charging(self) -> bool | None:
        """Whether a car is charging; None when the charger doesn't say."""
        status = _int_or_none(self.raw.get("runStatus"))
        return None if status is None else status == _AC_CHARGING

    @property
    def meter_phase_known(self) -> bool:
        """The app asks for the metered phase before one phase can be chosen."""
        return _int_or_none(self.raw.get("meterPhase")) is not None

    def changes(self, phases: str) -> dict[str, int]:
        """The fields that differ from what is asked for."""
        wanted_type = _ONE_PHASE if phases == "one_phase" else _THREE_PHASES
        changes = {}
        if self.phase_type != wanted_type:
            changes["outputMode"] = wanted_type
        if self.auto_switch is not None and self.auto_switch != (phases == "auto"):
            changes["phaseAutoSwitch"] = int(phases == "auto")
        return changes


def parse_ac_output(data: Any) -> AcOutput | None:
    if not isinstance(data, dict) or _int_or_none(data.get("phaseType")) is None:
        return None
    return AcOutput(dict(data))


def parse_soc_range(data: Any) -> tuple[int, int] | None:
    """The charge levels the charge limit may take.

    A missing end is 0 or 100 %, as the mySigen app reads it; some plants
    leave both out. None only for an answer that is not a range at all.
    """
    if not isinstance(data, dict):
        return None
    return _level_range(data.get("socLowerLimit"), data.get("socUpperLimit"), DEFAULT_LEVEL_RANGE)


# The device list's type for a smart load. Loads on the SigenStor's and the
# Gateway's own ports have it, and so does a device of another make paired
# with mySigen, such as a Shelly relay.
SMART_LOAD_TYPE = 11
# Device tree types of the Sigen devices whose ports the add-on switches.
SMART_LOAD_HOSTS = {2: "sigenstor", 8: "gateway"}
# A load that is its own device: mySigen gives the device's serial number (the
# MAC address of a Shelly) where a port load has its host's.
SMART_LOAD_THIRD_PARTY = "third_party"
# Inverter, battery module, DC charger and AC charger: Sigen devices whose
# loads, if any, are left out, as nobody has shown how those work.
_OTHER_SIGEN_DEVICE_TYPES = frozenset({3, 4, 5, 6})
# The mySigen app shows the on/off switch only in this operation mode.
SMART_LOAD_MANUAL = 1
# mySigen decides when the load runs.
SMART_LOAD_AUTO = 0


@dataclass(frozen=True)
class SmartLoad:
    """A smart load on a Sigen port or on its own, as mySigen lists it."""

    load_id: int
    # The number mySigen switches it by; unique within the plant.
    path: int
    name: str
    # "sigenstor" or "gateway": the device the port belongs to. "third_party"
    # for a paired device of another make, which has no port.
    host: str

    @property
    def port(self) -> int | None:
        """The port on the SigenStor or Gateway."""
        return None if self.host == SMART_LOAD_THIRD_PARTY else self.path


@dataclass(frozen=True)
class SmartLoadState:
    """Whether a smart load is switched on, and how mySigen controls it."""

    on: bool | None
    operation_mode: int | None

    @property
    def manual(self) -> bool:
        return self.operation_mode == SMART_LOAD_MANUAL


# The control modes mySigen reports for a smart load, by code. Any other code
# (for example a load Sigen AI runs) has no name: it is shown as unknown,
# with the raw code in the attributes, and never switched to or from.
SMART_LOAD_MODE_NAMES: dict[int, str] = {SMART_LOAD_AUTO: "auto", SMART_LOAD_MANUAL: "manual"}


def smart_load_mode_name(code: int | None) -> str | None:
    """The mode's name, or None for a code with no name."""
    return SMART_LOAD_MODE_NAMES.get(code) if code is not None else None


def smart_load_mode_attributes(load: SmartLoad, state: SmartLoadState) -> dict[str, Any]:
    """What the mode sensor shows beside the mode itself."""
    return {
        "port": load.port,
        "attached_to": load.host,
        "switched_on": state.on,
        "mode_code": state.operation_mode,
    }


def smart_load_unique_keys(loads: tuple[SmartLoad, ...]) -> set[str]:
    """The unique ID endings of every entity the listed loads get.

    Setup removes smart load entities whose load mySigen no longer lists, by
    their shared "smart_load_" prefix, so every kind must be named here.
    """
    return {
        key
        for load in loads
        for key in (
            f"smart_load_{load.load_id}",
            f"smart_load_mode_{load.load_id}",
            f"smart_load_mode_select_{load.load_id}",
        )
    }


def smart_load_read_due(
    *,
    allow_control: bool,
    loads: tuple[SmartLoad, ...],
    watched: set[int],
    shown: set[str],
    now: float,
    read_at: float,
    interval: float,
) -> bool:
    """Whether this poll reads the smart loads' states.

    At every poll while control is on and a switch is enabled (`watched`),
    so a switch shows changes made in the app quickly. Every `interval`
    seconds while only a mode sensor is enabled (`shown`). Not at all while
    neither is, so nobody pays for a read they don't see.
    """
    if not loads:
        return False
    if allow_control and watched:
        return True
    if not shown:
        return False
    return now - read_at >= interval


@dataclass(frozen=True)
class PricePoint:
    """The prices per kWh from one time on; None where mySigen gives none."""

    # The plant's local time, without a time zone, as mySigen gives it.
    start: datetime
    buy: float | None
    sell: float | None


@dataclass(frozen=True)
class DayPrices:
    """The prices mySigen lists for one day, in time order."""

    day: date
    points: tuple[PricePoint, ...]

    def at(self, now: datetime) -> PricePoint | None:
        """The prices that apply at a local time without a time zone."""
        if now.date() != self.day:
            return None
        return next((point for point in reversed(self.points) if point.start <= now), None)

    @property
    def listed_until(self) -> datetime:
        """Until when the last price applies.

        In a list with even steps of an hour at most, a price lasts one step
        (seen: every 5 minutes, 00:00 to 23:55). Any other list only names
        the times the price changes, so its last price lasts the day out.
        """
        end = datetime.combine(self.day, datetime.min.time()) + timedelta(days=1)
        starts = [point.start for point in self.points]
        steps = {later - earlier for earlier, later in zip(starts, starts[1:])}
        if len(starts) < 3 or len(steps) != 1:
            return end
        step = steps.pop()
        return min(end, starts[-1] + step) if step <= timedelta(hours=1) else end


def parse_day_prices(data: Any, day: date) -> DayPrices | None:
    """The day's prices; None when the answer has no readable price list."""
    rows = data.get("pricePoints") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return None
    points: dict[datetime, PricePoint] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            start = datetime.fromisoformat(str(row.get("localTime")))
        except ValueError:
            continue
        start = start.replace(tzinfo=None)
        if start.date() != day:
            continue
        # Kept also without a price: the one before it must not fill in.
        points[start] = PricePoint(
            start, _price(row.get("buyPrice")), _price(row.get("sellPrice"))
        )
    if rows and not points:
        return None
    return DayPrices(day, tuple(points[start] for start in sorted(points)))


def _price(value: Any) -> float | None:
    """A price, which may be negative; the app takes it as a number or a text."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        price = float(value)
    except ValueError:
        return None
    return price if math.isfinite(price) else None


def prices_read_due(
    prices: DayPrices | None, *, now: datetime, since_read: float,
    interval: float, shortest: float,
) -> bool:
    """Whether the price list should be read again.

    Every `interval` seconds, and at once on a new day. When the list has
    run out before the day has, every `shortest` seconds instead.
    """
    if since_read >= interval:
        return True
    if prices is None:
        return False
    if now.date() != prices.day:
        return True
    return bool(prices.points) and now >= prices.listed_until and since_read >= shortest


def read_retry_wait(failures: int, *, start: float, longest: float) -> float:
    """How long to wait after this many failed reads in a row.

    `start` after the first, then twice as long each time, up to `longest`:
    a passing fault clears soon and a lasting one is not asked about often.
    """
    # The exponent is capped so a long outage cannot overflow.
    return min(longest, start * 2 ** min(max(failures, 1) - 1, 16))


def parse_device_kinds(data: Any) -> dict[str, int]:
    """Serial number -> device type, for every node of the device tree."""
    kinds: dict[str, int] = {}
    pending = [data]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        kind, serial = _device_type(node), _node_serial(node)
        if kind is not None and serial:
            kinds.setdefault(serial, kind)
        if node.get("nodeList") is not None:
            pending.append(node["nodeList"])
    return kinds


def parse_smart_loads(data: Any, kinds: dict[str, int]) -> tuple[SmartLoad, ...]:
    """The switchable smart loads, by the number mySigen switches them by.

    A load counts only when mySigen marks it controllable. It hangs on a
    SigenStor or a Gateway of the device tree, or is a paired device of
    another make. The generator and anything that does not fit are left out.

    A change names only the plant and the load's number. A paired device
    that shares its number with another load is therefore left out: the
    change could reach the wrong one.
    """
    if not isinstance(data, list):
        return ()
    loads: dict[int, SmartLoad] = {}
    paired: list[SmartLoad] = []
    numbers: dict[int, int] = {}
    for row in data:
        if isinstance(row, dict) and _int_or_none(row.get("type")) == SMART_LOAD_TYPE:
            if (number := _int_or_none(row.get("loadPath"))) is not None:
                numbers[number] = numbers.get(number, 0) + 1
    for row in data:
        if not isinstance(row, dict) or _int_or_none(row.get("type")) != SMART_LOAD_TYPE:
            continue
        if row.get("isControllable") is not True:
            continue
        load_id, path = _int_or_none(row.get("id")), _int_or_none(row.get("loadPath"))
        serial = normalize_serial(row.get("connectDeviceSnCode")) or ""
        kind = kinds.get(serial)
        host = SMART_LOAD_HOSTS.get(kind)
        if host is None and serial and kind not in _OTHER_SIGEN_DEVICE_TYPES:
            host = SMART_LOAD_THIRD_PARTY
        if load_id is None or load_id < 0 or path is None or host is None:
            continue
        name = row.get("name")
        name = name.strip() if isinstance(name, str) and name.strip() else str(path)
        load = SmartLoad(load_id, path, name, host)
        if host == SMART_LOAD_THIRD_PARTY:
            paired.append(load)
        else:
            loads.setdefault(path, load)
    loads.update((load.path, load) for load in paired if numbers[load.path] == 1)
    return tuple(loads[path] for path in sorted(loads))


def parse_smart_load_states(data: Any) -> dict[int, SmartLoadState]:
    """Load id -> its state. A switch value other than 0 or 1 is unknown."""
    if not isinstance(data, list):
        return {}
    states: dict[int, SmartLoadState] = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        load_id = _int_or_none(row.get("id"))
        if load_id is None or load_id < 0:
            continue
        states[load_id] = SmartLoadState(
            {0: False, 1: True}.get(_int_or_none(row.get("manualSwitch"))),
            _int_or_none(row.get("operationMode")),
        )
    return states


# Sigen AI's strategy preference, by the code mySigen uses. The keys follow
# the app's English names: Profit Max, Balanced Energy, Self-use First.
AI_STRATEGIES: dict[str, int] = {
    "profit_max": 2,
    "balanced_energy": 1,
    "self_use_first": 0,
}


@dataclass(frozen=True)
class AiSettings:
    """Sigen AI's vacation mode and strategy preference.

    `vacation` is None when the answer does not say. `vacation_shown` is
    False only when mySigen says the plant does not offer vacation mode.
    `strategy` is None unless it is one of AI_STRATEGIES.
    """

    vacation: bool | None
    vacation_shown: bool
    strategy: int | None


def parse_ai_settings(data: Any) -> AiSettings | None:
    """The settings from `simulation/strategy/get/aiSettingsInfo`."""
    if not isinstance(data, dict):
        return None
    vacation = data.get("holidayModeEnable")
    strategy = _int_or_none(data.get("strategyMode"))
    return AiSettings(
        vacation if isinstance(vacation, bool) else None,
        data.get("showHolidayMode") is not False,
        strategy if strategy in AI_STRATEGIES.values() else None,
    )


# The appliances a planned load can be, by the code mySigen uses. The app has
# more; the ones left out use little power.
PLANNED_LOAD_TYPES: dict[str, int] = {
    "car_charging": 4,
    "heat_pump": 8,
    "hot_water": 10,
    "floor_heating": 6,
    "heating_and_cooling": 9,
    "air_conditioner": 1,
    "pool_pump": 14,
    "washing_machine": 3,
    "tumble_dryer": 0,
    "dishwasher": 2,
    "oven": 13,
    "other": 23,
}
# The app plans in steps of a quarter of an hour, up to midnight tomorrow.
PLANNED_LOAD_STEP = 15
MAX_PLANNED_LOAD_MINUTES = 2 * 24 * 60
MAX_PLANNED_LOAD_KW = 100.0


@dataclass(frozen=True)
class PlannedLoad:
    """A load Sigen AI knows about in advance. `start` is the plant's local time."""

    type_code: int | None
    start: datetime
    minutes: int
    power_kw: float
    event_id: str | None = None

    @property
    def type_name(self) -> str | None:
        return next(
            (name for name, code in PLANNED_LOAD_TYPES.items() if code == self.type_code), None
        )

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.minutes)

    def same_plan(self, other: PlannedLoad) -> bool:
        """Whether both are the same load at the same time, whatever their ID."""
        return (self.type_code, self.start, self.minutes, round(self.power_kw, 2)) == (
            other.type_code, other.start, other.minutes, round(other.power_kw, 2)
        )


def parse_planned_loads(data: Any) -> tuple[PlannedLoad, ...] | None:
    """The planned loads; None unless every one could be read.

    A list with an unreadable row can't show that a load is missing from it.
    """
    if data is None:
        return ()
    if not isinstance(data, list):
        return None
    loads = []
    for row in data:
        if not isinstance(row, dict) or row.get("eventId") in (None, ""):
            return None
        minutes, power = _int_or_none(row.get("duration")), _float_or_none(row.get("power"))
        try:
            start = datetime.strptime(
                f"{row.get('startDate')} {str(row.get('startTime'))[:5]}", "%Y-%m-%d %H:%M"
            )
        except ValueError:
            return None
        if minutes is None or power is None:
            return None
        loads.append(PlannedLoad(
            _int_or_none(row.get("loadType")), start, minutes, power, str(row["eventId"])
        ))
    return tuple(sorted(loads, key=lambda load: load.start))


@dataclass(frozen=True)
class StormAlert:
    """One weather alert Storm Watch acts on. Times are None when not given."""

    event_type: int | None
    # mySigen's name for the weather, or None when it gives none.
    weather: str | None
    # When the battery starts charging to full for it.
    charging_start: datetime | None
    # When the weather is expected and when the alert ends.
    onset: datetime | None
    end: datetime | None


@dataclass(frozen=True)
class StormWatch:
    """Storm Watch's switch and the alerts it currently lists."""

    enabled: bool | None
    alerts: tuple[StormAlert, ...]
    # True when mySigen reports the battery charged full for an alert.
    charged_full: bool | None

    def current(self, now: datetime) -> tuple[StormAlert, ...]:
        """The listed alerts that have not ended. One without an end counts."""
        return tuple(alert for alert in self.alerts if alert.end is None or alert.end > now)


def _epoch_seconds(value: Any) -> datetime | None:
    """A time mySigen gives in seconds since 1970; 0 or nothing means none."""
    seconds = _int_or_none(value)
    if seconds is None or seconds <= 0:
        return None
    try:
        return datetime.fromtimestamp(seconds, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def parse_storm_watch(data: Any) -> StormWatch | None:
    """Storm Watch from `device/storm_watch/alert/status/query`."""
    if not isinstance(data, dict):
        return None
    names: dict[int, str] = {}
    weather_types = data.get("extremeWeatherEnumTypeVOList")
    for row in weather_types if isinstance(weather_types, list) else ():
        if not isinstance(row, dict):
            continue
        code, name = _int_or_none(row.get("code")), row.get("weatherName")
        if code is not None and isinstance(name, str) and name.strip():
            names[code] = name.strip()
    alerts: list[StormAlert] = []
    events = data.get("alertEvents")
    for row in events if isinstance(events, list) else ():
        if not isinstance(row, dict):
            continue
        event_type = _int_or_none(row.get("eventType"))
        alerts.append(StormAlert(
            event_type,
            names.get(event_type) if event_type is not None else None,
            _epoch_seconds(row.get("chargingStartTime")),
            _epoch_seconds(row.get("onsetTime")),
            _epoch_seconds(row.get("endTime")),
        ))
    switch = _int_or_none(data.get("weatherAlertSwitch"))
    full = data.get("chargeFull")
    return StormWatch(
        {0: False, 1: True}.get(switch) if switch is not None else None,
        tuple(alerts),
        full if isinstance(full, bool) else None,
    )


# The app lets a PV string name be at most 20 characters.
_PV_NAME_MAX = 20
_PV_NAME_KEY = re.compile(r"pv(\d+)Name")


def parse_pv_names(data: Any) -> dict[int, str] | None:
    """String number -> the name set in the app; unnamed strings are left out.

    None when the answer is not one. Names past `mpptNumber` are ignored.
    """
    if not isinstance(data, dict):
        return None
    count = _int_or_none(data.get("mpptNumber"))
    names: dict[int, str] = {}
    for key, value in data.items():
        match = _PV_NAME_KEY.fullmatch(key) if isinstance(key, str) else None
        if match is None or not isinstance(value, str):
            continue
        number, name = int(match.group(1)), " ".join(value.split())
        if number < 1 or (count is not None and count > 0 and number > count):
            continue
        if name:
            names[number] = name[:_PV_NAME_MAX]
    return names


GRID_ON = "on_grid"
GRID_GOING_OFF = "going_off_grid"
GRID_OFF = "off_grid"
GRID_RETURNING = "returning_to_grid"
GRID_STATES = (GRID_ON, GRID_GOING_OFF, GRID_OFF, GRID_RETURNING)


@dataclass(frozen=True)
class GridConnection:
    """The Gateway's grid connection as mySigen reports it.

    onOffGridStatus: 0 on the grid, 1 returning to the grid, 2 off the grid.
    manualOffGridStatus: 1 while a manual disconnect is under way, 2 after a
    manual request has completed (it stays 2 after reconnecting).
    """

    status: int
    manual: int
    # mySigen only offers the switch in its app while this is true.
    offered: bool

    @property
    def state(self) -> str:
        if self.status == 0:
            return GRID_GOING_OFF if self.manual == 1 else GRID_ON
        return GRID_RETURNING if self.status == 1 else GRID_OFF

    @property
    def off_grid(self) -> bool:
        """True when off the grid or on the way there."""
        return self.state in (GRID_GOING_OFF, GRID_OFF)

    @property
    def settled(self) -> bool:
        return self.state in (GRID_ON, GRID_OFF)

    @property
    def manual_off_grid(self) -> bool:
        """Off the grid because someone asked for it, not because of an outage."""
        return self.status == 2 and self.manual == 2


def parse_grid_connection(data: Any) -> GridConnection | None:
    if not isinstance(data, dict):
        return None
    status = _int_or_none(data.get("onOffGridStatus"))
    manual = _int_or_none(data.get("manualOffGridStatus"))
    # Without the manual field, settled on the grid and on the way off look
    # the same, so such an answer is no answer.
    if status not in (0, 1, 2) or manual not in (0, 1, 2):
        return None
    return GridConnection(
        status=status,
        manual=manual,
        offered=data.get("showButton") is True,
    )


def encrypt_password(password: str) -> str:
    """Return the password in the form the mySigen token endpoint expects."""
    # Imported here so the module loads without the package in unit tests.
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    padder = padding.PKCS7(algorithms.AES.block_size).padder()
    padded = padder.update(password.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(_PASSWORD_KEY), modes.CBC(_PASSWORD_KEY)).encryptor()
    return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode("ascii")


def _retry_after(headers: Any) -> float | None:
    """Read a Retry-After given in seconds; ignore other forms."""
    try:
        value = float(headers.get("Retry-After"))
    except (AttributeError, TypeError, ValueError):
        return None
    return value if value > 0 else None


def masked_shape(value: Any, depth: int = 0, keep: frozenset[str] = frozenset()) -> Any:
    """Describe an answer's structure without its values.

    Field names are kept. Numbers become their type. A short number with a
    unit keeps the unit and has its digits replaced; any other text has its
    letters and digits replaced, so names and serial numbers cannot leak.
    """
    if depth > 8:
        return "…"
    if isinstance(value, dict):
        return {
            # Parameter labels such as "Phase A Voltage" are field names in
            # all but form, so they are kept.
            str(key): f"label:{item}"
            if key in _LABEL_KEYS and isinstance(item, str)
            # Fields named in `keep` hold codes, not personal data.
            else f"value:{item!r}"
            if key in keep and (item is None or isinstance(item, (bool, int, float, str)))
            else masked_shape(item, depth + 1, keep)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [masked_shape(item, depth + 1, keep) for item in value[:40]]
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return type(value).__name__
    text = str(value)
    if len(text) <= 16 and _MEASUREMENT.fullmatch(text):
        return "text:" + re.sub(r"\d", "9", text)
    return "text:" + re.sub(r"\d", "9", re.sub(r"[^\W\d_]", "a", text))[:40]


def normalize_serial(value: Any) -> str | None:
    """Return a serial number in a comparable form, or None when empty."""
    if value in (None, "") or isinstance(value, (dict, list)):
        return None
    text = str(value).strip().upper()
    return text or None


def topology_serials(data: Any) -> set[str]:
    """Collect every device serial number from the station's device tree."""
    found: set[str] = set()
    pending = [data]
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            pending.extend(node)
        elif isinstance(node, dict):
            if serial := normalize_serial(node.get("snCode")):
                found.add(serial)
            pending.append(node.get("nodeList"))
    return found


def aio_serials(data: Any) -> set[str]:
    """Collect serial numbers from the station's inverter list."""
    if isinstance(data, dict):
        data = next(
            (data[key] for key in ("snList", "aioSnList", "list", "data")
             if isinstance(data.get(key), list)),
            [],
        )
    if not isinstance(data, list):
        return set()
    return {serial for item in data if (serial := normalize_serial(item))}


# Device tree node types.
_INVERTER_TYPES = (2, 3)  # All-in-one, inverter
BATTERY_DEVICE_TYPE = 4


@dataclass(frozen=True)
class BatteryModule:
    """One battery module as the device tree lists it."""

    serial: str
    # Where the module sits, as mySigen numbers it; None when not given.
    position: str | None
    # The inverter or all-in-one the module hangs under, when the tree says.
    inverter_serial: str | None


def _device_type(node: dict[str, Any]) -> int | None:
    value = node.get("deviceType")
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value)
    return None


def _node_serial(node: dict[str, Any]) -> str | None:
    return normalize_serial(node.get("snCode")) or normalize_serial(node.get("showSnCode"))


def parse_battery_modules(data: Any) -> tuple[BatteryModule, ...]:
    """List the battery modules in the station's device tree, in tree order."""
    found: list[BatteryModule] = []
    seen: set[str] = set()
    pending: list[tuple[Any, str | None]] = [(data, None)]
    while pending:
        node, inverter = pending.pop(0)
        if isinstance(node, list):
            pending[:0] = [(item, inverter) for item in node]
            continue
        if not isinstance(node, dict):
            continue
        kind = _device_type(node)
        serial = _node_serial(node)
        if kind in _INVERTER_TYPES and serial:
            inverter = serial
        elif kind == BATTERY_DEVICE_TYPE and serial and serial not in seen:
            seen.add(serial)
            position = node.get("batPosition")
            found.append(BatteryModule(
                serial,
                None if position in (None, "") or isinstance(position, (dict, list, bool))
                else str(position).strip() or None,
                inverter,
            ))
        children = node.get("nodeList")
        if children is not None:
            pending.insert(0, (children, inverter))
    return tuple(found)


# Units the module readings are converted to.
_UNIT_FACTORS: dict[str, dict[str, float]] = {
    "kWh": {"wh": 0.001, "kwh": 1.0, "mwh": 1000.0},
    "kW": {"w": 0.001, "kw": 1.0},
    "V": {"mv": 0.001, "v": 1.0},
    "%": {"%": 1.0},
}
_CELSIUS = ("°c", "℃", "c")
_FAHRENHEIT = ("°f", "℉", "f")


def _param_rows(data: Any, list_name: str) -> dict[str, dict[str, Any]]:
    """Return the rows of one parameter list by lower-case label."""
    if not isinstance(data, dict):
        return {}
    return {label: row for label, row in _rows(data, list_name, "paramKey") if label}


def _param_number(row: dict[str, Any], unit: str) -> float | None:
    """Read a row as a number in `unit`. A unit it cannot convert is refused."""
    text = row.get("paramValueText")
    given = row.get("paramValueUnit")
    number: float | None = None
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        number = float(text)
    elif isinstance(text, str):
        try:
            number = float(text.strip().replace(",", "."))
        except ValueError:
            number = None
    if number is None or not isinstance(given, str) or not given.strip():
        # Fall back to the combined form, "2.96 MWh".
        value = row.get("paramValue")
        match = re.fullmatch(
            r"\s*(-?\d+(?:[.,]\d+)?)\s*([^\d\s]*)\s*", value
        ) if isinstance(value, str) else None
        if match is None:
            return None
        number = float(match.group(1).replace(",", "."))
        given = match.group(2)
    given = (given or "").strip().lower()
    if number != number or number in (float("inf"), float("-inf")):
        return None
    if unit == "°C":
        if given in _CELSIUS:
            return number
        if given in _FAHRENHEIT:
            return (number - 32) * 5 / 9
        return None
    factor = _UNIT_FACTORS[unit].get(given)
    return None if factor is None else number * factor


def _param_text(row: dict[str, Any]) -> str | None:
    return _text(row.get("paramValueText")) or _text(row.get("paramValue"))


@dataclass(frozen=True)
class _ModuleField:
    label: str
    unit: str | None  # None for a text


# Reading key -> the row it comes from. Keys are part of the unique IDs.
MODULE_STATIC_FIELDS = {
    "model": _ModuleField("device model", None),
    "firmware": _ModuleField("software version", None),
    "rated_capacity": _ModuleField("rated battery capacity", "kWh"),
}
MODULE_LIVE_FIELDS = {
    "soc": _ModuleField("battery soc", "%"),
    "power": _ModuleField("charging & discharging power", "kW"),
    "pack_voltage": _ModuleField("battery pack voltage", "V"),
    "heating": _ModuleField("heating status", None),
}
MODULE_PACK_FIELDS = {
    "discharged": _ModuleField("total discharge amount", "kWh"),
    "cell_voltage": _ModuleField("average cell voltage", "V"),
    "cell_temperature": _ModuleField("average cell temperature", "°C"),
}


def parse_module_values(
    data: Any, list_name: str, fields: dict[str, _ModuleField]
) -> dict[str, float | str]:
    """Pick the known readings out of one module answer. Missing means unknown."""
    rows = _param_rows(data, list_name)
    values: dict[str, float | str] = {}
    for key, field in fields.items():
        row = rows.get(field.label)
        if row is None:
            continue
        value = _param_text(row) if field.unit is None else _param_number(row, field.unit)
        if value is not None:
            values[key] = value
    return values


def parse_override(data: Any) -> OverrideStatus:
    """Turn the override answer into a status, keeping missing apart from off."""
    if not isinstance(data, dict):
        raise MySigenConnectionError("Unexpected override answer")
    raw = data.get("enable")
    if isinstance(raw, str) and raw.strip().lower() in ("true", "false", "0", "1"):
        raw = raw.strip().lower() in ("true", "1")
    explicit = isinstance(raw, bool) or (isinstance(raw, int) and raw in (0, 1))
    enabled = bool(raw)
    raw_mode = data.get("mode")
    mode = OVERRIDE_MODES.get(str(raw_mode)) if raw_mode not in (None, "") else None
    ends_at = None
    try:
        end = int(data.get("endTime") or 0)
    except (TypeError, ValueError):
        end = 0
    # The unit is undocumented. Accept epoch milliseconds or seconds only.
    if end > 10**11:
        ends_at = datetime.fromtimestamp(end / 1000, tz=timezone.utc)
    elif end > 10**9:
        ends_at = datetime.fromtimestamp(end, tz=timezone.utc)
    if not enabled:
        mode = ends_at = None
    return OverrideStatus(enabled, mode, ends_at, explicit)


def _challenge(data: Any) -> tuple[str, float] | None:
    """The id that ties an emailed code to its sign-in, and its seconds left."""
    if not isinstance(data, dict):
        return None
    if isinstance(data.get("challenge"), dict):
        data = data["challenge"]
    challenge_id = str(data.get("challenge_id") or data.get("challengeId") or "")
    if not challenge_id:
        return None
    try:
        lifetime = float(data.get("expires_in") or data.get("expiresIn") or 0)
    except (TypeError, ValueError):
        lifetime = 0.0
    return challenge_id, lifetime


async def _async_request_token(
    session: aiohttp.ClientSession, region: str, form: dict[str, str]
) -> dict[str, Any]:
    """Post one token request and return the token fields."""
    if region not in REGIONS:
        raise MySigenConnectionError(f"Unknown region {region!r}")
    payload: Any = None
    try:
        async with session.post(
            f"{REGIONS[region]}{_TOKEN_PATH}",
            data=form,
            headers={"Authorization": _CLIENT_AUTH},
            timeout=aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT),
        ) as response:
            status = response.status
            retry_after = _retry_after(response.headers)
            try:
                payload = await response.json(content_type=None)
            except (ValueError, aiohttp.ClientError):
                payload = None
    except (aiohttp.ClientError, TimeoutError) as err:
        raise MySigenConnectionError(type(err).__name__) from err

    code = str(payload.get("code")) if isinstance(payload, dict) else None
    if code in _CODE_REQUIRED and (challenge := _challenge(payload.get("data"))):
        raise MySigenCodeRequired(*challenge)
    if status == 429 or code == _CODE_RATE_LIMITED:
        raise MySigenRateLimitError(retry_after)
    if status in (400, 401, 403):
        raise MySigenAuthError(f"HTTP {status}", code)
    if status != 200 or not isinstance(payload, dict):
        raise MySigenConnectionError(f"HTTP {status}", status)

    data = payload.get("data")
    tokens = data if isinstance(data, dict) else payload
    if tokens.get("access_token"):
        return tokens

    # A well-formed answer without a token, for example code 11003
    # "authentication failed". Log the code only, never the body.
    _LOGGER.debug("mySigen token request refused with code %s", payload.get("code"))
    raise MySigenAuthError(f"code {payload.get('code')}", code)


@dataclass
class SignInGuard:
    """Refused password sign-ins, kept while Home Assistant runs.

    Shared by the setup attempts of one connection, so that a retried setup
    doesn't start over and send the password again.
    """

    account: int | None = dataclass_field(default=None, repr=False)
    refusals: int = 0
    refused_at: float = float("-inf")
    refusal: MySigenAuthError | MySigenConnectionError | None = None

    def clear(self) -> None:
        self.refusals, self.refusal = 0, None

    def with_valid_code(self) -> SignInGuard | None:
        """A copy for the sign-in form while the emailed code still works.

        A copy, so that another password typed there leaves this one alone.
        """
        refusal = self.refusal
        if isinstance(refusal, MySigenCodeRequired) and time.monotonic() < refusal.expires_at:
            return replace(self)
        return None


class MySigenSession:
    """One signed-in account.

    `save` is given each new refresh token, so that a restart can sign in
    without the password. `guard` keeps refused sign-ins between sessions.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        region: str,
        username: str,
        password: str,
        write_session: aiohttp.ClientSession | None = None,
        guard: SignInGuard | None = None,
        save: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._session = session
        # Changes go through a session built with single_send_trace_config().
        # Without one, nothing that changes the plant is sent.
        self._write_session = write_session
        self._region = region
        self._username = username
        self._password = password
        self._access_token: str | None = None
        self._refresh_token: str | None = None
        self._expires_at = 0.0
        # One sign-in at a time, so requests that fail together share it.
        self._sign_in_lock = asyncio.Lock()
        # Sign-ins in a row because the session was dropped, and the last one.
        self._drops = 0
        self._dropped_at = float("-inf")
        # True after a sign-in for a drop, until a read works with its token.
        self._unproven = False
        self._guard = guard if guard is not None else SignInGuard()
        account = hash((region, username, password))
        if self._guard.account != account:
            # Another account or password: earlier refusals say nothing.
            self._guard.clear()
            self._guard.account = account
        # How the account last signed in, for diagnostics: "saved" with a
        # refresh token from before the restart, then "refresh", "password"
        # or "code".
        self.signed_in_with: str | None = None
        self._save = save
        self._saved_token: str | None = None
        self._station_id: str | None = None
        # DC chargers mySigen lists for the station, read with the station id.
        self.dc_serials: tuple[str, ...] = ()
        # AC chargers, the same way; only read for diagnostics.
        self.ac_serials: tuple[str, ...] = ()
        # What the station answer says about AC chargers, for diagnostics.
        self.ac_station_fields: dict[str, Any] = {}
        # True when mySigen shows Storm Watch for the station.
        self.storm_watch_shown = False
        # Battery modules from the last device tree read; None until read.
        self.battery_modules: tuple[BatteryModule, ...] | None = None
        # Serial number -> device type, from the last device tree read.
        self.device_kinds: dict[str, int] = {}
        self._logged_keys = False

    @property
    def refresh_token(self) -> str | None:
        """Signs in without the password. As secret as the password."""
        return self._refresh_token

    @property
    def usable(self) -> bool:
        """Signed in, or waiting for the emailed code."""
        return self._access_token is not None or self.waiting_for_code

    @property
    def waiting_for_code(self) -> bool:
        """True from mySigen asking for an emailed code until it's accepted."""
        return isinstance(self._guard.refusal, MySigenCodeRequired)

    def restore(self, refresh_token: str | None) -> None:
        """Continue a sign-in saved earlier."""
        self._refresh_token = self._saved_token = refresh_token

    async def _async_store(
        self, tokens: dict[str, Any], previous: str | None = None
    ) -> None:
        """Use new tokens. `previous` stays when no new refresh token came."""
        self._guard.clear()
        self._access_token = str(tokens["access_token"])
        self._refresh_token = str(tokens.get("refresh_token") or "") or previous
        try:
            lifetime = int(tokens.get("expires_in") or 0)
        except (TypeError, ValueError):
            lifetime = 0
        self._expires_at = time.monotonic() + max(0, lifetime - _TOKEN_MARGIN)
        if self._save and self._refresh_token and self._refresh_token != self._saved_token:
            self._saved_token = self._refresh_token
            await self._save(self._refresh_token)

    async def async_sign_in(self) -> None:
        """Sign in without reading anything."""
        async with self._sign_in_lock:
            await self._async_ensure_token()

    async def async_submit_code(self, code: str) -> None:
        """Finish a sign-in with the code mySigen emailed.

        The fields come from diarmaidlindsay/sigenwatch, where they worked.
        That project also sends a device id, the same as in its password
        request. The add-on's password request has none, because another
        project (psi70y's) saw that form refused, so none is sent here.
        Not tried with a real code yet.
        """
        async with self._sign_in_lock:
            challenge = self._guard.refusal
            if not isinstance(challenge, MySigenCodeRequired):
                raise MySigenCodeError("no sign-in waits for a code", expired=True)
            try:
                tokens = await _async_request_token(self._session, self._region, {
                    "grant_type": "login_mfa",
                    "challenge_id": challenge.challenge_id,
                    "verification_code": code,
                })
            except MySigenCodeRequired as err:
                # A new code was sent instead.
                self._guard.refusal = err
                raise MySigenCodeError("another code was sent", expired=False) from None
            except MySigenAuthError as err:
                expired = err.code in _CODE_EXPIRED
                if expired:
                    self._guard.clear()
                raise MySigenCodeError(str(err), expired=expired) from err
            self.signed_in_with = "code"
            await self._async_store(tokens)

    async def _async_login(self) -> None:
        """Sign in with the password, with a growing wait after refusals.

        Every read comes here while there is no valid token, and repeated
        refused passwords could lock the account. Once mySigen has asked for
        a code the password isn't sent again: each time emails another code.
        """
        guard = self._guard
        if guard.refusal and (
            self.waiting_for_code
            or time.monotonic() - guard.refused_at < read_retry_wait(
                guard.refusals, start=_SIGN_IN_WAIT, longest=_SIGN_IN_WAIT_MAX
            )
        ):
            raise guard.refusal.with_traceback(None)
        try:
            tokens = await _async_request_token(self._session, self._region, {
                "username": self._username,
                "password": encrypt_password(self._password),
                "grant_type": "password",
            })
        except (MySigenAuthError, MySigenConnectionError) as err:
            # Without a status mySigen never answered, so it's tried again
            # as soon as the network is back.
            if isinstance(err, MySigenAuthError) or err.status is not None:
                guard.refusals += 1
                guard.refused_at = time.monotonic()
                guard.refusal = err
            raise
        self.signed_in_with = "password"
        await self._async_store(tokens)

    async def _async_ensure_token(self) -> None:
        if self._access_token and time.monotonic() < self._expires_at:
            return
        if self._refresh_token:
            try:
                tokens = await _async_request_token(self._session, self._region, {
                    "grant_type": "refresh_token",
                    "refresh_token": self._refresh_token,
                })
            except MySigenAuthError:
                # The refresh token is spent. Fall back to the password.
                self._refresh_token = None
            except MySigenConnectionError as err:
                if err.status not in _SIGNED_OUT:
                    raise
                self._refresh_token = None
            else:
                self.signed_in_with = "refresh" if self._access_token else "saved"
                await self._async_store(tokens, self._refresh_token)
                return
        await self._async_login()

    async def _async_replace_token(self, dropped: str | None) -> bool:
        """Sign in again after `dropped` was refused; False while waiting.

        The token stays in place while waiting: one read that is always
        answered this way must not stop the others.
        """
        async with self._sign_in_lock:
            if self._access_token != dropped:
                # Another request has already signed in again.
                return True
            now = time.monotonic()
            quiet = now - self._dropped_at
            if self._drops and quiet >= _SIGN_IN_CALM:
                self._drops = 0
            if self._drops and quiet < read_retry_wait(
                self._drops, start=_SIGN_IN_WAIT, longest=_SIGN_IN_WAIT_MAX
            ):
                return False
            self._drops += 1
            self._dropped_at = now
            if self._unproven:
                # No read worked after the last sign-in, so use the password.
                # Otherwise only some reads are refused: the password would
                # not help, and it can cost the user an emailed code.
                self._refresh_token = None
            expires_at, self._expires_at = self._expires_at, 0.0
            try:
                await self._async_ensure_token()
            except MySigenError:
                # Keep the refused token, so the next read waits as well
                # instead of signing in at once.
                self._expires_at = expires_at
                raise
            self._unproven = True
            return True

    async def _async_get_once(
        self,
        path: str,
        params: dict[str, str] | None,
        headers: dict[str, str] | None = None,
        *,
        token: str | None,
    ) -> Any:
        try:
            async with self._session.request(
                "GET",
                f"{REGIONS[self._region]}{path}",
                params=params,
                headers={
                    **(headers or {}),
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT),
            ) as response:
                status = response.status
                retry_after = _retry_after(response.headers)
                try:
                    payload = await response.json(content_type=None)
                except (ValueError, aiohttp.ClientError):
                    payload = None
        except (aiohttp.ClientError, TimeoutError) as err:
            raise MySigenConnectionError(type(err).__name__) from err

        code = payload.get("code") if isinstance(payload, dict) else None
        if status == 429 or code in _RATE_LIMIT_CODES:
            raise MySigenRateLimitError(retry_after)
        detail = f"HTTP {status}, code {code}"
        for signed_out in _SIGNED_OUT:
            if status == signed_out or code in (signed_out, str(signed_out)):
                raise _SessionDropped(detail, signed_out)
        if status == 403 or code in (403, "403"):
            raise MySigenPermissionError(detail)
        if status >= 400 or not isinstance(payload, dict):
            raise MySigenConnectionError(f"HTTP {status}", status)
        if code not in _SUCCESS_CODES:
            raise MySigenConnectionError(f"code {code}", status)
        if token == self._access_token:
            self._unproven = False
        return payload.get("data")

    async def _async_get(
        self,
        what: str,
        path: str,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """GET one path, signing in again once if the session was dropped.

        `what` names the request in refusals, so a message says which read
        the account was refused.
        """
        try:
            async with self._sign_in_lock:
                await self._async_ensure_token()
                token = self._access_token
            try:
                return await self._async_get_once(path, params, headers, token=token)
            except _SessionDropped as err:
                if not await self._async_replace_token(token):
                    raise MySigenConnectionError(
                        f"{what}: signed out by mySigen ({err}); waiting before "
                        "signing in again", err.status,
                    ) from err
            try:
                return await self._async_get_once(
                    path, params, headers, token=self._access_token
                )
            except _SessionDropped as err:
                if err.status == 401:
                    raise MySigenAuthError(str(err)) from err
                # 424 has other causes too, so it doesn't mean a wrong password.
                raise MySigenConnectionError(f"{what}: {err}", err.status) from err
        except MySigenCodeRequired:
            raise
        except (MySigenAuthError, MySigenPermissionError) as err:
            raise type(err)(f"{what}: {err}") from err

    async def async_station_id(self) -> str:
        """Return the account's station id, read once and then kept."""
        if self._station_id is None:
            await self.async_read_station()
        return self._station_id

    async def async_read_station(self) -> bool:
        """Read the station: its id and the DC chargers listed for it.

        Returns False, and changes nothing, when the account now opens a
        different station than the one this session started with. Only a
        new session, whose station is checked against the plant again, may
        use it.
        """
        data = await self._async_get("station", _STATION_PATH)
        station_id = data.get("stationId") if isinstance(data, dict) else None
        if station_id in (None, ""):
            raise MySigenConnectionError("The account has no station")
        if self._station_id is not None and str(station_id) != self._station_id:
            return False
        self._station_id = str(station_id)
        serials = data.get("dcSnList")
        self.dc_serials = tuple(
            str(sn) for sn in serials if sn not in (None, "")
        ) if isinstance(serials, list) else ()
        serials = data.get("acSnList")
        self.ac_serials = tuple(
            str(sn) for sn in serials if sn not in (None, "")
        ) if isinstance(serials, list) else ()
        self.ac_station_fields = {
            key: data.get(key) for key in ("hasAcCharger", "acNum")
            if data.get(key) is None or isinstance(data.get(key), (bool, int))
        }
        self.storm_watch_shown = data.get("displayStormWatch") is True
        return True

    @property
    def ac_serial(self) -> str | None:
        """The first AC charger mySigen lists for the station; None without one."""
        return self.ac_serials[0] if self.ac_serials else None

    async def _async_ac_get(self, what: str, path: str, **extra: str) -> Any:
        if self.ac_serial is None:
            raise MySigenConnectionError(f"{what}: no AC charger")
        return await self._async_get(what, path, {
            "stationId": await self.async_station_id(), "snCode": self.ac_serial, **extra,
        })

    async def async_ac_charge_mode(self) -> AcChargeMode | None:
        return parse_ac_charge_mode(await self._async_ac_get("AC charging mode", _AC_MODE_PATH))

    async def async_ac_supported_modes(self) -> frozenset[int]:
        return parse_ac_supported_modes(await self._async_ac_get(
            "AC charging modes", _AC_SUPPORT_PATH, deviceType=str(AC_CHARGER_DEVICE_TYPE),
        ))

    async def async_ac_session_energy(self) -> float | None:
        return parse_ac_session_energy(
            await self._async_ac_get("AC charging session", _AC_LIVE_PATH)
        )

    async def async_set_ac_charge_mode(self, body: dict[str, Any]) -> None:
        """Change the AC charger's mode, battery boost or grid charging. Sent once."""
        if self.ac_serial is None:
            raise MySigenRejectedError("set AC charging mode: not sent, no AC charger")
        await self._async_put("set AC charging mode", _AC_MODE_PATH, {
            "stationId": await self._async_station_number(), "snCode": self.ac_serial, **body,
        }, method="POST")

    async def async_ac_output(self) -> AcOutput | None:
        """How many phases the AC charger uses."""
        if self.ac_serial is None:
            raise MySigenConnectionError("AC charger phases: no AC charger")
        return parse_ac_output(await self._async_get(
            "AC charger phases",
            _AC_OUTPUT_PATH.format(station_id=await self.async_station_id()),
            {"snCode": self.ac_serial},
        ))

    async def async_set_ac_output(self, changes: dict[str, int]) -> None:
        """Change the AC charger's phases. Sent once.

        As the app sends it: null for every setting that stays as it is.
        """
        if self.ac_serial is None:
            raise MySigenRejectedError("set AC charger phases: not sent, no AC charger")
        await self._async_put("set AC charger phases", _AC_OUTPUT_WRITE_PATH, {
            "chargingOutputCurrent": None, "outputMode": None, "dlmStatus": None,
            "meterPhase": None, "homeCircuitBreaker": None, "phaseAutoSwitch": None,
            "offGridCharge": None,
            "stationId": await self._async_station_number(), "snCode": self.ac_serial,
            **changes,
        }, method="POST")

    @property
    def dc_serial(self) -> str | None:
        """The first DC charger mySigen lists for the station; None without one."""
        return self.dc_serials[0] if self.dc_serials else None

    async def _async_dc_get(self, what: str, path: str) -> Any:
        if self.dc_serial is None:
            raise MySigenConnectionError(f"{what}: no DC charger")
        return await self._async_get(what, path, {
            "stationId": await self.async_station_id(), "snCode": self.dc_serial,
        })

    async def _async_dc_post(self, what: str, path: str, body: dict[str, Any]) -> None:
        if self.dc_serial is None:
            raise MySigenRejectedError(f"{what}: not sent, no DC charger")
        await self._async_put(what, path, {
            "stationId": await self._async_station_number(), "snCode": self.dc_serial, **body,
        }, method="POST")

    async def async_dc_charge_mode(self) -> DcChargeMode | None:
        return parse_dc_charge_mode(await self._async_dc_get("charger mode", _DC_MODE_PATH))

    async def async_dc_charge_setting(self) -> DcChargeSetting | None:
        return parse_dc_charge_setting(
            await self._async_dc_get("charger setting", _DC_SETTING_PATH)
        )

    async def async_v2x_enabled(self) -> bool | None:
        return parse_v2x_enabled(await self._async_dc_get("vehicle discharging", _DC_V2X_PATH))

    async def async_solar_priority(self) -> SolarPriority | None:
        """The energy profile with the order in which surplus solar is shared."""
        return parse_solar_priority(
            await self._async_station_get("solar priority", _PROFILE_PATH)
        )

    async def async_set_solar_priority(self, current: SolarPriority, first: str) -> None:
        """Send the whole profile back with a new order. Sent once."""
        await self._async_put("set solar priority", _PROFILE_WRITE_PATH, {
            **current.body(first), "stationId": await self._async_station_number(),
        })

    async def async_soc_range(self) -> tuple[int, int] | None:
        return parse_soc_range(await self._async_get(
            "charge level range", _SOC_RANGE_PATH, {"stationId": await self.async_station_id()}
        ))

    async def async_set_dc_charge_mode(self, body: dict[str, Any]) -> None:
        """Change the charger mode or its settings. Sent once."""
        await self._async_dc_post("set charger mode", _DC_MODE_PATH, body)

    async def async_set_dc_stop_level(self, current: DcChargeSetting, level: int) -> None:
        """Change the stop level, keeping the allowed power. Sent once."""
        await self._async_dc_post("set charger stop level", _DC_SETTING_PATH, {
            "allowedChargePower": current.allowed_power,
            "vehicleChargingCutoffSoc": int(level),
        })

    async def async_set_v2x_enabled(self, enabled: bool) -> None:
        """Allow or block the car supplying power. Sent once."""
        await self._async_dc_post(
            "set vehicle discharging", _DC_V2X_WRITE_PATH, {"dischargeEnable": 1 if enabled else 0}
        )

    async def async_device_serials(self) -> set[str]:
        """Return the serial numbers mySigen lists for the account's station.

        Two sources are asked because plants differ in which one they fill.
        A source that fails on its own is skipped; sign-in and rate-limit
        errors are raised.
        """
        params = {"stationId": await self.async_station_id()}
        serials: set[str] = set()
        for what, path, parse in (
            ("device tree", _TOPOLOGY_PATH, topology_serials),
            ("inverter list", _AIO_PATH, aio_serials),
        ):
            try:
                data = await self._async_get(what, path, params)
            except (MySigenConnectionError, MySigenPermissionError) as err:
                _LOGGER.debug("mySigen serial source unavailable: %s", err)
                continue
            serials |= parse(data)
            if path == _TOPOLOGY_PATH:
                self.battery_modules = parse_battery_modules(data)
                self.device_kinds = parse_device_kinds(data)
        return serials

    async def async_read_battery_modules(self) -> tuple[BatteryModule, ...]:
        """Read the device tree again and return its battery modules."""
        data = await self._async_get(
            "device tree", _TOPOLOGY_PATH, {"stationId": await self.async_station_id()}
        )
        self.battery_modules = parse_battery_modules(data)
        self.device_kinds = parse_device_kinds(data)
        return self.battery_modules

    async def _async_module_get(
        self,
        what: str,
        path: str,
        serial: str,
        headers: dict[str, str] | None = None,
        **extra: str,
    ) -> Any:
        return await self._async_get(what, path, {
            "stationId": await self.async_station_id(), "snCode": serial, **extra,
        }, headers)

    async def async_module_static_raw(self, serial: str) -> Any:
        return await self._async_module_get(
            "battery module", _MODULE_STATIC_PATH, serial,
            deviceType=str(BATTERY_DEVICE_TYPE),
        )

    async def async_module_live_raw(self, serial: str) -> Any:
        return await self._async_module_get(
            "battery module readings", _MODULE_LIVE_PATH, serial, _PACKAGE_HEADER,
            deviceType=str(BATTERY_DEVICE_TYPE), refreshFlag="",
        )

    async def async_module_pack_raw(self, serial: str) -> Any:
        return await self._async_module_get("battery pack", _MODULE_PACK_PATH, serial)

    async def async_module_static(self, serial: str) -> dict[str, float | str]:
        """Model, firmware and rated capacity of one module."""
        return parse_module_values(
            await self.async_module_static_raw(serial), "paramInfoVOList", MODULE_STATIC_FIELDS
        )

    async def async_module_readings(self, serial: str) -> dict[str, float | str]:
        """Charge level, power, pack voltage and heating of one module."""
        return parse_module_values(
            await self.async_module_live_raw(serial), "realTimeInfo", MODULE_LIVE_FIELDS
        )

    async def async_module_pack(self, serial: str) -> dict[str, float | str]:
        """Lifetime discharge and average cell values of one module."""
        return parse_module_values(
            await self.async_module_pack_raw(serial), "paramInfoVOList", MODULE_PACK_FIELDS
        )

    async def _async_put(
        self,
        what: str,
        path: str,
        body: dict[str, Any] | None,
        method: str = "PUT",
        params: dict[str, str] | None = None,
    ) -> None:
        """Send one change. It is never repeated, not even after a sign-out.

        `body` None sends no body; `params` go in the query string.
        """
        if self._write_session is None or self._write_session.closed:
            raise MySigenRejectedError(f"{what}: not sent, no single-send connection")
        try:
            async with self._sign_in_lock:
                await self._async_ensure_token()
        except MySigenConnectionError as err:
            raise MySigenRejectedError(f"{what}: not sent, {err}") from err
        try:
            async with self._write_session.request(
                method,
                f"{REGIONS[self._region]}{path}",
                **({} if body is None else {"json": body}),
                **({} if params is None else {"params": params}),
                allow_redirects=False,
                trace_request_ctx={},
                headers={
                    "Authorization": f"Bearer {self._access_token}",
                    "Content-Type": "application/json",
                },
                timeout=aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT),
            ) as response:
                status = response.status
                retry_after = _retry_after(response.headers)
                try:
                    payload = await response.json(content_type=None)
                except (ValueError, aiohttp.ClientError):
                    payload = None
        except _ResendBlocked as err:
            raise MySigenUnknownOutcome(
                f"{what}: connection dropped after sending"
            ) from err
        except Exception as err:  # noqa: BLE001 - any failure here is ambiguous
            # The request may have arrived. Only a later read can tell.
            raise MySigenUnknownOutcome(f"{what}: {type(err).__name__}") from err

        code = payload.get("code") if isinstance(payload, dict) else None
        if status == 429 or code in _RATE_LIMIT_CODES:
            raise MySigenRateLimitError(retry_after)
        detail = f"{what}: HTTP {status}, code {code}"
        if status in _SIGNED_OUT or code in (401, "401", 424, "424"):
            # Not applied. The next read signs in again.
            raise MySigenAuthError(detail)
        if status == 403 or code in (403, "403"):
            raise MySigenPermissionError(detail)
        if status >= 500:
            # A server or gateway error can follow a change that was applied.
            raise MySigenUnknownOutcome(detail)
        if status >= 400 or (isinstance(payload, dict) and code not in _SUCCESS_CODES):
            raise MySigenRejectedError(detail)
        if not isinstance(payload, dict):
            raise MySigenUnknownOutcome(f"{what}: unreadable answer, HTTP {status}")

    async def _async_station_number(self) -> int | str:
        station_id = await self.async_station_id()
        return int(station_id) if station_id.isdigit() else station_id

    async def async_start_override(
        self, mode: str, minutes: int, power_kw: float | None = None
    ) -> None:
        """Ask the plant to start a timed override. Sent once.

        `power_kw` caps charging or discharging; None means no limit. It is
        ignored for the other modes, as the app does.
        """
        if mode not in CONTROL_MODES:
            raise ValueError(f"Mode {mode!r} is not available for control")
        if not MIN_OVERRIDE_MINUTES <= minutes <= MAX_OVERRIDE_MINUTES:
            raise ValueError("Duration is outside the allowed range")
        if power_kw is not None and not 0 < power_kw <= MAX_POWER_LIMIT_KW:
            raise ValueError("Power limit is outside the allowed range")
        code = next(key for key, name in OVERRIDE_MODES.items() if name == mode)
        if mode not in POWER_MODES:
            limit = ""
        elif power_kw is None:
            limit = _UNLIMITED_POWER
        else:
            limit = f"{power_kw:.3f}"
        await self._async_put("start battery override", _OVERRIDE_WRITE_PATH, {
            "enable": True,
            "stationId": await self._async_station_number(),
            "mode": code,
            "duration": str(minutes),
            "powerLimitation": limit,
        })

    async def async_cancel_override(self) -> None:
        """Ask the plant to end the running override. Sent once."""
        await self._async_put("cancel battery override", _OVERRIDE_WRITE_PATH, {
            "enable": False,
            "stationId": await self._async_station_number(),
            "mode": "",
            "duration": "",
            "powerLimitation": "",
        })

    async def _async_station_get(self, what: str, path: str) -> Any:
        return await self._async_get(
            what, path.format(station_id=await self.async_station_id())
        )

    async def async_mode_choices(self) -> ModeChoices:
        """The operating modes the plant offers and the owner's custom profiles."""
        data = await self._async_station_get("modes", _MODES_PATH)
        return ModeChoices(parse_available_modes(data), parse_custom_profiles(data))

    async def async_current_mode(self) -> CurrentMode | None:
        """The operating mode in use."""
        return parse_current_mode(
            await self._async_station_get("operating mode", _MODE_PATH)
        )

    async def async_battery_export(self) -> BatteryExport | None:
        return parse_battery_export(
            await self._async_station_get("battery export", _EXPORT_PATH)
        )

    async def async_peak_shaving(self) -> PeakShaving | None:
        return parse_peak_shaving(
            await self._async_station_get("peak shaving", _PEAK_PATH)
        )

    async def async_set_operating_mode(self, mode: CurrentMode) -> None:
        """Choose an operating mode or a custom profile. Sent once."""
        if mode.code not in OPERATING_MODES.values() and not (
            mode.code == CUSTOM_PROFILE_MODE and mode.profile_id is not None
        ):
            raise ValueError(f"Operating mode {mode!r} is not available for control")
        # The two reference clients name this field differently; both are sent.
        await self._async_put("set operating mode", _MODE_WRITE_PATH, {
            "stationId": await self._async_station_number(),
            "operationMode": mode.code,
            "workingMode": mode.code,
            "profileId": -1 if mode.profile_id is None else mode.profile_id,
        })

    async def async_set_battery_export(self, current: BatteryExport, allowed: bool) -> None:
        """Allow or block battery export, keeping the installer's setting. Sent once.

        mySigen's field is a limitation, so allowing export sends false.
        """
        await self._async_put("set battery export", _EXPORT_WRITE_PATH, {
            "stationId": await self._async_station_number(),
            "installerSetEnable": current.installer,
            "ownerSetEnable": not allowed,
        })

    async def async_set_peak_shaving(self, schedule: dict[str, Any]) -> None:
        """Write the whole peak shaving schedule back. Sent once."""
        await self._async_put(
            "set peak shaving",
            _PEAK_WRITE_PATH,
            {**schedule, "stationId": await self._async_station_number()},
            method="POST",
        )

    async def async_grid_current_limit(self) -> GridCurrentLimit | None:
        """The max grid connection current, as the app's Grid Settings show it."""
        return parse_grid_current_limit(
            await self._async_station_get("grid connection current", _GRID_CURRENT_PATH)
        )

    async def async_set_grid_current_limit(self, amps: float) -> None:
        """Set the owner's max grid connection current, in amperes. Sent once.

        The limit is switched on with it, as the app does when you save one.
        The installer's ceiling is not touched.
        """
        await self._async_put("set grid connection current", _GRID_CURRENT_WRITE_PATH, {
            "stationId": await self._async_station_number(),
            "enable": True,
            "ownerSetLimitation": f"{float(amps):.1f}",
            "installerSetLimitation": None,
        })

    async def async_grid_connection(self) -> GridConnection | None:
        """Whether the Gateway holds the plant on or off the grid."""
        return parse_grid_connection(await self._async_get(
            "grid connection", _GRID_STATUS_PATH,
            {"stationId": await self.async_station_id()},
        ))

    async def async_set_off_grid(self, off_grid: bool) -> None:
        """Disconnect from the grid, or reconnect. Sent once."""
        await self._async_put(
            "disconnect from the grid" if off_grid else "reconnect to the grid",
            _GRID_WRITE_PATH,
            {"onGridState": 1 if off_grid else 0,
             "stationId": await self._async_station_number()},
            method="POST",
        )

    async def async_ac_charger_raw(self, name: str, serial: str) -> Any:
        """One AC charger answer as mySigen returns it, for diagnostics."""
        station_id = await self.async_station_id()
        path = dict(AC_CHARGER_PROBES)[name].format(station_id=station_id)
        params = {"stationId": station_id, "snCode": serial}
        if name == "supported_modes":
            params["deviceType"] = str(AC_CHARGER_DEVICE_TYPE)
        return await self._async_get(f"AC charger {name}", path, params)

    async def async_smart_loads(self) -> tuple[SmartLoad, ...]:
        """The smart loads that can be switched, on Sigen ports or paired devices.

        Only a list, placed with a device tree that lists devices, counts as
        an answer: anything else raises, so a passing fault never reads as
        "every load was removed".
        """
        if not self.device_kinds:
            await self.async_read_battery_modules()
        if not self.device_kinds:
            raise MySigenConnectionError("smart load list: the device tree lists no devices")
        data = await self._async_get(
            "smart load list", _SMART_LOAD_LIST_PATH,
            {"stationId": await self.async_station_id(), "showNewGenerator": "true"},
        )
        if not isinstance(data, list):
            raise MySigenConnectionError("smart load list: the answer is not a list")
        return parse_smart_loads(data, self.device_kinds)

    async def async_smart_load_states(self) -> dict[int, SmartLoadState]:
        """Every listed load's switch and operation mode, by load id.

        An answer that is not a list raises, so it is retried like any other
        failed read.
        """
        data = await self._async_get(
            "smart load states", _SMART_LOAD_STATE_PATH,
            {"stationId": await self.async_station_id()},
        )
        if not isinstance(data, list):
            raise MySigenConnectionError("smart load states: the answer is not a list")
        return parse_smart_load_states(data)

    async def async_set_smart_load(self, path: int, on: bool) -> None:
        """Switch the smart load with this number on or off. Sent once.

        As the mySigen app sends it: a PATCH with the values in the query
        string and no body.
        """
        await self._async_put(
            "switch smart load",
            _SMART_LOAD_SWITCH_PATH,
            None,
            method="PATCH",
            params={
                "stationId": str(await self._async_station_number()),
                "loadPath": str(int(path)),
                "manualSwitch": "1" if on else "0",
            },
        )

    async def async_set_smart_load_mode(self, path: int, manual: bool) -> None:
        """Set the smart load with this number to Manual or Auto. Sent once.

        A PATCH with the values in the query string and no body, like the
        switch.
        """
        await self._async_put(
            "smart load mode",
            _SMART_LOAD_MODE_PATH,
            None,
            method="PATCH",
            params={
                "stationId": str(await self._async_station_number()),
                "loadPath": str(int(path)),
                "controlMode": "1" if manual else "0",
            },
        )

    async def async_ai_settings(self) -> AiSettings | None:
        """Sigen AI's vacation mode and strategy preference."""
        return parse_ai_settings(await self._async_get(
            "AI settings", _AI_SETTINGS_PATH, {"stationId": await self.async_station_id()}
        ))

    async def async_set_vacation_mode(self, enabled: bool) -> None:
        """Switch Sigen AI's vacation mode on or off. Sent once.

        Exactly as the app's own switch sends it: the strategy and AI peak
        shaving are null, and mySigen keeps them as they are.
        """
        await self._async_put("set vacation mode", _AI_SETTINGS_WRITE_PATH, {
            "stationId": await self._async_station_number(),
            "strategyMode": None,
            "enableAiPeakShaving": None,
            "enableHolidayMode": enabled,
        }, method="POST")

    async def async_set_ai_strategy(self, code: int) -> None:
        """Choose Sigen AI's strategy preference. Sent once.

        Exactly as the app sends it: vacation mode and AI peak shaving are
        null, and mySigen keeps them as they are.
        """
        if code not in AI_STRATEGIES.values():
            raise ValueError(f"Strategy {code!r} is not available")
        await self._async_put("set AI strategy", _AI_SETTINGS_WRITE_PATH, {
            "stationId": await self._async_station_number(),
            "strategyMode": code,
            "enableAiPeakShaving": None,
            "enableHolidayMode": None,
        }, method="POST")

    async def async_planned_loads(self) -> tuple[PlannedLoad, ...]:
        """The loads Sigen AI has been told about."""
        station_id = await self.async_station_id()
        loads = parse_planned_loads(await self._async_get(
            "planned loads", _PLANNED_LOADS_PATH.format(station_id=station_id),
            {"stationId": station_id},
        ))
        if loads is None:
            raise MySigenConnectionError("planned loads: the answer could not be read")
        return loads

    async def async_add_planned_load(self, load: PlannedLoad) -> None:
        """Tell Sigen AI about a load. Sent once."""
        await self._async_put("add planned load", _PLANNED_LOAD_ADD_PATH, {
            "stationId": await self._async_station_number(),
            "loadType": load.type_code,
            "startTime": load.start.strftime("%H:%M"),
            "startDate": load.start.strftime("%Y-%m-%d"),
            "duration": load.minutes,
            "power": load.power_kw,
        }, method="POST")

    async def async_remove_planned_load(self, event_id: str) -> None:
        """Remove one planned load, with the values in the query string. Sent once."""
        await self._async_put(
            "remove planned load", _PLANNED_LOAD_REMOVE_PATH, None, method="POST",
            params={"stationId": await self.async_station_id(), "eventId": event_id},
        )

    async def async_day_prices(self, day: date) -> DayPrices | None:
        """The electricity prices of one day, in the plant's local time."""
        return parse_day_prices(await self._async_get(
            "electricity prices",
            _PRICES_PATH.format(station_id=await self.async_station_id()),
            {"dt": day.isoformat()},
        ), day)

    async def async_storm_watch(self) -> StormWatch | None:
        """Storm Watch's switch and the alerts it lists now."""
        return parse_storm_watch(await self._async_get(
            "Storm Watch", _STORM_WATCH_PATH, {"stationId": await self.async_station_id()}
        ))

    async def async_pv_names(self, serial: str) -> dict[int, str] | None:
        """The PV string names set in the app for one inverter."""
        return parse_pv_names(await self._async_get(
            "PV string names",
            _PV_NAMES_PATH.format(station_id=await self.async_station_id()),
            {"snCode": serial},
        ))

    async def async_gateway(self) -> Any:
        """Read the Gateway's own readings as mySigen returns them."""
        station_id = await self.async_station_id()
        return await self._async_get(
            "gateway", _GATEWAY_PATH.format(station_id=station_id)
        )

    async def async_gateway_readings(self) -> GatewayReadings | None:
        """Read the Gateway's grid side; None when there are no readings."""
        return parse_gateway(await self.async_gateway())

    async def async_override_status(self) -> OverrideStatus:
        """Read the temporary battery override."""
        station_id = await self.async_station_id()
        data = await self._async_get(
            "battery override", _OVERRIDE_PATH.format(station_id=station_id)
        )
        if not self._logged_keys and isinstance(data, dict):
            # Field names only, to help verify the answer's shape.
            _LOGGER.debug("mySigen override answer keys: %s", sorted(data))
            self._logged_keys = True
        return parse_override(data)
