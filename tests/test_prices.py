"""Today's buy and sell price, and how often the list is read.

The answer's shape is the one SigCompanion (Apache-2.0) reads and the mySigen
web app's code expects. A plant's list, seen through the diagnostics on
2026-12-28, had a price every 5 minutes from 00:00 to 23:55.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import unittest
from unittest.mock import patch

from test_api_login import _Response, api
from test_control import STATION
from test_smart_loads import _ParamsHttp

DAY = date(2026, 12, 25)


def at(hour, minute=0):
    return datetime(2026, 12, 25, hour, minute)


def answer(*rows):
    return {"pricePoints": [
        {"localTime": start.isoformat(), "buyPrice": buy, "sellPrice": sell}
        for start, buy, sell in rows
    ]}


QUARTERS = answer(*(
    (at(0) + timedelta(minutes=15 * n), n / 100, -n / 100) for n in range(96)
))


class TestParsing(unittest.TestCase):
    def test_the_price_that_applies_now(self):
        prices = api.parse_day_prices(QUARTERS, DAY)
        self.assertEqual(len(prices.points), 96)
        self.assertEqual(prices.at(at(0)).buy, 0.0)
        self.assertEqual(prices.at(at(1, 14)).buy, 0.04)
        point = prices.at(at(1, 15))
        self.assertEqual((point.buy, point.sell), (0.05, -0.05))
        self.assertEqual(prices.at(at(23, 59)).buy, 0.95)
        # Yesterday's list says nothing about today.
        self.assertIsNone(prices.at(at(0) + timedelta(days=1)))

    def test_nothing_applies_before_the_first_price(self):
        prices = api.parse_day_prices(answer((at(6), 0.2, 0.1)), DAY)
        self.assertIsNone(prices.at(at(5, 59)))
        self.assertEqual(prices.at(at(6)).buy, 0.2)

    def test_order_time_forms_and_odd_rows(self):
        prices = api.parse_day_prices({"pricePoints": [
            {"localTime": "2026-12-25 02:00:00", "buyPrice": "0.3", "sellPrice": None},
            {"localTime": "2026-12-25T01:00:00", "buyPrice": 0, "sellPrice": True},
            {"localTime": "2026-12-26T00:00:00", "buyPrice": 9, "sellPrice": 9},
            {"localTime": "2026-12-25T03:00:00", "buyPrice": "x", "sellPrice": float("nan")},
            {"localTime": None, "buyPrice": 1}, "x",
        ]}, DAY)
        self.assertEqual(
            [(p.start, p.buy, p.sell) for p in prices.points],
            [(at(1), 0.0, None), (at(2), 0.3, None), (at(3), None, None)],
        )
        # A time without a price is unknown, not the price before it.
        self.assertIsNone(prices.at(at(3)).buy)

    def test_no_prices_and_unreadable_answers(self):
        # A plant without a tariff: an answer, but without a price.
        self.assertEqual(api.parse_day_prices({"pricePoints": []}, DAY).points, ())
        for bad in (None, [], {}, {"pricePoints": None}, {"pricePoints": ["x"]}):
            self.assertIsNone(api.parse_day_prices(bad, DAY))


class TestWhenToRead(unittest.TestCase):
    def due(self, prices, now, since):
        return api.prices_read_due(prices, now=now, since_read=since, interval=3600, shortest=600)

    def test_once_an_hour_with_the_whole_day(self):
        prices = api.parse_day_prices(QUARTERS, DAY)
        self.assertFalse(self.due(prices, at(12), 3599))
        self.assertTrue(self.due(prices, at(12), 3600))
        self.assertFalse(self.due(prices, at(23, 59), 1800))
        self.assertTrue(self.due(prices, at(0) + timedelta(days=1), 60))
        self.assertTrue(self.due(None, at(12), float("inf")))

    def test_a_list_that_ends_early_is_read_sooner(self):
        prices = api.parse_day_prices({"pricePoints": QUARTERS["pricePoints"][:49]}, DAY)
        self.assertEqual(prices.listed_until, at(12, 15))
        self.assertFalse(self.due(prices, at(12, 14), 900))
        self.assertTrue(self.due(prices, at(12, 15), 900))
        self.assertFalse(self.due(prices, at(12, 15), 599))

    def test_a_list_of_changes_lasts_the_day(self):
        # Uneven times are when the price changes, not steps that run out.
        prices = api.parse_day_prices(answer((at(0), 1, 1), (at(6), 2, 1), (at(7), 3, 1)), DAY)
        self.assertEqual(prices.listed_until, at(0) + timedelta(days=1))
        self.assertEqual(prices.at(at(20)).buy, 3.0)
        # The same when the changes happen to be evenly spaced, hours apart.
        prices = api.parse_day_prices(answer((at(0), 1, 1), (at(6), 2, 1), (at(12), 3, 1)), DAY)
        self.assertEqual(prices.listed_until, at(0) + timedelta(days=1))
        self.assertFalse(self.due(prices, at(20), 900))

    def test_a_fixed_price_and_no_price_are_read_hourly(self):
        for rows in ([(at(0), 0.2, 0.1)], []):
            prices = api.parse_day_prices(answer(*rows), DAY)
            self.assertFalse(self.due(prices, at(20), 3599))
            self.assertTrue(self.due(prices, at(20), 3600))


class TestRequest(unittest.IsolatedAsyncioTestCase):
    async def test_one_read_with_the_day(self):
        with patch.object(api, "encrypt_password", return_value="ENC"):
            http = _ParamsHttp([STATION, _Response(200, {"code": 0, "data": QUARTERS})])
            client = api.MySigenSession(http, "eu", "u@example.invalid", "p")
            prices = await client.async_day_prices(DAY)
        self.assertEqual(len(prices.points), 96)
        self.assertEqual(http.sent[1:], [("GET", "42", {"dt": "2026-12-25"}, False)])


if __name__ == "__main__":
    unittest.main()
