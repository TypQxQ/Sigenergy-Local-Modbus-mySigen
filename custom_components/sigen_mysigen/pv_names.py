"""PV string names from the mySigen app, handed to Sigenergy ESS.

The PV string devices belong to Sigenergy ESS, so it names them. This add-on
reads the names from the app and sends them with the action
`sigen.set_pv_string_names`; Sigenergy ESS keeps them and uses them as the
devices' default names. A name the user gave a device wins there.

Versions before 0.2.0b5 renamed the devices themselves, the way a user does.
Those names were kept in a small store. They are sent along once as
`previous_names`, so that Sigenergy ESS can clear them, and are then
forgotten. A Sigenergy ESS without the action gets no names, and the stored
ones wait for one that has it.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Any

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1
SERVICE_SET_PV_STRING_NAMES = "set_pv_string_names"


@dataclass(frozen=True)
class PvStringDevice:
    """A PV string device of the plant, as the device registry has it."""

    device_id: str
    # The inverter's serial number, in a comparable form and as Sigenergy ESS
    # writes it, and the string's number on that inverter.
    serial: str
    ess_serial: str
    number: int


def names_to_send(
    devices: list[PvStringDevice], names: dict[str, dict[int, str]]
) -> dict[str, dict[int, str]]:
    """The names with the serial numbers written as Sigenergy ESS has them."""
    return {
        device.ess_serial: dict(names[device.serial])
        for device in devices
        if device.serial in names
    }


def split_previous_names(
    devices: list[PvStringDevice], serials: set[str], applied: dict[str, str]
) -> tuple[dict[str, dict[int, str]], dict[str, str]]:
    """The names earlier versions set, and those that have to wait.

    Only inverters whose names are being sent now hand theirs over: another
    one would lose its name without getting it back.
    """
    previous: dict[str, dict[int, str]] = {}
    waiting = dict(applied)
    for device in devices:
        if device.serial in serials and device.device_id in applied:
            previous.setdefault(device.ess_serial, {})[device.number] = waiting.pop(
                device.device_id
            )
    return previous, waiting


def pv_string_number(identifier: str, plant_entry_id: str) -> int | None:
    """The string number in a Sigenergy ESS PV string device identifier."""
    if not identifier.startswith(f"{plant_entry_id}_"):
        return None
    match = re.search(r"_pv(\d+)$", identifier)
    return int(match.group(1)) if match else None


def find_pv_string_devices(
    registry: Any, plant_entry_id: str, modbus_domain: str, normalize: Any
) -> list[PvStringDevice]:
    """The plant's PV string devices, each under an inverter with a serial."""
    from homeassistant.helpers import device_registry as dr

    devices = dr.async_entries_for_config_entry(registry, plant_entry_id)
    serials = {
        device.id: (serial, device.serial_number)
        for device in devices
        if (serial := normalize(device.serial_number))
    }
    found: list[PvStringDevice] = []
    for device in devices:
        if (inverter := serials.get(device.via_device_id or "")) is None:
            continue
        number = next(
            (
                number
                for domain, identifier in device.identifiers
                if domain == modbus_domain
                and (number := pv_string_number(identifier, plant_entry_id)) is not None
            ),
            None,
        )
        if number is not None:
            found.append(PvStringDevice(device.id, *inverter, number))
    return found


class PvNameStore:
    """The device names set by versions before 0.2.0b5, per device ID.

    Names that could not be handed over when the connection was removed are
    left in a file of the plant, for the next connection to it.
    """

    def __init__(self, hass: Any, entry_id: str, plant_entry_id: str, domain: str) -> None:
        from homeassistant.helpers.storage import Store

        self._store = Store(hass, STORE_VERSION, f"{domain}.pv_names.{entry_id}")
        self._left = Store(hass, STORE_VERSION, f"{domain}.pv_names_left.{plant_entry_id}")
        self.applied: dict[str, str] | None = None

    async def async_load(self) -> dict[str, str]:
        if self.applied is None:
            found: dict[str, str] = {}
            for store in (self._left, self._store):
                data = await store.async_load()
                applied = data.get("applied") if isinstance(data, dict) else None
                if isinstance(applied, dict):
                    found.update(
                        (str(device), name) for device, name in applied.items()
                        if isinstance(name, str)
                    )
            self.applied = found
        return self.applied

    async def async_keep(self, applied: dict[str, str]) -> None:
        """Keep only these names; the file goes when there are none."""
        self.applied = dict(applied)
        if applied:
            await self._store.async_save({"applied": self.applied})
        else:
            await self._store.async_remove()
        await self._left.async_remove()

    async def async_leave(self) -> None:
        """Leave the names to the plant's next connection; this one is removed."""
        if applied := await self.async_load():
            await self._left.async_save({"applied": applied})
        await self._store.async_remove()


def can_send_pv_names(hass: Any, modbus_domain: str) -> bool:
    """Whether the installed Sigenergy ESS takes PV string names."""
    return hass.services.has_service(modbus_domain, SERVICE_SET_PV_STRING_NAMES)


async def async_send_pv_names(
    hass: Any,
    store: PvNameStore,
    plant_entry_id: str,
    modbus_domain: str,
    devices: list[PvStringDevice],
    names: dict[str, dict[int, str]],
) -> bool:
    """Send the names that were read; return whether Sigenergy ESS took them.

    An inverter missing from `names` was not read and is left as it is.
    """
    from homeassistant.exceptions import HomeAssistantError
    from homeassistant.helpers import device_registry as dr
    import probatio

    if not can_send_pv_names(hass, modbus_domain):
        return False
    applied = await store.async_load()
    previous, waiting = split_previous_names(devices, set(names), applied)
    data = {"config_entry_id": plant_entry_id, "names": names_to_send(devices, names)}
    if previous:
        data["previous_names"] = previous
    try:
        await hass.services.async_call(
            modbus_domain, SERVICE_SET_PV_STRING_NAMES, data, blocking=True
        )
    except (HomeAssistantError, probatio.Invalid) as err:
        # For example while the plant is not loaded. The next check retries.
        _LOGGER.debug("Sigenergy ESS did not take the PV string names: %s", err)
        return False
    if applied:
        registry = dr.async_get(hass)
        await store.async_keep(
            {key: name for key, name in waiting.items() if registry.async_get(key)}
        )
    return True


async def async_withdraw_pv_names(
    hass: Any, store: PvNameStore, plant_entry_id: str, modbus_domain: str, normalize: Any
) -> None:
    """Give the plant's PV strings their default names; the add-on is removed."""
    from homeassistant.helpers import device_registry as dr

    devices = find_pv_string_devices(
        dr.async_get(hass), plant_entry_id, modbus_domain, normalize
    )
    names: dict[str, dict[int, str]] = {device.serial: {} for device in devices}
    if devices and await async_send_pv_names(
        hass, store, plant_entry_id, modbus_domain, devices, names
    ):
        await store.async_keep({})
    else:
        await store.async_leave()
