"""Who gets surplus solar first. The profile's shape follows sigenergy2mqtt.

A plant without a DC charger listed two loads without a device code (priority
5 and 4) and the battery (1). The other settings here are stand-ins.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from test_api_login import _Response, api
from test_charger import CHARGER_STATION, _ChargerCoordinator, _ChargerSession
from test_control import _Http, control
from test_settings import _Coordinator, _no_sleep

SMART_LOAD = {"loadsType": 2, "sgDeviceType": 9, "smartLoadsPath": 1, "priority": 1}


def device(code, priority, path=None):
    return {"loadsType": 1, "sgDeviceType": code, "smartLoadsPath": path, "priority": priority}


def profile(*entries, **other):
    return {
        "stationId": "42", "isIndustry": False, "exportLimit": 5.5,
        "packPreheatingInfoVO": {"preheatingMode": 1, "level": 3},
        "pvPriority": list(entries), **other,
    }


def solar(*entries, **other):
    return api.parse_solar_priority(profile(*entries, **other))


CHARGER_FIRST = (device(5, 2), device(4, 1), SMART_LOAD)
BATTERY_FIRST = (device(5, 1), device(4, 2), SMART_LOAD)


class TestProfile(unittest.TestCase):
    def test_reading(self):
        self.assertEqual(solar(*CHARGER_FIRST).first, "dc_charger")
        self.assertEqual(solar(*BATTERY_FIRST).first, "battery")
        # Another device ahead of both does not change their own order.
        self.assertEqual(solar(device(6, 3), *BATTERY_FIRST).order, [6, 4, 5])
        self.assertEqual(solar(device(6, 3), *BATTERY_FIRST).first, "battery")
        for entries in (
            (), (device(4, 1),), (device(5, 1), device(4, 1)),
            (device(5, 3), device(5, 2), device(4, 1)),
            # Two others sharing a place: a change would split them.
            (*CHARGER_FIRST, device(6, 0), device(7, 0)),
            # A device that could not be sent back.
            (*CHARGER_FIRST, device(6, None)),
        ):
            self.assertIsNone(solar(*entries).first)
        for bad in (None, [], {}, {"pvPriority": None}):
            self.assertIsNone(api.parse_solar_priority(bad))

    def test_body_moves_only_the_two(self):
        current = solar(device(6, 3, 7), *CHARGER_FIRST)
        body = current.body("battery")
        self.assertEqual(
            body["pvPriority"], [device(6, 3, 7), device(4, 2), device(5, 1)])
        self.assertEqual(body["exportLimit"], 5.5)
        self.assertEqual(body["packPreheatingInfoVO"], {"preheatingMode": None, "level": 3})
        self.assertNotIn("isIndustry", body)
        # The two swap their numbers, also when those are not 2 and 1.
        gaps = solar(
            {"loadsType": 4, "sgDeviceType": None, "smartLoadsPath": None, "priority": 5},
            device(5, 3), device(4, 1),
        )
        self.assertEqual(gaps.body("battery")["pvPriority"], [device(4, 3), device(5, 1)])
        # The read profile itself is untouched.
        self.assertEqual(current.raw, profile(device(6, 3, 7), *CHARGER_FIRST))
        self.assertEqual(
            [e["sgDeviceType"] for e in current.body("dc_charger")["pvPriority"]], [6, 5, 4])

    def test_the_profile_is_not_in_the_repr(self):
        self.assertNotIn("5.5", repr(solar(*CHARGER_FIRST)))


class TestRequest(unittest.IsolatedAsyncioTestCase):
    async def test_the_whole_profile_is_put_once(self):
        with patch.object(api, "encrypt_password", return_value="ENC"):
            http = _Http([CHARGER_STATION, _Response(200, {"code": 0, "data": True})])
            client = api.MySigenSession(http, "eu", "u@example.invalid", "p", write_session=http)
            await client.async_station_id()
            current = solar(*CHARGER_FIRST)
            await client.async_set_solar_priority(current, "battery")
        self.assertEqual(
            http.requests[1:], [("PUT", "setting", {**current.body("battery"), "stationId": 42})])


class _Session(_ChargerSession):
    async def async_solar_priority(self):
        return self._next("solar")

    async def async_set_solar_priority(self, current, first):
        await self._write("solar", first)


class _Plant(_ChargerCoordinator):
    def __init__(self, *reads, **kwargs):
        super().__init__({"solar": list(reads)}, **kwargs)
        self.session = _Session({"solar": list(reads)}, kwargs.get("write_error"))

    publish_solar_priority = _Coordinator.publish_operating_mode


class TestChange(unittest.IsolatedAsyncioTestCase):
    async def change(self, plant, first="battery"):
        return await control.async_set_solar_priority(plant, first=first, sleep=_no_sleep)

    async def test_sent_once_and_confirmed_also_late(self):
        old = solar(*CHARGER_FIRST)
        plant = _Plant(old, old, solar(*BATTERY_FIRST))
        self.assertEqual(await self.change(plant), "confirmed")
        self.assertEqual(plant.session.writes, [("solar", "battery")])

    async def test_nothing_sent_when_set_or_not_listed(self):
        plant = _Plant(solar(*BATTERY_FIRST))
        self.assertEqual(await self.change(plant), "confirmed")
        self.assertEqual(plant.session.writes, [])
        for plant, first in (
            (_Plant(solar(device(4, 1))), "battery"),
            (_Plant(None), "battery"),
            (_Plant(solar(*CHARGER_FIRST), charger=False), "battery"),
            (_Plant(solar(*CHARGER_FIRST)), "grid"),
        ):
            with self.assertRaises(control.CommandRefused):
                await self.change(plant, first)
            self.assertEqual(plant.session.writes, [])

    async def test_another_changed_setting_is_reported(self):
        # Whether or not the new order shows.
        for after in (BATTERY_FIRST, CHARGER_FIRST):
            late = solar(*after, exportLimit=0)
            plant = _Plant(solar(*CHARGER_FIRST), late, late, late)
            with self.assertRaisesRegex(control.CommandNotConfirmed, "exportLimit"):
                await self.change(plant)
            self.assertEqual(plant.settings[-1], ("solar_priority", "not_confirmed"))
            self.assertEqual(plant.session.writes, [("solar", "battery")])
        # A smart load that lost its place counts too.
        plant = _Plant(solar(*CHARGER_FIRST), solar(*BATTERY_FIRST[:2]))
        with self.assertRaisesRegex(control.CommandNotConfirmed, "pvPriority"):
            await self.change(plant)
        # So does another device that moved, or a device that lost its path.
        before = solar(device(6, 3), device(5, 2), device(4, 1))
        for entries, confirmed in (
            ((device(6, 3), device(4, 2), device(5, 1)), True),
            ((device(4, 3), device(5, 2), device(6, 1)), False),
            ((device(6, 3, 8), device(4, 2), device(5, 1)), False),
        ):
            plant = _Plant(before, solar(*entries))
            if confirmed:
                self.assertEqual(await self.change(plant), "confirmed")
                continue
            with self.assertRaisesRegex(control.CommandNotConfirmed, "pvPriority"):
                await self.change(plant)


if __name__ == "__main__":
    unittest.main()
