"""Exercise the add-on's imports, forms and action schemas on Home Assistant.

Run with Home Assistant Core installed and the repository root on the path:

    PYTHONPATH=. python tests/ha_dependency_smoke.py

It imports every module, builds each config flow form, serializes it the way
Home Assistant's flow view does, and validates the action schemas. It also
hands the six grid sensors over to Sigenergy ESS on real registries, and checks
that a setting without a value says why. It does not start Home Assistant or
contact mySigen.
"""
from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
import tempfile
from types import MappingProxyType, SimpleNamespace

import probatio
from homeassistant import loader
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)

PACKAGE = "custom_components.sigen_mysigen"
COMPONENT = Path(__file__).resolve().parents[1] / "custom_components/sigen_mysigen"


def form_field_names(form):
    """Serialize fields with the same serializer as Home Assistant's flow view."""
    assert form["type"] == "form", form
    fields = probatio.to_field_list(form["data_schema"], custom_serializer=cv.custom_serializer)
    return {field["name"] for field in fields}


def rejects(schema, value):
    try:
        schema(value)
    except probatio.Invalid:
        return True
    return False


def config_entry(domain, entry_id, title, data):
    return ConfigEntry(
        domain=domain, entry_id=entry_id, title=title, data=data, options={}, version=1,
        minor_version=1, source="user", unique_id=entry_id, discovery_keys=MappingProxyType({}),
        subentries_data=None,
    )


async def check_grid_sensor_handover(hass):
    """Notice first, removal only when confirmed, and no sensors on a new connection."""
    const = importlib.import_module(f"{PACKAGE}.const")
    sensor = importlib.import_module(f"{PACKAGE}.sensor")
    grid = importlib.import_module(f"{PACKAGE}.grid_sensors")
    repairs = importlib.import_module(f"{PACKAGE}.repairs")
    six = set(grid.GRID_SENSORS)
    registry = er.async_get(hass)

    plant = config_entry("sigen", "01PLANT", "Plant", {})
    hass.config_entries._entries[plant.entry_id] = plant
    for key in grid.GRID_SENSORS.values():
        registry.async_get_or_create(
            "sensor", "sigen", f"01PLANT_plant_{key}", config_entry=plant,
            suggested_object_id=f"sigen_{key}",
            disabled_by=er.RegistryEntryDisabler.INTEGRATION,
        )
    values = {
        key: 230.0 if key.endswith("voltage") else 4.0 for key in grid.GRID_SENSORS.values()
    }
    modbus = SimpleNamespace(last_update_success=True, data={"plant": {}})
    hass.data["sigen"] = {"01PLANT": {"coordinator": modbus}}
    gateway = SimpleNamespace(
        values={**{f"voltage_{p}": 231.0 for p in "abc"}, **{f"current_{p}": 4.1 for p in "abc"}},
        texts={},
    )

    async def set_up(entry):
        """Run the sensor platform and register what it adds, as Home Assistant does."""
        listeners, added = [], []
        coordinator = SimpleNamespace(
            hass=hass, config_entry=entry, has_gateway=True, gateway_seen_before=False,
            has_dc_charger=False, has_ac_charger=False, smart_loads=(),
            modules=SimpleNamespace(modules=()), data=SimpleNamespace(gateway=gateway),
            async_add_listener=lambda update: listeners.append(update) or (lambda: None),
        )
        entry.runtime_data = coordinator
        await sensor.async_setup_entry(hass, entry, added.extend)
        for entity in added:
            registry.async_get_or_create(
                "sensor", const.DOMAIN, entity.unique_id, config_entry=entry
            )
        return listeners, {entity.unique_id.removeprefix(f"{entry.entry_id}_") for entity in added}

    def new_entry(entry_id):
        entry = config_entry(const.DOMAIN, entry_id, "My plant", {const.CONF_PLANT_ENTRY_ID: "01PLANT"})
        hass.config_entries._entries[entry.entry_id] = entry
        return entry

    def notice(entry):
        return ir.async_get(hass).async_get_issue(const.DOMAIN, grid.issue_id(entry))

    # Without Modbus readings the six stay, and there is no notice.
    entry = new_entry("01OLD")
    listeners, keys = await set_up(entry)
    assert six <= keys
    listeners[0]()
    assert notice(entry) is None

    # The firmware is updated: the notice names all twelve, and nothing goes yet.
    modbus.data["plant"] = values
    listeners[0]()
    issue = notice(entry)
    assert issue.is_fixable and issue.translation_placeholders["sensors"].count(" → ") == 6
    assert "sensor.sigen_plant_grid_sensor_phase_a_voltage" in issue.translation_placeholders["sensors"]
    _, keys = await set_up(entry)
    assert six <= keys

    # Keeping them ignores the notice, and it stays ignored when raised again,
    # as after a restart. Even with all six disabled they are not removed.
    fix = await repairs.async_create_fix_flow(hass, issue.issue_id, issue.data)
    fix.hass, fix.context = hass, {"issue_id": issue.issue_id}
    fix.flow_id, fix.handler = "keep", const.DOMAIN
    assert (await fix.async_step_keep({}))["reason"] == "sensors_kept"
    listeners, _ = await set_up(entry)
    listeners[0]()
    assert notice(entry).dismissed_version is not None
    ids = [
        registry.async_get_entity_id("sensor", const.DOMAIN, f"{entry.entry_id}_{key}")
        for key in six
    ]
    for entity_id in ids:
        registry.async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await set_up(entry)
    assert all(registry.async_get(entity_id) for entity_id in ids)
    assert not entry.data.get(const.CONF_GRID_SENSORS_IN_MODBUS)
    for entity_id in ids:
        registry.async_update_entity(entity_id, disabled_by=None)

    # Removing takes exactly the six, and they do not come back.
    before = {e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    fix = await repairs.async_create_fix_flow(hass, issue.issue_id, issue.data)
    fix.hass, fix.context = hass, {"issue_id": issue.issue_id}
    fix.flow_id, fix.handler = "fix", const.DOMAIN
    menu = await fix.async_step_init()
    assert menu["type"] == "menu" and list(menu["menu_options"]) == ["remove", "keep"]
    assert menu["description_placeholders"] == issue.translation_placeholders
    assert six <= {uid.removeprefix("01OLD_") for uid in before}
    assert (await fix.async_step_remove({}))["type"] == "create_entry"
    after = {e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert before - after == {f"01OLD_{key}" for key in six}
    modbus.data["plant"] = {}
    _, keys = await set_up(entry)
    assert not six & keys and "gateway_grid_voltage_max_a" in keys

    # A new connection on such a plant never gets them, and shows no notice.
    modbus.data["plant"] = values
    entry = new_entry("01NEW")
    listeners, keys = await set_up(entry)
    listeners[0]()
    assert not six & keys and "gateway_model" in keys
    assert notice(entry) is None


async def check_unknown_reasons(hass):
    """Both settings stay available without a value, so the reason shows."""
    coordinator_module = importlib.import_module(f"{PACKAGE}.coordinator")
    switch = importlib.import_module(f"{PACKAGE}.switch")
    number = importlib.import_module(f"{PACKAGE}.number")
    api = importlib.import_module(f"{PACKAGE}.api")
    base = coordinator_module.MySigenCoordinator
    entry = hass.config_entries.async_get_entry("01OLD")

    answers = {}

    def reader(name):
        async def read():
            if isinstance(answers.get(name), Exception):
                raise answers[name]
            return answers.get(name)
        return read

    coordinator = SimpleNamespace(
        hass=hass, config_entry=entry, last_update_success=True, setting_problems={},
        battery_export=None, peak_shaving=None, allow_control=True, _modes_due=False,
        allow_grid_disconnect=False,
        session=SimpleNamespace(**{
            f"async_{name}": reader(name) for name in (
                "battery_export", "peak_shaving", "current_mode", "grid_current_limit",
                "ai_settings",
            )
        }),
    )
    coordinator.missing_reason = lambda name: base.missing_reason(coordinator, name)
    export = switch.BatteryExport(coordinator, "battery_export")
    limit = number.PeakShavingLimit(coordinator, "peak_shaving_limit")

    def shown():
        assert export.available and limit.available
        return tuple(
            entity.extra_state_attributes.get("unknown_reason") for entity in (export, limit)
        )

    assert shown() == ("not_read_yet", "not_read_yet")
    answers.update(
        battery_export=api.MySigenPermissionError("no"), peak_shaving=api.MySigenConnectionError("x")
    )
    await base._async_read_settings_locked(coordinator)
    assert shown() == ("not_allowed", "read_failed")
    answers.update(battery_export=None, peak_shaving=api.PeakShaving({"controlMode": 1}))
    await base._async_read_settings_locked(coordinator)
    assert shown() == ("not_reported", "no_time_slot")
    assert export.is_on is None and limit.native_value is None
    answers.update(
        battery_export=api.BatteryExport(limited=False, limited_in_effect=False),
        peak_shaving=api.PeakShaving({"controlMode": 1, "settingList": [{"peakPower": 5}]}),
    )
    await base._async_read_settings_locked(coordinator)
    assert shown() == (None, None)
    assert export.is_on is True and limit.native_value == 5


async def check_solar_priority(hass):
    """The dropdown follows the profile, and is unavailable without both devices."""
    coordinator_module = importlib.import_module(f"{PACKAGE}.coordinator")
    select = importlib.import_module(f"{PACKAGE}.select")
    api = importlib.import_module(f"{PACKAGE}.api")
    base = coordinator_module.MySigenCoordinator
    asked = []

    def device(code, priority):
        return {"loadsType": 1, "sgDeviceType": code, "priority": priority}

    class Session:
        def __getattr__(self, name):
            async def read():
                asked.append(name)
                if name == "async_solar_priority":
                    return api.parse_solar_priority({"pvPriority": profile})
                return None
            return read

    coordinator = SimpleNamespace(
        command_lock=asyncio.Lock(), rate_limit_wait=0, has_dc_charger=True, has_ac_charger=False,
        allow_control=False, soc_range=(0, 100), session=Session(), last_update_success=True,
        config_entry=SimpleNamespace(
            entry_id="01DC", data={importlib.import_module(f"{PACKAGE}.const").CONF_PLANT_ENTRY_ID: "x"}
        ),
        hass=hass, solar_priority=None, _charger_failures=0,
    )
    entity = select.SolarPrioritySelect(coordinator, "solar_priority")
    profile = [device(4, 1), device(5, 2)]
    await base._async_read_charger(coordinator)
    assert "async_solar_priority" not in asked and not entity.available
    coordinator.allow_control = True
    await base._async_read_charger(coordinator)
    assert entity.available and entity.current_option == "dc_charger"
    assert entity.extra_state_attributes == {"device_order": [5, 4]}
    profile = [device(4, 1)]
    await base._async_read_charger(coordinator)
    assert not entity.available


async def check_profiles_and_grid_charging(hass):
    """Profiles show by name and are listed again when new; the power is kept."""
    coordinator_module = importlib.import_module(f"{PACKAGE}.coordinator")
    select = importlib.import_module(f"{PACKAGE}.select")
    number = importlib.import_module(f"{PACKAGE}.number")
    api = importlib.import_module(f"{PACKAGE}.api")
    base = coordinator_module.MySigenCoordinator
    entry = hass.config_entries.async_get_entry("01OLD")
    listed = []

    class Coordinator:
        _modes_due = base._modes_due
        operating_mode = base.operating_mode
        ac_grid_power = base.ac_grid_power
        remember_ac_grid_power = base.remember_ac_grid_power
        publish_ac_charge_mode = base.publish_ac_charge_mode
        set_option = base.set_option
        _keep_mode_choices = base._keep_mode_choices

        def async_update_listeners(self):
            pass

    async def choices():
        listed.append(1)
        return api.ModeChoices(frozenset({0, 1, 9}), profiles)

    async def current():
        return mode

    async def nothing():
        return None

    coordinator = Coordinator()
    coordinator.__dict__.update(
        hass=hass, config_entry=entry, last_update_success=True, setting_problems={},
        allow_control=True, allow_grid_disconnect=False, available_modes=frozenset(),
        custom_profiles={}, _modes_read_at=float("-inf"), current_mode=None, ac_charge_mode=None,
        session=SimpleNamespace(
            async_mode_choices=choices, async_current_mode=current, async_battery_export=nothing,
            async_peak_shaving=nothing, async_grid_current_limit=nothing, async_ai_settings=nothing,
        ),
    )
    entity = select.OperatingMode(coordinator, "operating_mode")
    profiles, mode = {"Winter": 31}, api.CurrentMode(9, 31)
    await base._async_read_settings_locked(coordinator)
    assert entity.available and entity.current_option == "Winter"
    assert entity.options == ["sigen_ai", "max_self_consumption", "Winter"]
    await base._async_read_settings_locked(coordinator)
    assert len(listed) == 1
    # A profile made in the app since: shown without its name until listed.
    profiles, mode = {"Winter": 31, "New": 40}, api.CurrentMode(9, 40)
    await base._async_read_settings_locked(coordinator)
    assert entity.current_option == "custom_profile" and "custom_profile" in entity.options
    await base._async_read_settings_locked(coordinator)
    assert entity.current_option == "New" and len(listed) == 2

    power = number.AcMaxGridPower(coordinator, "ac_charger_max_grid_power")
    assert not power.available
    for grid_on, given, shown in ((False, 0.0, None), (True, 7.4, 7.4), (False, 0.0, 7.4)):
        coordinator.publish_ac_charge_mode(api.AcChargeMode(
            {"chargeMode": 1, "enableFromGrid": grid_on, "maxPowerFromGrid": given}))
        assert power.available and power.native_value == shown


async def check_module_devices(hass):
    """Modules move from the plant's entry to the add-on's with everything kept."""
    addon = importlib.import_module(PACKAGE)
    const = importlib.import_module(f"{PACKAGE}.const")
    modules = importlib.import_module(f"{PACKAGE}.modules")
    devices, entities = dr.async_get(hass), er.async_get(hass)
    plant = config_entry("sigen", "01PLANTM", "Plant", {})
    entry = config_entry(const.DOMAIN, "01MODULES", "My plant", {const.CONF_PLANT_ENTRY_ID: "01PLANTM"})
    for item in (plant, entry):
        hass.config_entries._entries[item.entry_id] = item
    inverter = devices.async_get_or_create(
        config_entry_id="01PLANTM", identifiers={("sigen", "01PLANTM_inverter")},
        name="Sigen Inverter", serial_number="INV1",
    )

    def identifiers(serial):
        return {(const.DOMAIN, modules.module_identifier("01MODULES", serial))}

    def make_old(serial):
        device = devices.async_get_or_create(
            config_entry_id="01PLANTM", identifiers=identifiers(serial),
            name=f"Sigen battery module {serial}", via_device_id=inverter.id,
        )
        entity = entities.async_get_or_create(
            "sensor", const.DOMAIN, f"01MODULES_battery_{serial}_soc", config_entry=entry,
            device_id=device.id, suggested_object_id=f"module_{serial}_soc_mysigen",
        )
        return device, entity

    def owned(entry_id):
        return {device.id for device in dr.async_entries_for_config_entry(devices, entry_id)}

    old = {serial: make_old(serial) for serial in ("A", "B")}
    first, entity = old["A"]
    devices.async_update_device(first.id, name_by_user="Bottom")
    entities.async_update_entity(entity.entity_id, new_entity_id="sensor.my_own_id")
    addon._take_over_module_devices(hass, entry, "01PLANTM")
    await hass.async_block_till_done()
    assert owned("01PLANTM") == {inverter.id}
    assert owned("01MODULES") == {device.id for device, _ in old.values()}

    # The normal registration finds the moved ones and changes nothing else.
    listed = [SimpleNamespace(serial=s, position=s, inverter_serial="INV1") for s in ("A", "B")]
    coordinator = SimpleNamespace(
        modules=SimpleNamespace(modules=listed, data={modules.INFO: {}}), module_devices={})
    addon._remove_old_devices(hass, entry, tuple(listed))
    await addon._async_place_module_devices(hass, entry, coordinator, "en")
    await hass.async_block_till_done()
    moved = devices.async_get(first.id)
    assert coordinator.module_devices["A"].id == first.id
    assert (moved.name_by_user, moved.via_device_id) == ("Bottom", inverter.id)
    kept = entities.async_get("sensor.my_own_id")
    assert (kept.id, kept.device_id) == (entity.id, first.id)

    # An older version ran in between and made a second device for A.
    duplicate, _ = make_old("A")
    assert duplicate.id != first.id
    entities.async_update_entity("sensor.my_own_id", device_id=duplicate.id)
    addon._take_over_module_devices(hass, entry, "01PLANTM")
    await hass.async_block_till_done()
    assert devices.async_get(duplicate.id) is None and entities.async_get("sensor.my_own_id")

    # No modules listed is taken as a fault; a list without B removes B.
    addon._remove_old_devices(hass, entry, ())
    assert len(owned("01MODULES")) == 2
    addon._remove_old_devices(hass, entry, tuple(listed[:1]))
    assert owned("01MODULES") == {first.id}

    # Home Assistant itself removes the rest with the entry, not the inverter.
    devices.async_clear_config_entry("01MODULES")
    assert not owned("01MODULES") and devices.async_get(inverter.id)


async def check_pv_string_names(hass):
    """Names are handed to Sigenergy ESS; no device is renamed here."""
    addon = importlib.import_module(PACKAGE)
    const = importlib.import_module(f"{PACKAGE}.const")
    api = importlib.import_module(f"{PACKAGE}.api")
    pv_names = importlib.import_module(f"{PACKAGE}.pv_names")
    coordinator_module = importlib.import_module(f"{PACKAGE}.coordinator")
    devices = dr.async_get(hass)
    plant = config_entry("sigen", "01PLANTP", "Plant", {})
    entry = config_entry(const.DOMAIN, "01PVNAMES", "My plant", {const.CONF_PLANT_ENTRY_ID: "01PLANTP"})
    for item in (plant, entry):
        hass.config_entries._entries[item.entry_id] = item
    strings = {}
    for serial in ("inv1", "inv2"):
        inverter = devices.async_get_or_create(
            config_entry_id="01PLANTP", identifiers={("sigen", f"01PLANTP_{serial}")},
            name=serial, serial_number=serial,
        )
        strings[serial] = devices.async_get_or_create(
            config_entry_id="01PLANTP", identifiers={("sigen", f"01PLANTP_{serial}_pv1")},
            name=f"{serial} PV1", via_device_id=inverter.id,
        ).id
        # As a version before 0.2.0b5 left it.
        devices.async_update_device(strings[serial], name_by_user=f"Old {serial}")
    earlier = {strings["inv1"]: "Old inv1", strings["inv2"]: "Old inv2", "gone": "Old"}
    store = pv_names.PvNameStore(hass, "01PVNAMES", "01PLANTP", const.DOMAIN)
    await store._store.async_save({"applied": earlier, "offered": earlier})

    reads = []

    async def read_names(serial):
        reads.append(serial)
        if serial == "INV2" and len(reads) < 3:
            raise api.MySigenConnectionError("no answer")
        return {1: "Rear roof"}

    coordinator = SimpleNamespace(
        hass=hass, config_entry=entry, pv_name_store=store, pv_name_counts={},
        pv_names_taken=None, session=SimpleNamespace(async_pv_names=read_names))

    async def update():
        await coordinator_module.MySigenCoordinator.async_update_pv_names(coordinator)

    # A Sigenergy ESS without the action: nothing is read, nothing forgotten.
    await update()
    assert not reads and coordinator.pv_names_taken is False
    assert await store.async_load() == earlier

    calls, refuse = [], True

    async def set_names(call):
        if refuse:
            raise ServiceValidationError("not loaded")
        calls.append(dict(call.data))

    # An action that takes other fields refuses the call without harm.
    hass.services.async_register(
        "sigen", "set_pv_string_names", set_names, schema=probatio.Schema({"other": str}))
    await update()
    assert coordinator.pv_names_taken is False and store.applied == earlier
    hass.services.async_register("sigen", "set_pv_string_names", set_names)
    await update()
    assert coordinator.pv_names_taken is False and store.applied == earlier

    # Only the inverter that was read hands its earlier name over.
    refuse, reads[:] = False, []
    await update()
    assert coordinator.pv_names_taken and calls.pop() == {
        "config_entry_id": "01PLANTP", "names": {"inv1": {1: "Rear roof"}},
        "previous_names": {"inv1": {1: "Old inv1"}},
    }
    fresh = pv_names.PvNameStore(hass, "01PVNAMES", "01PLANTP", const.DOMAIN)
    assert await fresh.async_load() == {strings["inv2"]: "Old inv2"}
    await update()
    assert calls.pop()["previous_names"] == {"inv2": {1: "Old inv2"}}
    await update()
    assert "previous_names" not in calls.pop()
    fresh = pv_names.PvNameStore(hass, "01PVNAMES", "01PLANTP", const.DOMAIN)
    assert await fresh.async_load() == {}

    # Refused while the connection is removed: the plant's next one gets them.
    await fresh.async_keep({strings["inv1"]: "Old inv1"})
    refuse = True
    await addon.async_remove_entry(hass, entry)
    following = pv_names.PvNameStore(hass, "01NEXT", "01PLANTP", const.DOMAIN)
    assert await following.async_load() == {strings["inv1"]: "Old inv1"}
    refuse = False
    await following.async_keep({})
    following = pv_names.PvNameStore(hass, "01NEXT", "01PLANTP", const.DOMAIN)
    assert await following.async_load() == {}

    # Removing the connection asks for the default names.
    await addon.async_remove_entry(hass, entry)
    assert calls.pop() == {"config_entry_id": "01PLANTP", "names": {"inv1": {}, "inv2": {}}}
    # The devices are Sigenergy ESS's to rename, so these are untouched.
    assert {devices.async_get(i).name_by_user for i in strings.values()} == {"Old inv1", "Old inv2"}
    hass.services.async_remove("sigen", "set_pv_string_names")


async def check_saved_sign_in(hass, folder):
    """Kept in a private file, for one account only, and gone when removed."""
    sign_in = importlib.import_module(f"{PACKAGE}.sign_in")
    saved = sign_in.SavedSignIn(hass, "01PLANT")
    assert await saved.async_load("eu", "a") is None
    await saved.async_save("eu", "a", "token")
    path = Path(folder) / ".storage/sigen_mysigen.sign_in.01PLANT"
    assert path.stat().st_mode & 0o077 == 0
    again = sign_in.SavedSignIn(hass, "01PLANT")
    assert await again.async_load("eu", "a") == "token"
    assert await again.async_load("eu", "b") is None
    await again.async_remove()
    assert not path.exists()


async def main():
    # Every module must import; a missing dependency shows up here.
    for path in sorted(COMPONENT.glob("*.py")):
        name = PACKAGE if path.stem == "__init__" else f"{PACKAGE}.{path.stem}"
        importlib.import_module(name)

    addon = importlib.import_module(PACKAGE)
    flow_module = importlib.import_module(f"{PACKAGE}.config_flow")
    const = importlib.import_module(f"{PACKAGE}.const")

    account = {
        const.CONF_PLANT_ENTRY_ID: "01PLANT", const.CONF_REGION: "eu",
        "username": "ha@example.invalid", "password": "secret",
    }
    entry = SimpleNamespace(data=account, options={})

    flow = flow_module.MySigenConfigFlow()
    flow.flow_id = "mysigen-smoke"
    flow.handler = const.DOMAIN
    flow.context = {}

    async def no_problem():
        return None

    flow._async_modbus_problem = no_problem
    flow._plants = lambda: {"01PLANT": "Sigen Plant"}
    flow._get_reconfigure_entry = lambda: entry
    flow._get_reauth_entry = lambda: entry

    assert form_field_names(await flow.async_step_user()) == {
        const.CONF_PLANT_ENTRY_ID, const.CONF_REGION, "username", "password",
    }
    assert form_field_names(await flow.async_step_settings()) == {
        const.CONF_SCAN_INTERVAL, const.CONF_ALLOW_CONTROL, const.CONF_ALLOW_GRID_DISCONNECT,
    }
    assert form_field_names(await flow.async_step_reauth_confirm()) == {"password"}
    flow._account = ("eu", "ha@example.invalid", "secret")
    assert form_field_names(await flow.async_step_code()) == {"code"}
    assert form_field_names(await flow.async_step_reconfigure()) == {
        "username", "password", const.CONF_SCAN_INTERVAL, const.CONF_ALLOW_CONTROL,
        const.CONF_ALLOW_GRID_DISCONNECT, const.CONF_ENTITY_NAME_LANGUAGE,
    }

    # The actions validate and coerce as Home Assistant will call them.
    start = addon._START_SCHEMA
    assert start({"mode": "charging", "duration": "60"})["duration"] == 60
    assert start({"mode": "charging", "duration": 1440, "power_limit": "3.5"})["power_limit"] == 3.5
    assert rejects(start, {"mode": "charging", "duration": 0})
    assert rejects(start, {"mode": "charging", "duration": 1441})
    assert rejects(start, {"mode": "turbo", "duration": 60})
    assert rejects(start, {"mode": "charging", "duration": 60, "power_limit": 0})
    assert addon._CANCEL_SCHEMA({}) == {}
    assert addon._CANCEL_SCHEMA({"config_entry_id": "01ENTRY"}) == {"config_entry_id": "01ENTRY"}

    with tempfile.TemporaryDirectory() as folder:
        hass = HomeAssistant(folder)
        loader.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        dr.async_setup(hass)
        await dr.async_load(hass)
        await er.async_load(hass)
        await ir.async_load(hass)
        await check_grid_sensor_handover(hass)
        await check_unknown_reasons(hass)
        await check_solar_priority(hass)
        await check_profiles_and_grid_charging(hass)
        await check_saved_sign_in(hass, folder)
        await check_module_devices(hass)
        await check_pv_string_names(hass)
        await hass.async_stop(force=True)
    print("Add-on imports, forms and action schemas pass on Home Assistant")


if __name__ == "__main__":
    asyncio.run(main())
