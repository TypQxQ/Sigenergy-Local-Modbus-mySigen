"""Loads Sigen AI is told about in advance (the app's Spike Load).

The rows are the ones hanskusters' home-assistant-sigencloud (MIT) documents;
the limits are the mySigen web app's own. Nothing was sent to a plant.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

from test_api_login import _Response, api
from test_control import STATION, _Http, control
from test_settings import _Coordinator, _Session, _no_sleep
from test_smart_loads import _ParamsHttp

NOW = datetime(2026, 12, 25, 20, 7)
START = datetime(2026, 12, 26, 2, 0)
ROW = {"eventId": "e1", "loadType": 4, "startDate": "2026-12-26", "startTime": "02:00",
       "duration": 180, "power": 11}
CAR = api.PlannedLoad(4, START, 180, 11.0, "e1")


class TestParsing(unittest.TestCase):
    def test_rows(self):
        early = {**ROW, "eventId": 7, "loadType": 99, "startTime": "01:15:00", "power": "2.5"}
        loads = api.parse_planned_loads([ROW, early])
        self.assertEqual([load.event_id for load in loads], ["7", "e1"])
        self.assertEqual(loads[1], CAR)
        self.assertEqual((loads[1].type_name, loads[1].end), ("car_charging", datetime(2026, 12, 26, 5)))
        self.assertEqual((loads[0].type_name, loads[0].power_kw), (None, 2.5))
        self.assertEqual(api.parse_planned_loads(None), ())
        self.assertEqual(api.parse_planned_loads([]), ())

    def test_an_unreadable_row_makes_the_list_unreadable(self):
        for change in ({"eventId": None}, {"startTime": "x"}, {"duration": None}, {"power": "x"}):
            self.assertIsNone(api.parse_planned_loads([ROW, {**ROW, **change}]))
        for bad in ({}, "x", ["x"]):
            self.assertIsNone(api.parse_planned_loads(bad))


class TestRequests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.object(api, "encrypt_password", return_value="ENC")
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_list_and_remove(self):
        http = _ParamsHttp([STATION, _Response(200, {"code": 0, "data": [ROW]}),
                            _Response(200, {"code": 0, "data": True})])
        client = api.MySigenSession(http, "eu", "u@example.invalid", "p", write_session=http)
        self.assertEqual(await client.async_planned_loads(), (CAR,))
        await client.async_remove_planned_load("e1")
        self.assertEqual(http.sent[1:], [
            ("GET", "42", {"stationId": "42"}, False),
            ("POST", "automationLoad", {"stationId": "42", "eventId": "e1"}, False),
        ])

    async def test_add(self):
        http = _Http([STATION, _Response(200, {"code": 0, "data": True})])
        client = api.MySigenSession(http, "eu", "u@example.invalid", "p", write_session=http)
        await client.async_add_planned_load(CAR)
        self.assertEqual(http.requests[1][2], {
            "stationId": 42, "loadType": 4, "startTime": "02:00", "startDate": "2026-12-26",
            "duration": 180, "power": 11.0})


class _PlanSession(_Session):
    async def async_planned_loads(self):
        return self._next("loads")

    async def async_add_planned_load(self, load):
        await self._write("add", load)

    async def async_remove_planned_load(self, event_id):
        await self._write("remove", event_id)


class _PlanCoordinator(_Coordinator):
    def __init__(self, *lists, mode=1, **kwargs):
        super().__init__({}, **kwargs)
        self.session = _PlanSession(
            {"loads": list(lists), "mode": [mode]}, kwargs.get("write_error"))


class TestRules(unittest.IsolatedAsyncioTestCase):
    async def _add(self, coordinator, **changes):
        return await control.async_add_planned_load(coordinator, **{
            "load_type": "car_charging", "start": START, "minutes": 180, "power_kw": 11,
            "now": lambda: NOW, "sleep": _no_sleep, **changes})

    async def test_added_once_and_returned_as_listed(self):
        coordinator = _PlanCoordinator((), (CAR,))
        self.assertEqual(await self._add(coordinator), CAR)
        self.assertEqual(coordinator.session.writes,
                         [("add", api.PlannedLoad(4, START, 180, 11.0))])
        self.assertEqual(coordinator.settings, [("planned_load_add", "confirmed")])

    async def test_the_same_load_is_not_added_twice(self):
        coordinator = _PlanCoordinator((CAR,))
        self.assertEqual(await self._add(coordinator), CAR)
        self.assertEqual(coordinator.session.writes, [])

    async def test_only_in_sigen_ai_mode(self):
        for mode in (0, 7):
            coordinator = _PlanCoordinator((), mode=mode)
            with self.assertRaises(control.CommandRefused):
                await self._add(coordinator)
            self.assertEqual(coordinator.session.writes, [])

    async def test_the_apps_limits(self):
        midnight = datetime(2026, 12, 27)
        for changes in (
            {"start": START + timedelta(minutes=5)}, {"minutes": 20}, {"minutes": 0},
            {"start": NOW.replace(minute=0)}, {"start": midnight - timedelta(minutes=165)},
            {"power_kw": 0}, {"power_kw": 0.001}, {"power_kw": 101}, {"load_type": "sauna"},
        ):
            coordinator = _PlanCoordinator(())
            with self.subTest(changes), self.assertRaises(control.CommandRefused):
                await self._add(coordinator, **changes)
            self.assertEqual(coordinator.session.writes, [])
        last = api.PlannedLoad(4, midnight - timedelta(minutes=180), 180, 11.0, "e2")
        await self._add(_PlanCoordinator((), (last,)), start=last.start)

    async def test_a_start_that_passes_while_waiting_is_refused(self):
        times = [NOW, START + timedelta(minutes=1)]
        coordinator = _PlanCoordinator(())
        with self.assertRaisesRegex(control.CommandRefused, "has passed"):
            await self._add(coordinator, now=lambda: times.pop(0))
        self.assertEqual(coordinator.session.writes, [])

    async def test_remove(self):
        # In any mode: a leftover plan can always be taken away.
        coordinator = _PlanCoordinator((CAR,), (), mode=7)
        result = await control.async_remove_planned_load(
            coordinator, event_id="e1", sleep=_no_sleep)
        self.assertEqual(result, "confirmed")
        self.assertEqual(coordinator.session.writes, [("remove", "e1")])
        coordinator = _PlanCoordinator((CAR,))
        with self.assertRaisesRegex(control.CommandRefused, "no planned load"):
            await control.async_remove_planned_load(coordinator, event_id="e9", sleep=_no_sleep)
        self.assertEqual(coordinator.session.writes, [])

    async def test_listing_needs_no_control(self):
        coordinator = _PlanCoordinator((CAR,), allow=False)
        self.assertEqual(await control.async_get_planned_loads(coordinator), (CAR,))
        with self.assertRaises(control.CommandRefused):
            await self._add(_PlanCoordinator((), allow=False))
        coordinator = _PlanCoordinator(api.MySigenConnectionError("x"))
        with self.assertRaises(control.CommandRefused):
            await control.async_get_planned_loads(coordinator)


if __name__ == "__main__":
    unittest.main()
