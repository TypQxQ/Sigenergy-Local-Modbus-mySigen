"""How many phases the AC charger uses.

The answer's fields and the change request are the mySigen web app's own, also
used by YpsilonTM's sigenevcloud2mqtt; nothing has been captured from a plant.
"""
from __future__ import annotations

import types
import unittest
from unittest.mock import patch

from test_ac_charger import STATION
from test_api_login import _Response, api
from test_control import _Http, control
from test_settings import _Coordinator, _Session, _no_sleep
from test_smart_loads import _ParamsHttp


def output(phase=1, auto=0, **fields):
    return {"phaseType": phase, "phaseAutoSwitch": auto, "isSupportThreePhase": True,
            "runStatus": 1, "meterPhase": 0, **fields}


class TestParsing(unittest.TestCase):
    def test_phases(self):
        for phase, auto, shown in (
            (0, 0, "one_phase"), (1, 0, "three_phases"), (1, 1, "auto"), (1, None, "three_phases"),
            # As in the app, switching by itself only counts with three phases.
            (0, 1, "one_phase"), (2, 0, None),
        ):
            self.assertEqual(api.parse_ac_output(output(phase, auto)).phases, shown)
        for bad in (None, [], {}, {"phaseType": None}, {"phaseType": "x"}):
            self.assertIsNone(api.parse_ac_output(bad))

    def test_what_is_offered(self):
        self.assertEqual(api.parse_ac_output(output()).offered, list(api.AC_PHASES))
        self.assertEqual(
            api.parse_ac_output(output(auto=None)).offered, ["one_phase", "three_phases"])
        self.assertEqual(
            api.parse_ac_output(output(isSupportThreePhase=False)).offered, ["one_phase"])

    def test_only_what_differs_is_changed(self):
        three = api.parse_ac_output(output(1, 0))
        self.assertEqual(three.changes("auto"), {"phaseAutoSwitch": 1})
        self.assertEqual(three.changes("one_phase"), {"outputMode": 0})
        auto = api.parse_ac_output(output(1, 1))
        self.assertEqual(auto.changes("one_phase"), {"outputMode": 0, "phaseAutoSwitch": 0})
        self.assertEqual(auto.changes("three_phases"), {"phaseAutoSwitch": 0})
        self.assertEqual(api.parse_ac_output(output(0, None)).changes("three_phases"),
                         {"outputMode": 1})


class TestRequests(unittest.IsolatedAsyncioTestCase):
    async def test_read_and_change(self):
        with patch.object(api, "encrypt_password", return_value="ENC"):
            http = _ParamsHttp([STATION, _Response(200, {"code": 0, "data": output()}),
                                _Response(200, {"code": 0, "data": True})])
            client = api.MySigenSession(http, "eu", "u@example.invalid", "p", write_session=http)
            await client.async_station_id()
            current = await client.async_ac_output()
            await client.async_set_ac_output(current.changes("one_phase"))
        self.assertEqual(http.sent[1:], [
            ("GET", "42", {"snCode": "AC-1"}, False), ("POST", "more-setting", None, True)])

    async def test_change_sends_null_for_the_rest(self):
        with patch.object(api, "encrypt_password", return_value="ENC"):
            http = _Http([STATION, _Response(200, {"code": 0, "data": True})])
            client = api.MySigenSession(http, "eu", "u@example.invalid", "p", write_session=http)
            await client.async_station_id()
            await client.async_set_ac_output({"phaseAutoSwitch": 1})
        body = http.requests[1][2]
        self.assertEqual({key: value for key, value in body.items() if value is not None},
                         {"stationId": 42, "snCode": "AC-1", "phaseAutoSwitch": 1})
        self.assertIn("outputMode", body)


class _PhaseSession(_Session):
    async def async_ac_output(self):
        answer = self._next("output")
        return api.parse_ac_output(answer) if isinstance(answer, dict) else answer

    async def async_ac_charge_mode(self):
        return self.mode

    async def async_set_ac_output(self, changes):
        await self._write(changes)


class _PhaseCoordinator(_Coordinator):
    def __init__(self, *answers, mode="solar_surplus", **kwargs):
        super().__init__({}, **kwargs)
        self.session = _PhaseSession({"output": list(answers)}, kwargs.get("write_error"))
        self.has_ac_charger = True
        # What the last poll saw must not decide; the session's answer does.
        self.ac_charge_mode = types.SimpleNamespace(mode="solar_surplus")
        self.session.mode = None if mode is None else types.SimpleNamespace(mode=mode)

    def publish_ac_output(self, value):
        self.published.append(value.phases)


class TestRules(unittest.IsolatedAsyncioTestCase):
    async def _set(self, coordinator, phases):
        return await control.async_set_ac_phases(coordinator, phases=phases, sleep=_no_sleep)

    async def test_sent_once_and_confirmed(self):
        coordinator = _PhaseCoordinator(output(1), output(1), output(0))
        self.assertEqual(await self._set(coordinator, "one_phase"), "confirmed")
        self.assertEqual(coordinator.session.writes, [({"outputMode": 0},)])
        self.assertEqual(coordinator.settings, [("ac_phases", "confirmed")])
        self.assertEqual(coordinator.published[-1], "one_phase")

    async def test_already_set_sends_nothing(self):
        coordinator = _PhaseCoordinator(output(1, 1))
        await self._set(coordinator, "auto")
        self.assertEqual(coordinator.session.writes, [])

    async def test_refusals_send_nothing(self):
        for answer, phases, mode, reason in (
            (output(1, runStatus=3), "one_phase", "solar_surplus", "is charging"),
            (output(1, runStatus=None), "one_phase", "solar_surplus", "does not say"),
            (output(1, meterPhase=None), "one_phase", "solar_surplus", "phase is metered"),
            (output(0, isSupportThreePhase=False), "three_phases", "solar_surplus", "not offer"),
            (output(1, None), "auto", "solar_surplus", "not offer"),
            (output(1), "auto", "fast_charging", "full power"),
            (output(1), "auto", None, "did not report"),
            (output(1), "two", "solar_surplus", "not available"),
        ):
            coordinator = _PhaseCoordinator(answer, mode=mode)
            with self.subTest(reason), self.assertRaisesRegex(control.CommandRefused, reason):
                await self._set(coordinator, phases)
            self.assertEqual(coordinator.session.writes, [])
        for kwargs in ({"allow": False}, {"verified": False}):
            coordinator = _PhaseCoordinator(output(1), **kwargs)
            with self.assertRaises(control.CommandRefused):
                await self._set(coordinator, "one_phase")
            self.assertEqual(coordinator.session.writes, [])

    async def test_switching_by_itself_can_change_while_charging(self):
        coordinator = _PhaseCoordinator(output(1, 0, runStatus=3), output(1, 1, runStatus=3))
        await self._set(coordinator, "auto")
        self.assertEqual(coordinator.session.writes, [({"phaseAutoSwitch": 1},)])

    async def test_not_shown_is_not_confirmed(self):
        coordinator = _PhaseCoordinator(*[output(1)] * 5)
        with self.assertRaises(control.CommandNotConfirmed):
            await self._set(coordinator, "one_phase")
        self.assertEqual(len(coordinator.session.writes), 1)


if __name__ == "__main__":
    unittest.main()
