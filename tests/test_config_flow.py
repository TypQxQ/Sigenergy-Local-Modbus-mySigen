"""Setup asks for the settings after sign-in; Reconfigure keeps the same ones.

config_flow.py is loaded with small stand-ins for Home Assistant and
probatio, so these run without either installed.
"""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components/sigen_mysigen"
PACKAGE = "sigen_mysigen_flow_pkg"


class _Abort(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class _Marker:
    """vol.Required / vol.Optional: a key that remembers its name."""

    def __init__(self, key, default=None):
        self.schema = key
        self.default = default

    def __hash__(self):
        return hash(self.schema)

    def __eq__(self, other):
        return isinstance(other, _Marker) and other.schema == self.schema


class _Schema:
    def __init__(self, schema):
        self.schema = dict(schema)

    def extend(self, schema):
        extra = schema.schema if isinstance(schema, _Schema) else schema
        return _Schema({**self.schema, **extra})

    def keys(self):
        return [marker.schema for marker in self.schema]


class _ConfigFlow:
    """The parts of Home Assistant's ConfigFlow that the flow uses."""

    def __init_subclass__(cls, domain=None, **kwargs):
        super().__init_subclass__(**kwargs)

    def __init__(self):
        self.unique_id = None
        self.configured: set[str] = set()
        self.suggested: dict = {}

    async def async_set_unique_id(self, unique_id):
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self):
        if self.unique_id in self.configured:
            raise _Abort("already_configured")

    def async_abort(self, reason):
        return {"type": "abort", "reason": reason}

    def async_show_form(self, step_id, data_schema=None, errors=None, **_kwargs):
        return {
            "type": "form", "step_id": step_id,
            "data_schema": data_schema, "errors": errors or {},
        }

    def async_create_entry(self, title, data, options=None):
        return {"type": "create_entry", "title": title, "data": data, "options": options}

    def add_suggested_values_to_schema(self, schema, suggested):
        self.suggested = dict(suggested)
        return schema

    def _get_reconfigure_entry(self):
        return self.reconfigure_entry

    def async_update_reload_and_abort(self, entry, data_updates=None, options=None):
        return {
            "type": "abort", "reason": "reconfigure_successful",
            "data_updates": data_updates, "options": options,
        }


def _module(name, **attrs):
    module = types.ModuleType(name)
    module.__dict__.update(attrs)
    sys.modules[name] = module
    return module


def _anything(*_args, **_kwargs):
    return types.SimpleNamespace(args=_args, kwargs=_kwargs)


def _load_flow():
    _module("awesomeversion", AwesomeVersion=str)
    _module(
        "probatio", Schema=_Schema,
        Required=_Marker, Optional=_Marker,
    )
    _module("homeassistant")
    _module("homeassistant.helpers")
    _module("homeassistant.config_entries", ConfigFlow=_ConfigFlow, ConfigFlowResult=dict)
    _module(
        "homeassistant.const",
        CONF_NAME="name", CONF_PASSWORD="password", CONF_USERNAME="username",
    )
    _module("homeassistant.helpers.aiohttp_client", async_get_clientsession=lambda hass: None)
    _module(
        "homeassistant.helpers.selector",
        **{
            name: _anything
            for name in (
                "BooleanSelector", "NumberSelector", "NumberSelectorConfig",
                "SelectOptionDict", "SelectSelector", "SelectSelectorConfig",
                "TextSelector", "TextSelectorConfig",
            )
        },
        NumberSelectorMode=types.SimpleNamespace(BOX="box"),
        SelectSelectorMode=types.SimpleNamespace(DROPDOWN="dropdown"),
        TextSelectorType=types.SimpleNamespace(PASSWORD="password", EMAIL="email", TEXT="text"),
    )
    _module(
        "homeassistant.loader",
        IntegrationNotFound=Exception, async_get_integration=None,
    )
    package = _module(PACKAGE)
    package.__path__ = []
    for name in ("const", "api", "sign_in"):
        spec = importlib.util.spec_from_file_location(
            f"{PACKAGE}.{name}", COMPONENT / f"{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    _module(f"{PACKAGE}.link", async_link_problem=None)
    spec = importlib.util.spec_from_file_location(
        f"{PACKAGE}.config_flow", COMPONENT / "config_flow.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


config_flow = _load_flow()
const = sys.modules[f"{PACKAGE}.const"]

ACCOUNT = {
    const.CONF_PLANT_ENTRY_ID: "01PLANT",
    const.CONF_REGION: "eu",
    "username": "ha@example.com",
    "password": "secret",
}


def _flow(login_error=None):
    flow = config_flow.MySigenConfigFlow()
    flow.logins = []

    async def no_problem():
        return None

    async def login(*args):
        flow.logins.append(args)
        return login_error

    flow._async_modbus_problem = no_problem
    flow._plants = lambda: {"01PLANT": "Home"}
    flow._async_login_error = login
    return flow


def _run(coro):
    return asyncio.run(coro)


class TestSetupSettings(unittest.TestCase):
    def test_sign_in_leads_to_the_settings_step_not_to_an_entry(self):
        flow = _flow()
        result = _run(flow.async_step_user(dict(ACCOUNT)))
        self.assertEqual(result["type"], "form")
        self.assertEqual(result["step_id"], "settings")
        self.assertEqual(
            result["data_schema"].keys(),
            [const.CONF_SCAN_INTERVAL, const.CONF_ALLOW_CONTROL, const.CONF_ALLOW_GRID_DISCONNECT],
        )
        self.assertEqual(len(flow.logins), 1)

    def test_settings_start_with_safe_defaults(self):
        flow = _flow()
        _run(flow.async_step_user(dict(ACCOUNT)))
        self.assertEqual(
            flow.suggested,
            {
                const.CONF_SCAN_INTERVAL: const.DEFAULT_SCAN_INTERVAL,
                const.CONF_ALLOW_CONTROL: False,
                const.CONF_ALLOW_GRID_DISCONNECT: False,
            },
        )

    def test_the_chosen_settings_are_stored_as_options(self):
        flow = _flow()
        _run(flow.async_step_user(dict(ACCOUNT)))
        result = _run(flow.async_step_settings({
            const.CONF_SCAN_INTERVAL: 45.0,
            const.CONF_ALLOW_CONTROL: True,
            const.CONF_ALLOW_GRID_DISCONNECT: False,
        }))
        self.assertEqual(result["type"], "create_entry")
        self.assertEqual(result["title"], "Home mySigen")
        self.assertEqual(result["data"], ACCOUNT)
        self.assertEqual(
            result["options"],
            {
                const.CONF_SCAN_INTERVAL: 45,
                const.CONF_ALLOW_CONTROL: True,
                const.CONF_ALLOW_GRID_DISCONNECT: False,
            },
        )
        self.assertIsInstance(result["options"][const.CONF_SCAN_INTERVAL], int)
        # The settings step signs in no further.
        self.assertEqual(len(flow.logins), 1)

    def test_a_failed_sign_in_stays_on_the_first_step(self):
        flow = _flow(login_error="invalid_auth")
        result = _run(flow.async_step_user(dict(ACCOUNT)))
        self.assertEqual(result["step_id"], "user")
        self.assertEqual(result["errors"], {"base": "invalid_auth"})

    def test_a_plant_linked_meanwhile_is_not_linked_twice(self):
        flow = _flow()
        _run(flow.async_step_user(dict(ACCOUNT)))
        flow.configured.add("01PLANT")
        with self.assertRaises(_Abort) as caught:
            _run(flow.async_step_settings({
                const.CONF_SCAN_INTERVAL: 30,
                const.CONF_ALLOW_CONTROL: False,
                const.CONF_ALLOW_GRID_DISCONNECT: False,
            }))
        self.assertEqual(caught.exception.reason, "already_configured")


class TestEmailedCode(unittest.TestCase):
    """The real sign-in check against a session that asks for a code."""

    def setUp(self):
        api = self.api = sys.modules[f"{PACKAGE}.api"]
        test = self
        self.sessions, self.saved, self.problem = [], [], None
        self.answers = []

        class Session:
            def __init__(self, http, region, username, password, guard=None):
                self.guard = guard
                self.waiting_for_code = False
                self.refresh_token = None
                self.codes = []
                test.sessions.append(self)

            @property
            def usable(self):
                return self.waiting_for_code or self.refresh_token is not None

            async def async_sign_in(self):
                if self.refresh_token is None:
                    self.waiting_for_code = True
                    raise api.MySigenCodeRequired("secret")

            async def async_submit_code(self, code):
                self.codes.append(code)
                if error := test.answers.pop(0):
                    self.waiting_for_code = not getattr(error, "expired", False)
                    raise error
                self.waiting_for_code, self.refresh_token = False, "token"

            async def async_override_status(self):
                pass

        class Saved:
            def __init__(self, hass, plant):
                self.plant = plant

            async def async_save(self, *args):
                test.saved.append((self.plant, *args))

        async def link(*_args):
            return test.problem

        for name, value in (("MySigenSession", Session), ("SavedSignIn", Saved),
                            ("async_link_problem", link)):
            patcher = patch.object(config_flow, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _flow(self):
        flow = _flow()
        del flow._async_login_error
        flow.hass = types.SimpleNamespace(data={})
        return flow

    def test_setup_asks_for_the_code_and_saves_the_sign_in_at_the_end(self):
        flow = self._flow()
        result = _run(flow.async_step_user(dict(ACCOUNT)))
        self.assertEqual((result["step_id"], result["errors"]), ("code", {}))
        self.answers = [self.api.MySigenCodeError("no", expired=False), None]
        result = _run(flow.async_step_code({"code": "111111"}))
        self.assertEqual((result["step_id"], result["errors"]), ("code", {"base": "invalid_code"}))
        result = _run(flow.async_step_code({"code": " 123 456"}))
        self.assertEqual(result["step_id"], "settings")
        self.assertEqual(self.sessions[0].codes, ["111111", "123456"])
        self.assertEqual((len(self.sessions), self.saved), (1, []))
        result = _run(flow.async_step_settings({
            const.CONF_SCAN_INTERVAL: 30, const.CONF_ALLOW_CONTROL: False,
            const.CONF_ALLOW_GRID_DISCONNECT: False}))
        # The sign-in goes to its own store, never into the entry.
        self.assertEqual(result["data"], ACCOUNT)
        self.assertEqual(self.saved, [("01PLANT", "eu", "ha@example.com", "token")])

    def test_an_expired_code_goes_back_and_a_new_try_signs_in_anew(self):
        flow = self._flow()
        _run(flow.async_step_user(dict(ACCOUNT)))
        self.answers = [self.api.MySigenCodeError("old", expired=True)]
        result = _run(flow.async_step_code({"code": "1"}))
        self.assertEqual((result["step_id"], result["errors"]), ("user", {"base": "code_expired"}))
        self.assertNotIn("password", flow.suggested)
        self.assertEqual(_run(flow.async_step_user(dict(ACCOUNT)))["step_id"], "code")
        self.assertEqual(len(self.sessions), 2)

    def test_the_wrong_plant_after_the_code_needs_no_second_code(self):
        flow = self._flow()
        _run(flow.async_step_user(dict(ACCOUNT)))
        self.answers, self.problem = [None], "station_mismatch"
        result = _run(flow.async_step_code({"code": "1"}))
        self.assertEqual((result["step_id"], result["errors"]), ("user", {"base": "station_mismatch"}))
        self.problem = None
        self.assertEqual(_run(flow.async_step_user(dict(ACCOUNT)))["step_id"], "settings")
        self.assertEqual(len(self.sessions), 1)

    def test_sign_in_again_and_reconfigure_ask_for_the_code_too(self):
        flow = self._flow()
        flow._get_reauth_entry = lambda: types.SimpleNamespace(
            entry_id="01ENTRY", data=dict(ACCOUNT), options={})
        guard = self.api.SignInGuard(refusal=self.api.MySigenCodeRequired("sent", 300))
        flow.hass.data = {const.DOMAIN: {"01ENTRY_sign_in": guard}}
        self.assertEqual(
            _run(flow.async_step_reauth_confirm({"password": "new"}))["step_id"], "code")
        # The code emailed to the running connection can be used.
        self.assertIs(self.sessions[0].guard.refusal, guard.refusal)
        self.assertIsNot(self.sessions[0].guard, guard)
        # When mySigen refuses it as too old, the next try gets a new one.
        self.answers = [self.api.MySigenCodeError("old", expired=True), None]
        result = _run(flow.async_step_code({"code": "1"}))
        self.assertEqual(result["step_id"], "reauth_confirm")
        _run(flow.async_step_reauth_confirm({"password": "new"}))
        self.assertIsNone(self.sessions[1].guard)
        result = _run(flow.async_step_code({"code": "2"}))
        self.assertEqual(result["data_updates"], {"password": "new"})
        self.assertEqual(len(self.saved), 1)

        flow = self._flow()
        flow.reconfigure_entry = types.SimpleNamespace(data=dict(ACCOUNT), options={})
        form = {"username": "other@example.com", const.CONF_SCAN_INTERVAL: 45,
                const.CONF_ALLOW_CONTROL: True, const.CONF_ALLOW_GRID_DISCONNECT: False}
        self.assertEqual(_run(flow.async_step_reconfigure(form))["step_id"], "code")
        self.answers = [None]
        result = _run(flow.async_step_code({"code": "1"}))
        self.assertEqual(result["data_updates"]["username"], "other@example.com")
        self.assertEqual(result["options"][const.CONF_SCAN_INTERVAL], 45)
        self.assertEqual(self.saved[-1], ("01PLANT", "eu", "other@example.com", "token"))


class TestReconfigureSettings(unittest.TestCase):
    def _entry(self, **options):
        return types.SimpleNamespace(data=dict(ACCOUNT), options=options)

    def test_reconfigure_offers_the_same_settings(self):
        flow = _flow()
        flow.reconfigure_entry = self._entry(scan_interval=20, allow_control=True)
        result = _run(flow.async_step_reconfigure())
        self.assertEqual(
            result["data_schema"].keys(),
            [
                "username", "password", const.CONF_SCAN_INTERVAL,
                const.CONF_ALLOW_CONTROL, const.CONF_ALLOW_GRID_DISCONNECT,
                const.CONF_ENTITY_NAME_LANGUAGE,
            ],
        )
        # Following Sigenergy ESS is the default, also for older entries.
        self.assertEqual(flow.suggested[const.CONF_ENTITY_NAME_LANGUAGE], "plant")
        self.assertEqual(flow.suggested[const.CONF_SCAN_INTERVAL], 20)
        self.assertIs(flow.suggested[const.CONF_ALLOW_CONTROL], True)
        self.assertIs(flow.suggested[const.CONF_ALLOW_GRID_DISCONNECT], False)

    def test_reconfigure_stores_settings_the_same_way(self):
        flow = _flow()
        flow.reconfigure_entry = self._entry(scan_interval=20, other="kept")
        result = _run(flow.async_step_reconfigure({
            "username": ACCOUNT["username"],
            const.CONF_SCAN_INTERVAL: 60.0,
            const.CONF_ALLOW_CONTROL: True,
            const.CONF_ALLOW_GRID_DISCONNECT: True,
            const.CONF_ENTITY_NAME_LANGUAGE: "sv",
        }))
        self.assertEqual(result["reason"], "reconfigure_successful")
        self.assertEqual(
            result["options"],
            {
                "other": "kept",
                const.CONF_SCAN_INTERVAL: 60,
                const.CONF_ALLOW_CONTROL: True,
                const.CONF_ALLOW_GRID_DISCONNECT: True,
                const.CONF_ENTITY_NAME_LANGUAGE: "sv",
            },
        )
        # Same account and password: no new sign-in.
        self.assertEqual(flow.logins, [])


class TestNameLanguage(unittest.TestCase):
    def test_choice_and_plant(self):
        name = const.name_language
        # Following the plant: its language, or the server's when it has none.
        self.assertEqual(name("plant", "de"), "de")
        self.assertIsNone(name("plant", "auto"))
        self.assertIsNone(name("plant", None))
        # Automatic is the server language, whatever the plant uses.
        self.assertIsNone(name("auto", "de"))
        # A fixed language wins over the plant's.
        self.assertEqual(name("sv", "de"), "sv")
        # An older entry without the option, or an unknown value, follows the plant.
        self.assertEqual(name(None, "fi"), "fi")
        self.assertEqual(name("xx", "fi"), "fi")

    def test_an_unknown_choice_is_stored_as_following_the_plant(self):
        flow = _flow()
        flow.reconfigure_entry = types.SimpleNamespace(data=dict(ACCOUNT), options={})
        result = _run(flow.async_step_reconfigure({
            "username": ACCOUNT["username"],
            const.CONF_SCAN_INTERVAL: 30,
            const.CONF_ALLOW_CONTROL: False,
            const.CONF_ALLOW_GRID_DISCONNECT: False,
            const.CONF_ENTITY_NAME_LANGUAGE: "xx",
        }))
        self.assertEqual(result["options"][const.CONF_ENTITY_NAME_LANGUAGE], "plant")


if __name__ == "__main__":
    unittest.main()
