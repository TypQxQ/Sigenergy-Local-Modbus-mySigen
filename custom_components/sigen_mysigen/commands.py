"""Run a battery override command for an action or a button.

The rules live in control.py. This module only supplies the Remote EMS
reading and turns the outcome into Home Assistant errors.
"""
from __future__ import annotations

from collections.abc import Awaitable
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.util import dt as dt_util

from .api import PlannedLoad
from .const import CONF_PLANT_ENTRY_ID
from .control import (
    CommandError,
    CommandRefused,
    async_add_planned_load,
    async_cancel_override,
    async_get_planned_loads,
    async_remove_planned_load,
    async_start_override,
)
from .coordinator import MySigenCoordinator
from .link import remote_ems_state


async def async_run_command(
    hass: HomeAssistant,
    coordinator: MySigenCoordinator,
    *,
    mode: str | None = None,
    minutes: int | None = None,
    power_kw: float | None = None,
) -> None:
    """Start an override when a mode is given, otherwise cancel the running one."""
    try:
        if mode is None:
            await async_cancel_override(coordinator)
            return
        plant_entry_id = coordinator.config_entry.data[CONF_PLANT_ENTRY_ID]
        await async_start_override(
            coordinator,
            mode=mode,
            minutes=minutes,
            power_kw=power_kw,
            remote_ems=lambda: remote_ems_state(hass, plant_entry_id),
        )
    except CommandRefused as err:
        raise ServiceValidationError(str(err)) from err
    except CommandError as err:
        # The plant may have changed; let the next poll show it soon.
        await coordinator.async_request_refresh()
        raise HomeAssistantError(str(err)) from err


async def async_run_setting(coordinator: MySigenCoordinator, change: Awaitable[str]) -> None:
    """Run a setting change for a switch, number or dropdown."""
    try:
        await change
    except CommandRefused as err:
        raise ServiceValidationError(str(err)) from err
    except CommandError as err:
        # The setting may have changed; read the settings again at the next poll.
        coordinator.read_settings_soon()
        await coordinator.async_request_refresh()
        raise HomeAssistantError(str(err)) from err


def _wall_clock(moment: datetime) -> datetime:
    """The plant's local time without a time zone, as mySigen takes it.

    A time given without a time zone is already local.
    """
    return moment if moment.tzinfo is None else dt_util.as_local(moment).replace(tzinfo=None)


def _describe(load: PlannedLoad) -> dict[str, Any]:
    """A planned load as the actions return it."""
    return {
        "event_id": load.event_id,
        # None for an appliance that can only be chosen in the app.
        "type": load.type_name,
        "type_code": load.type_code,
        "start": load.start.isoformat(),
        "end": load.end.isoformat(),
        "duration": load.minutes,
        "power": load.power_kw,
    }


async def _run_planned(command: Awaitable[Any]) -> Any:
    """Planned loads are not polled, so a failure asks for no extra read."""
    try:
        return await command
    except CommandRefused as err:
        raise ServiceValidationError(str(err)) from err
    except CommandError as err:
        raise HomeAssistantError(str(err)) from err


async def async_run_add_planned_load(
    coordinator: MySigenCoordinator,
    *,
    load_type: str,
    start: datetime,
    minutes: int,
    power_kw: float,
) -> dict[str, Any]:
    """Tell Sigen AI about a load and return it with its ID."""
    return _describe(await _run_planned(async_add_planned_load(
        coordinator, load_type=load_type, start=_wall_clock(start), minutes=minutes,
        power_kw=power_kw, now=lambda: _wall_clock(dt_util.now()),
    )))


async def async_run_remove_planned_load(coordinator: MySigenCoordinator, event_id: str) -> None:
    """Remove a planned load by the ID it was listed with."""
    await _run_planned(async_remove_planned_load(coordinator, event_id=event_id))


async def async_run_get_planned_loads(coordinator: MySigenCoordinator) -> dict[str, Any]:
    """List the planned loads."""
    loads = await _run_planned(async_get_planned_loads(coordinator))
    return {"loads": [_describe(load) for load in loads]}
