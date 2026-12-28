"""Settings that stay until changed: operating mode, battery export, peak shaving."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from test_api_login import _Response, api
from test_control import STATION, _Http, control

# Shapes as the dev plant returned them (values not personal).
MODES = {"defaultWorkingModes": [
    {"label": "Maximum Self-Powered", "value": "0"}, {"label": "Sigen AI Mode", "value": "1"},
    {"label": "TOU", "value": "2"}, {"label": "Fully Fed to Grid", "value": "5"},
    {"label": "Remote EMS Mode", "value": "7"}, {"label": "Custom Operation Mode", "value": "9"},
], "energyProfileItems": []}
EXPORT = {"currentEnable": False, "ownerSetEnable": False, "installerSetEnable": None,
          "nearModify": False}
# A plant with an installer limit and no owner limit (shape as in sigenergy2mqtt).
GRID_CURRENT = {"enable": True, "currentLimitation": "25.0", "ownerSetLimitation": "",
                "installerSetLimitation": "25.0"}
# As the development plant answered: no limit set at all.
NO_GRID_CURRENT = {"enable": False, "currentLimitation": "", "ownerSetLimitation": "",
                   "installerSetLimitation": ""}
PEAK = {"controlMode": 1, "shavingSOC": 15.0, "settingList": [
    {"whichDay": "1,2,3,4,5,6,7", "startTime": "00:00", "endTime": "24:00", "peakPower": 13.0}]}


class TestParsing(unittest.TestCase):
    def test_modes_and_current_mode(self):
        self.assertEqual(api.parse_available_modes(MODES), frozenset({0, 1, 2, 5, 7, 9}))
        self.assertEqual(
            api.parse_current_mode({"currentMode": 1, "currentProfileId": -1}), api.CurrentMode(1))
        self.assertEqual(
            api.parse_current_mode({"currentMode": "9", "currentProfileId": "31"}),
            api.CurrentMode(9, 31))
        self.assertEqual(api.parse_current_mode({"currentMode": 9}), api.CurrentMode(9))
        for bad in (None, {}, {"currentMode": None}, {"currentMode": True}, {"currentMode": "x"}):
            self.assertIsNone(api.parse_current_mode(bad))
        self.assertEqual(api.parse_available_modes({"defaultWorkingModes": "x"}), frozenset())

    def test_custom_profiles(self):
        self.assertEqual(api.parse_custom_profiles(MODES), {})
        rows = [
            {"name": " Winter ", "profileId": 31}, {"name": "Same", "profileId": "5"},
            {"name": "Same", "profileId": 6}, {"name": "sigen_ai", "profileId": 7},
            {"name": "", "profileId": 8}, {"name": "No ID"}, {"name": "Minus", "profileId": -1}, "x",
        ]
        # Names that could be mixed up get their ID added.
        self.assertEqual(api.parse_custom_profiles({"energyProfileItems": rows}), {
            "Winter": 31, "Same (5)": 5, "Same (6)": 6, "sigen_ai (7)": 7})
        # A label made up here never hides a profile really called that.
        rows = [{"name": "Same", "profileId": 5}, {"name": "Same", "profileId": 6},
                {"name": "Same (5)", "profileId": 7}]
        self.assertEqual(api.parse_custom_profiles({"energyProfileItems": rows}), {
            "Same (5) (5)": 5, "Same (6)": 6, "Same (5)": 7})
        for bad in (None, {}, {"energyProfileItems": None}):
            self.assertEqual(api.parse_custom_profiles(bad), {})

    def test_battery_export(self):
        # mySigen stores a limitation: false means export is allowed.
        export = api.parse_battery_export(EXPORT)
        self.assertEqual((export.allowed, export.allowed_in_effect, export.installer),
                         (True, True, None))
        blocked = api.parse_battery_export({**EXPORT, "ownerSetEnable": True, "currentEnable": True})
        self.assertEqual((blocked.allowed, blocked.allowed_in_effect), (False, False))
        unknown = api.parse_battery_export({**EXPORT, "currentEnable": None})
        self.assertIsNone(unknown.allowed_in_effect)
        # Never set by the owner: allowed by them, and in_effect says what applies.
        for effective in (False, True):
            unset = api.parse_battery_export(
                {**EXPORT, "ownerSetEnable": None, "currentEnable": effective})
            self.assertEqual((unset.allowed, unset.allowed_in_effect), (True, not effective))
        for bad in (None, {}, {"ownerSetEnable": None}, {"ownerSetEnable": "true"},
                    {**EXPORT, "ownerSetEnable": "true"}):
            self.assertIsNone(api.parse_battery_export(bad))

    def test_grid_current_limit(self):
        limit = api.parse_grid_current_limit(GRID_CURRENT)
        self.assertEqual(
            (limit.enabled, limit.effective, limit.owner, limit.installer),
            (True, 25.0, None, 25.0),
        )
        owner = api.parse_grid_current_limit(
            {**GRID_CURRENT, "currentLimitation": 16, "ownerSetLimitation": "16.0"})
        self.assertEqual((owner.effective, owner.owner), (16.0, 16.0))
        # The app's "no owner limit" value is no limit, not 2 million amperes.
        none = api.parse_grid_current_limit({**GRID_CURRENT, "ownerSetLimitation": "2147483.647"})
        self.assertIsNone(none.owner)
        # No limit set is an answer too, not a missing one.
        unset = api.parse_grid_current_limit(NO_GRID_CURRENT)
        self.assertEqual(
            (unset.enabled, unset.effective, unset.owner, unset.installer),
            (False, None, None, None),
        )
        # Only a complete, readable answer counts; a missing or odd field
        # must not pass for "no installer limit".
        incomplete = {key: value for key, value in GRID_CURRENT.items()
                      if key != "installerSetLimitation"}
        for bad in (
            None, {}, [], {"other": 1}, {"enable": True}, incomplete,
            {**GRID_CURRENT, "enable": None},
            {**GRID_CURRENT, "installerSetLimitation": "x"},
            {**GRID_CURRENT, "installerSetLimitation": True},
            {**GRID_CURRENT, "currentLimitation": -1},
            {**GRID_CURRENT, "ownerSetLimitation": "0"},
        ):
            self.assertIsNone(api.parse_grid_current_limit(bad), bad)

    def test_peak_shaving(self):
        peak = api.parse_peak_shaving(PEAK)
        self.assertEqual((peak.enabled, len(peak.slots), peak.single_limit), (True, 1, 13.0))
        self.assertEqual(peak.with_enabled(False)["controlMode"], 0)
        changed = peak.with_limit(9.25)
        self.assertEqual(changed["settingList"][0]["peakPower"], 9.2)
        # Everything else is written back as it was read.
        self.assertEqual(changed["shavingSOC"], 15.0)
        self.assertEqual(changed["settingList"][0]["whichDay"], "1,2,3,4,5,6,7")
        self.assertEqual(PEAK["settingList"][0]["peakPower"], 13.0)
        two = api.parse_peak_shaving({**PEAK, "settingList": PEAK["settingList"] * 2})
        self.assertIsNone(two.single_limit)
        for bad in (None, {}, {"controlMode": 3}):
            self.assertIsNone(api.parse_peak_shaving(bad))

    def test_peak_shaving_schedule_as_shown(self):
        # Two slots around midnight, as the app saves an overnight schedule.
        overnight = api.parse_peak_shaving({"controlMode": 1, "shavingSOC": "0.0", "settingList": [
            {"whichDay": "1,2,3,4,5,6,7", "startTime": "20:05", "endTime": "24:00", "peakPower": 0.0},
            {"whichDay": "1, 3", "startTime": "00:00", "endTime": "11:00", "peakPower": "2.5"},
        ]})
        self.assertEqual(overnight.reserved_soc, 0.0)
        self.assertEqual(overnight.slot_summaries(), [
            {"days": [1, 2, 3, 4, 5, 6, 7], "start": "20:05", "end": "24:00", "limit_kw": 0.0},
            {"days": [1, 3], "start": "00:00", "end": "11:00", "limit_kw": 2.5},
        ])
        self.assertIsNone(overnight.single_limit)
        # Odd values are shown as unknown, never guessed.
        odd = api.parse_peak_shaving({"controlMode": 0, "shavingSOC": True, "settingList": [
            {"whichDay": None, "startTime": 800, "peakPower": "x"}, "not a slot"]})
        self.assertIsNone(odd.reserved_soc)
        self.assertEqual(odd.slot_summaries(),
                         [{"days": [], "start": None, "end": None, "limit_kw": None}])
        self.assertEqual(api.parse_peak_shaving({"controlMode": 1}).slot_summaries(), [])


class TestWrites(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.object(api, "encrypt_password", return_value="ENC")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _client(self, *replies):
        http = _Http([STATION, *replies])
        return http, api.MySigenSession(http, "eu", "u@example.invalid", "p", write_session=http)

    async def test_bodies(self):
        ok = _Response(200, {"code": 0, "data": True})
        http, client = self._client(ok, ok, ok, ok)
        await client.async_set_operating_mode(api.CurrentMode(0))
        await client.async_set_battery_export(api.parse_battery_export(
            {**EXPORT, "installerSetEnable": True}), False)
        await client.async_set_peak_shaving(api.parse_peak_shaving(PEAK).with_enabled(False))
        self.assertEqual(http.requests[1], ("PUT", "mode", {
            "stationId": 42, "operationMode": 0, "workingMode": 0, "profileId": -1}))
        # The installer's setting is sent back as it was read.
        self.assertEqual(http.requests[2], ("PUT", "limitation", {
            "stationId": 42, "installerSetEnable": True, "ownerSetEnable": True}))
        method, last, body = http.requests[3]
        self.assertEqual((method, last, body["controlMode"], body["stationId"]),
                         ("POST", "shaving", 0, 42))
        self.assertEqual(body["settingList"], PEAK["settingList"])
        # The installer's ceiling is never sent; the owner's value is, with
        # one decimal, as the app does.
        await client.async_set_grid_current_limit(16)
        self.assertEqual(http.requests[4], ("PUT", "grid", {
            "stationId": 42, "enable": True, "ownerSetLimitation": "16.0",
            "installerSetLimitation": None}))

    async def test_custom_profile_body(self):
        http, client = self._client(_Response(200, {"code": 0, "data": True}))
        await client.async_set_operating_mode(api.CurrentMode(9, 31))
        self.assertEqual(http.requests[1], ("PUT", "mode", {
            "stationId": 42, "operationMode": 9, "workingMode": 9, "profileId": 31}))

    async def test_remote_ems_and_custom_modes_cannot_be_sent(self):
        http, client = self._client()
        for code in (7, 9, 3):
            with self.assertRaises(ValueError):
                await client.async_set_operating_mode(api.CurrentMode(code))
        self.assertEqual(http.requests, [])


class _Session:
    def __init__(self, reads, write_error=None):
        self.reads, self.write_error, self.writes = dict(reads), write_error, []

    def _next(self, name):
        answer = self.reads[name].pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def async_current_mode(self):
        answer = self._next("mode")
        return api.CurrentMode(answer) if isinstance(answer, int) else answer

    async def async_mode_choices(self):
        return api.ModeChoices(frozenset({0, 1, 9}), self._next("profiles"))

    async def async_battery_export(self):
        return self._next("export")

    async def async_peak_shaving(self):
        return self._next("peak")

    async def async_grid_current_limit(self):
        return self._next("current")

    async def async_set_grid_current_limit(self, amps):
        await self._write("current", amps)

    async def _write(self, *entry):
        self.writes.append(entry)
        if self.write_error:
            raise self.write_error

    async def async_set_operating_mode(self, mode):
        await self._write("mode", mode.code, *([] if mode.profile_id is None else [mode.profile_id]))

    async def async_set_battery_export(self, current, allowed):
        await self._write("export", current.installer, allowed)

    async def async_set_peak_shaving(self, schedule):
        await self._write("peak", schedule["controlMode"], schedule["settingList"][0]["peakPower"])
        self.schedule = schedule


class _Coordinator:
    def __init__(self, reads, write_error=None, allow=True, verified=True, modes=None):
        self.session = _Session(reads, write_error)
        self.allow_control, self.link_verified, self.rate_limit_wait = allow, verified, 0.0
        self.available_modes = frozenset({0, 1, 2, 5, 7, 9} if modes is None else modes)
        self.custom_profiles = {"Winter": 31, "Summer": 32}
        self.command_lock = asyncio.Lock()
        self.settings, self.published = [], []

    def record_setting(self, action, result):
        self.settings.append((action, result))

    def publish_operating_mode(self, value):
        self.published.append(value)

    publish_battery_export = publish_peak_shaving = publish_operating_mode
    publish_grid_current_limit = publish_mode_choices = publish_operating_mode

    def note_rate_limit(self, err):
        return 30.0


async def _no_sleep(_seconds):
    return None


# Named for what the switch shows: export allowed or blocked.
ALLOWED_EXPORT = api.parse_battery_export(EXPORT)
BLOCKED_EXPORT = api.parse_battery_export({**EXPORT, "ownerSetEnable": True})
PEAK_ON = api.parse_peak_shaving(PEAK)
PEAK_OFF = api.parse_peak_shaving({**PEAK, "controlMode": 0})


class TestRules(unittest.IsolatedAsyncioTestCase):
    async def _mode(self, coordinator, mode="max_self_consumption", remote_ems="off"):
        return await control.async_set_operating_mode(
            coordinator, mode=mode, remote_ems=lambda: remote_ems, sleep=_no_sleep)

    async def test_mode_change_is_sent_once_and_confirmed(self):
        coordinator = _Coordinator({"mode": [1, 0]})
        self.assertEqual(await self._mode(coordinator), "confirmed")
        self.assertEqual(coordinator.session.writes, [("mode", 0)])
        self.assertEqual(coordinator.settings, [("operating_mode", "confirmed")])

    async def test_nothing_is_sent_when_already_set(self):
        coordinator = _Coordinator({"mode": [0]})
        self.assertEqual(await self._mode(coordinator), "confirmed")
        self.assertEqual(coordinator.session.writes, [])

    async def test_mode_change_is_refused_around_remote_ems(self):
        for state, text in (("on", "Remote EMS is active"), (None, "Could not confirm")):
            coordinator = _Coordinator({"mode": [1]})
            with self.assertRaisesRegex(control.CommandRefused, text):
                await self._mode(coordinator, remote_ems=state)
            self.assertEqual(coordinator.session.writes, [])

    async def test_mode_not_offered_or_not_allowed_sends_nothing(self):
        cases = [
            (dict(), dict(mode="remote_ems"), "switched in Sigenergy ESS"),
            (dict(), dict(mode="custom_profile"), "set in the mySigen app"),
            (dict(), dict(mode="something_else"), "not available"),
            (dict(modes={0, 1}), dict(mode="time_of_use"), "not available"),
            (dict(modes=set()), dict(), "not available"),
            (dict(allow=False), dict(), "switched off"),
            (dict(verified=False), dict(), "could not be checked"),
        ]
        for coordinator_args, call_args, text in cases:
            coordinator = _Coordinator({"mode": [1, 0]}, **coordinator_args)
            with self.assertRaisesRegex(control.CommandRefused, text):
                await self._mode(coordinator, **call_args)
            self.assertEqual(coordinator.session.writes, [])

    async def test_custom_profile_is_sent_by_its_id_and_confirmed(self):
        # From one profile to another: both have mode 9, so the ID decides.
        summer, winter = api.CurrentMode(9, 32), api.CurrentMode(9, 31)
        coordinator = _Coordinator({
            "profiles": [{"Winter": 31}], "mode": [summer, summer, winter]})
        self.assertEqual(await self._mode(coordinator, mode="Winter"), "confirmed")
        self.assertEqual(coordinator.session.writes, [("mode", 9, 31)])
        self.assertEqual(coordinator.published, [winter])
        coordinator = _Coordinator({"profiles": [{"Winter": 31}], "mode": [winter]})
        await self._mode(coordinator, mode="Winter")
        self.assertEqual(coordinator.session.writes, [])

    async def test_custom_profile_removed_in_the_app_or_remote_ems_sends_nothing(self):
        # Removed, or the names were swapped since the list was read.
        for listed in ({"Summer": 32}, {"Winter": 32, "Summer": 31}):
            coordinator = _Coordinator({"profiles": [listed], "mode": [1]})
            with self.assertRaisesRegex(control.CommandRefused, "changed or removed"):
                await self._mode(coordinator, mode="Winter")
            self.assertEqual(coordinator.session.writes, [])
            self.assertEqual(coordinator.published[0].profiles, listed)
        coordinator = _Coordinator({"profiles": [{"Winter": 31}], "mode": [1]})
        with self.assertRaisesRegex(control.CommandRefused, "Remote EMS is active"):
            await self._mode(coordinator, mode="Winter", remote_ems="on")
        self.assertEqual(coordinator.session.writes, [])

    async def test_peak_shaving_reserved_level(self):
        # Also with several time slots: the level belongs to the whole schedule.
        two = {**PEAK, "settingList": PEAK["settingList"] * 2}
        before = api.parse_peak_shaving(two)
        after = api.parse_peak_shaving({**two, "shavingSOC": "40.0"})
        coordinator = _Coordinator({"peak": [before, after]})
        self.assertEqual("confirmed", await control.async_set_peak_shaving(
            coordinator, reserved_soc=40, sleep=_no_sleep))
        self.assertEqual(coordinator.session.schedule, {**two, "shavingSOC": 40.0})
        self.assertEqual(coordinator.settings, [("peak_shaving_reserved_soc", "confirmed")])
        unreported = api.parse_peak_shaving({"controlMode": 1})
        for level, text in ((101, "0 to 100"), (40, "did not report")):
            coordinator = _Coordinator({"peak": [unreported]})
            with self.assertRaisesRegex(control.CommandRefused, text):
                await control.async_set_peak_shaving(
                    coordinator, reserved_soc=level, sleep=_no_sleep)
            self.assertEqual(coordinator.session.writes, [])

    async def test_unreadable_current_setting_sends_nothing(self):
        coordinator = _Coordinator({"mode": [None]})
        with self.assertRaisesRegex(control.CommandRefused, "did not report"):
            await self._mode(coordinator)
        self.assertEqual(coordinator.session.writes, [])

    async def test_battery_export_and_readback_outcomes(self):
        # Blocking export sets mySigen's limitation; the switch turns off.
        coordinator = _Coordinator({"export": [ALLOWED_EXPORT, BLOCKED_EXPORT]})
        result = await control.async_set_battery_export(coordinator, allowed=False, sleep=_no_sleep)
        self.assertEqual(result, "confirmed")
        self.assertEqual(coordinator.session.writes, [("export", None, False)])
        coordinator = _Coordinator({"export": [ALLOWED_EXPORT, ALLOWED_EXPORT, ALLOWED_EXPORT]})
        with self.assertRaises(control.CommandNotConfirmed):
            await control.async_set_battery_export(coordinator, allowed=False, sleep=_no_sleep)
        error = api.MySigenConnectionError("x")
        coordinator = _Coordinator({"export": [ALLOWED_EXPORT, error, error]})
        with self.assertRaises(control.CommandUnknown):
            await control.async_set_battery_export(coordinator, allowed=False, sleep=_no_sleep)
        self.assertEqual(len(coordinator.session.writes), 1)
        # Already allowed: nothing is sent.
        coordinator = _Coordinator({"export": [ALLOWED_EXPORT]})
        await control.async_set_battery_export(coordinator, allowed=True, sleep=_no_sleep)
        self.assertEqual(coordinator.session.writes, [])

    async def test_lost_answer_is_unknown_and_not_sent_again(self):
        coordinator = _Coordinator({"export": [ALLOWED_EXPORT]}, api.MySigenUnknownOutcome("x"))
        with self.assertRaises(control.CommandUnknown):
            await control.async_set_battery_export(coordinator, allowed=False, sleep=_no_sleep)
        self.assertEqual(len(coordinator.session.writes), 1)

    async def test_peak_shaving_switch_and_limit(self):
        coordinator = _Coordinator({"peak": [PEAK_ON, PEAK_OFF]})
        await control.async_set_peak_shaving(coordinator, enabled=False, sleep=_no_sleep)
        self.assertEqual(coordinator.session.writes, [("peak", 0, 13.0)])
        limited = api.parse_peak_shaving(PEAK_ON.with_limit(9.5))
        coordinator = _Coordinator({"peak": [PEAK_ON, limited]})
        await control.async_set_peak_shaving(coordinator, limit_kw=9.5, sleep=_no_sleep)
        self.assertEqual(coordinator.session.writes, [("peak", 1, 9.5)])

    async def test_grid_current_limit(self):
        at_25 = api.parse_grid_current_limit(GRID_CURRENT)
        at_16 = api.parse_grid_current_limit(
            {**GRID_CURRENT, "currentLimitation": "16.0", "ownerSetLimitation": "16.0"})
        coordinator = _Coordinator({"current": [at_25, at_16]})
        result = await control.async_set_grid_current_limit(coordinator, amps=16, sleep=_no_sleep)
        self.assertEqual(result, "confirmed")
        self.assertEqual(coordinator.session.writes, [("current", 16.0)])
        self.assertEqual(coordinator.settings, [("grid_current_limit", "confirmed")])
        # Already set: nothing is sent.
        coordinator = _Coordinator({"current": [at_16]})
        await control.async_set_grid_current_limit(coordinator, amps=16.0, sleep=_no_sleep)
        self.assertEqual(coordinator.session.writes, [])
        # A limit that is switched off is not "already set".
        off = api.parse_grid_current_limit(
            {**GRID_CURRENT, "enable": False, "currentLimitation": "16.0"})
        coordinator = _Coordinator({"current": [off, at_16]})
        await control.async_set_grid_current_limit(coordinator, amps=16, sleep=_no_sleep)
        self.assertEqual(coordinator.session.writes, [("current", 16.0)])

    async def test_grid_current_limit_on_a_plant_without_one(self):
        # No installer limit: any value above 0 may be set, which switches it on.
        unset = api.parse_grid_current_limit(NO_GRID_CURRENT)
        at_20 = api.parse_grid_current_limit(
            {"enable": True, "currentLimitation": "20.0", "ownerSetLimitation": "20.0",
             "installerSetLimitation": ""})
        coordinator = _Coordinator({"current": [unset, at_20]})
        result = await control.async_set_grid_current_limit(coordinator, amps=20, sleep=_no_sleep)
        self.assertEqual(result, "confirmed")
        self.assertEqual(coordinator.session.writes, [("current", 20.0)])

    async def test_an_incomplete_answer_sends_nothing(self):
        incomplete = api.parse_grid_current_limit({"enable": True, "currentLimitation": "25.0"})
        coordinator = _Coordinator({"current": [incomplete]})
        with self.assertRaisesRegex(control.CommandRefused, "did not report"):
            await control.async_set_grid_current_limit(coordinator, amps=32, sleep=_no_sleep)
        self.assertEqual(coordinator.session.writes, [])

    async def test_grid_current_limit_refusals(self):
        at_25 = api.parse_grid_current_limit(GRID_CURRENT)
        for amps, text in ((32, "at most 25 A"), (0, "above 0"), (-5, "above 0")):
            coordinator = _Coordinator({"current": [at_25]})
            with self.assertRaisesRegex(control.CommandRefused, text):
                await control.async_set_grid_current_limit(
                    coordinator, amps=amps, sleep=_no_sleep)
            self.assertEqual(coordinator.session.writes, [])
        coordinator = _Coordinator({"current": [at_25]}, allow=False)
        with self.assertRaisesRegex(control.CommandRefused, "switched off"):
            await control.async_set_grid_current_limit(coordinator, amps=16, sleep=_no_sleep)

    async def test_peak_shaving_refusals(self):
        two = api.parse_peak_shaving({**PEAK, "settingList": PEAK["settingList"] * 2})
        empty = api.parse_peak_shaving({**PEAK, "controlMode": 0, "settingList": []})
        cases = [
            ({"peak": [two]}, dict(limit_kw=5.0), "more than one time slot"),
            # Issue 34: a limit on an empty schedule says so.
            ({"peak": [empty]}, dict(limit_kw=5.0), "has no time slot"),
            ({"peak": [empty]}, dict(enabled=True), "no time slot"),
            ({"peak": [PEAK_ON]}, dict(limit_kw=0.0), "above 0"),
            ({"peak": [PEAK_ON]}, dict(limit_kw=150.0), "at most"),
        ]
        for reads, call_args, text in cases:
            coordinator = _Coordinator(reads)
            with self.assertRaisesRegex(control.CommandRefused, text):
                await control.async_set_peak_shaving(coordinator, sleep=_no_sleep, **call_args)
            self.assertEqual(coordinator.session.writes, [])


class TestOperatingModeNames(unittest.TestCase):
    def test_every_code_the_app_names(self):
        # Issue 32: the plant reports 7 (Remote EMS) on two test plants.
        self.assertEqual(api.OPERATING_MODE_NAMES, {
            "sigen_ai": 1, "max_self_consumption": 0, "time_of_use": 2,
            "fully_fed_to_grid": 5, "force_charge": 3, "vpp": 6,
            "remote_ems": 7, "nbi": 8, "custom_profile": 9,
        })
        # Only these four can be chosen.
        self.assertEqual(set(api.OPERATING_MODES.values()), {0, 1, 2, 5})


class TestReadBack(unittest.IsolatedAsyncioTestCase):
    async def test_an_unconfirmed_change_is_read_again_soon(self):
        coordinator = _Coordinator({"mode": [1, 1, 1]})
        coordinator.soon = 0

        def read_soon():
            coordinator.soon += 1

        coordinator.read_settings_soon = read_soon
        with self.assertRaisesRegex(control.CommandNotConfirmed, "read again"):
            await control.async_set_operating_mode(
                coordinator, mode="max_self_consumption", remote_ems=lambda: "off",
                sleep=_no_sleep)
        self.assertEqual(coordinator.soon, 1)


if __name__ == "__main__":
    unittest.main()
