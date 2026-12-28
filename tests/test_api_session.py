"""Signed-in reads against a fake HTTP session (no network, no HA)."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import unittest
from unittest.mock import patch

from test_api_login import _Response, api


class _Reply(_Response):
    def __init__(self, status, payload, headers=None):
        super().__init__(status, payload)
        self.headers = headers or {}


TOKEN = _Reply(200, {"data": {"access_token": "a", "refresh_token": "r", "expires_in": 3600}})
# As psi70y's project saw it: "user credentials expired".
EXPIRED = _Reply(424, {"code": 1, "msg": "expired"})
STATION = _Reply(200, {"code": 0, "data": {"stationId": 42}})


class _Session:
    def __init__(self, gets):
        self.gets, self.posts, self.urls = list(gets), [], []
        self.tokens = []

    def post(self, url, **kwargs):
        self.posts.append(kwargs["data"]["grant_type"])
        return self.tokens.pop(0) if self.tokens else TOKEN

    def request(self, method, url, **kwargs):
        self.urls.append(url)
        return self.gets.pop(0)


class TestSession(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.object(api, "encrypt_password", return_value="ENC")
        patcher.start()
        self.addCleanup(patcher.stop)

    def _client(self, *gets):
        http = _Session(gets)
        return http, api.MySigenSession(http, "eu", "u@example.invalid", "p")

    async def test_reads_override_and_keeps_station_and_token(self):
        end = 1794760000000
        reply = _Reply(200, {"code": 0, "data": {"enable": True, "mode": 2, "endTime": end}})
        http, client = self._client(STATION, reply, reply)
        status = await client.async_override_status()
        await client.async_override_status()
        self.assertEqual((status.enabled, status.mode), (True, "hold_battery"))
        self.assertEqual(status.ends_at, datetime.fromtimestamp(end / 1000, tz=timezone.utc))
        self.assertEqual(http.posts, ["password"])
        self.assertEqual(len(http.urls), 3)
        self.assertTrue(http.urls[1].endswith("instant/manunal/42"))

    async def test_off_clears_mode_and_end(self):
        status = api.parse_override({"enable": False, "mode": "2", "endTime": "1794760000"})
        self.assertEqual((status.enabled, status.mode, status.ends_at), (False, None, None))

    async def test_on_or_off_must_be_stated_to_count_as_explicit(self):
        for raw, enabled in ((True, True), (False, False), (1, True), (0, False),
                             ("true", True), ("0", False)):
            status = api.parse_override({"enable": raw})
            self.assertEqual((status.enabled, status.explicit), (enabled, True), raw)
        for data in ({}, {"enable": None}, {"enable": ""}, {"enable": "maybe"}, {"enable": 2}):
            self.assertFalse(api.parse_override(data).explicit, data)

    async def test_seconds_and_unusable_end_times(self):
        self.assertIsNotNone(api.parse_override({"enable": 1, "endTime": 1794760000}).ends_at)
        for value in (None, "", 0, 3600, "x"):
            self.assertIsNone(api.parse_override({"enable": 1, "endTime": value}).ends_at)

    async def test_dropped_session_signs_in_again_once(self):
        ok = _Reply(200, {"code": 0, "data": {"enable": False}})
        http, client = self._client(STATION, _Reply(401, {}), ok)
        self.assertFalse((await client.async_override_status()).enabled)
        self.assertEqual(http.posts, ["password", "refresh_token"])

    async def test_expired_session_answered_with_424_signs_in_again(self):
        ok = _Reply(200, {"code": 0, "data": {"enable": False}})
        http, client = self._client(STATION, EXPIRED, ok, ok)
        self.assertFalse((await client.async_override_status()).enabled)
        self.assertEqual(http.posts, ["password", "refresh_token"])
        await client.async_override_status()
        self.assertEqual(len(http.posts), 2)

    async def test_spent_refresh_token_falls_back_to_the_password(self):
        ok = _Reply(200, {"code": 0, "data": {"enable": False}})
        for status in (400, 401, 424):
            http, client = self._client(STATION, EXPIRED, ok)
            http.tokens = [TOKEN, _Reply(status, {"code": 1})]
            await client.async_override_status()
            self.assertEqual(http.posts, ["password", "refresh_token", "password"])

    async def test_repeated_424_waits_longer_between_sign_ins(self):
        http, client = self._client(STATION, *[EXPIRED] * 400)
        clock = [1000.0]
        signed_in = []
        with patch.object(api.time, "monotonic", lambda: clock[0]):
            await client.async_station_id()
            # A read every 30 s for half an hour, always refused.
            for _ in range(60):
                before = len(http.posts)
                # Never an auth error: that would ask the user for the password.
                with self.assertRaises(api.MySigenConnectionError):
                    await client.async_override_status()
                if len(http.posts) > before:
                    signed_in.append(clock[0] - 1000)
                clock[0] += 30
            self.assertEqual(signed_in, [0, 60, 180, 420, 900, 1500])
            # The refresh token did not help the first time.
            self.assertEqual(http.posts[1:3], ["refresh_token", "password"])
            # After a calm hour a drop is handled at once again. The token
            # has run out by then, which is one ordinary sign-in more.
            clock[0] += 3600
            before = len(http.posts)
            http.gets = [EXPIRED, _Reply(200, {"code": 0, "data": {"enable": True}})]
            self.assertTrue((await client.async_override_status()).enabled)
            self.assertEqual(len(http.posts), before + 2)

    async def test_a_sign_in_that_fails_after_a_drop_waits_too(self):
        http, client = self._client(STATION, *[EXPIRED] * 5)
        await client.async_station_id()
        http.tokens = [_Reply(424, {"code": 1}), _Reply(500, None)]
        for _ in range(3):
            with self.assertRaises(api.MySigenConnectionError):
                await client.async_override_status()
        self.assertEqual(http.posts, ["password", "refresh_token", "password"])

    async def test_refused_password_after_the_token_ran_out_waits_longer(self):
        ok = _Reply(200, {"code": 0, "data": {"enable": True}})
        # HTTP 424 and 500 are faults; 401 still asks for the password.
        for status, error in ((424, api.MySigenConnectionError),
                              (500, api.MySigenConnectionError),
                              (401, api.MySigenAuthError)):
            http, client = self._client(STATION, ok)
            clock = [1000.0]
            tried = []
            with patch.object(api.time, "monotonic", lambda: clock[0]):
                await client.async_station_id()
                clock[0] = start = 5000.0
                http.tokens = [_Reply(424, {"code": 1})] + [_Reply(status, None)] * 100
                for _ in range(60):
                    before = http.posts.count("password")
                    with self.assertRaises(error):
                        await client.async_override_status()
                    if http.posts.count("password") > before:
                        tried.append(clock[0] - start)
                    clock[0] += 30
                self.assertEqual(tried, [0, 60, 180, 420, 900, 1500], status)
                # mySigen accepts the sign-in again.
                http.tokens = []
                clock[0] += 600
                self.assertTrue((await client.async_override_status()).enabled)

    async def test_sign_in_without_an_answer_is_tried_again_at_once(self):
        ok = _Reply(200, {"code": 0, "data": {"enable": True}})
        http, client = self._client(STATION, ok)
        with patch.object(http, "post", side_effect=TimeoutError):
            with self.assertRaises(api.MySigenConnectionError):
                await client.async_override_status()
        self.assertTrue((await client.async_override_status()).enabled)

    async def test_one_read_always_refused_never_needs_the_password(self):
        # With the password mySigen may email a code, so other reads that
        # work must keep the refresh token in use.
        ok = _Reply(200, {"code": 0, "data": {"enable": False}})
        http, client = self._client(STATION)
        clock = [1000.0]
        with patch.object(api.time, "monotonic", lambda: clock[0]):
            await client.async_station_id()
            for _ in range(120):
                http.gets = [EXPIRED, EXPIRED]
                with self.assertRaises(api.MySigenConnectionError):
                    await client.async_gateway()
                http.gets = [ok]
                await client.async_override_status()
                clock[0] += 60
        self.assertEqual(http.posts.count("password"), 1)
        self.assertGreater(len(http.posts), 5)

    async def test_one_read_always_refused_leaves_the_others_alone(self):
        ok = _Reply(200, {"code": 0, "data": {"enable": False}})
        http, client = self._client(STATION, EXPIRED, EXPIRED, ok, EXPIRED, ok)
        for refused in (True, False, True, False):
            if refused:
                with self.assertRaises(api.MySigenConnectionError):
                    await client.async_gateway()
            else:
                await client.async_override_status()
        self.assertEqual(http.posts, ["password", "refresh_token"])

    async def test_reads_refused_together_share_one_sign_in(self):
        class Http(_Session):
            def post(self, url, **kwargs):
                super().post(url, **kwargs)
                return _Reply(200, {"data": {
                    "access_token": f"t{len(self.posts)}", "refresh_token": "r", "expires_in": 3600}})

            def request(self, method, url, **kwargs):
                if url.endswith("station/home"):
                    return STATION
                fresh = kwargs["headers"]["Authorization"] == "Bearer t2"
                return Slow(200, {"code": 0, "data": {"enable": False}}) if fresh else Slow(
                    424, {"code": 1})

        class Slow(_Reply):
            async def __aenter__(self):
                await asyncio.sleep(0)
                return self

        http = Http([])
        client = api.MySigenSession(http, "eu", "u@example.invalid", "p")
        await client.async_station_id()
        await asyncio.gather(*(client.async_override_status() for _ in range(3)))
        self.assertEqual(len(http.posts), 2)

    async def test_second_refusal_is_an_auth_error(self):
        http, client = self._client(_Reply(200, {"code": 401}), _Reply(401, {}))
        with self.assertRaises(api.MySigenAuthError):
            await client.async_override_status()

    async def test_not_allowed_is_separate_from_signed_out(self):
        for reply in (_Reply(403, {}), _Reply(200, {"code": 403})):
            http, client = self._client(STATION, reply)
            with self.assertRaises(api.MySigenPermissionError) as caught:
                await client.async_override_status()
            self.assertIn("battery override", str(caught.exception))
            # No second sign-in: the session itself is fine.
            self.assertEqual(http.posts, ["password"])

    async def test_refusal_names_the_request(self):
        http, client = self._client(_Reply(401, {}), _Reply(401, {}))
        with self.assertRaises(api.MySigenAuthError) as caught:
            await client.async_override_status()
        self.assertIn("station: HTTP 401", str(caught.exception))

    async def test_rate_limit_carries_retry_after(self):
        http, client = self._client(STATION, _Reply(429, None, {"Retry-After": "120"}))
        with self.assertRaises(api.MySigenRateLimitError) as caught:
            await client.async_override_status()
        self.assertEqual(caught.exception.retry_after, 120)

    async def test_bad_answers_are_connection_errors(self):
        for reply in (_Reply(500, None), _Reply(200, {"code": 1234}), _Reply(200, {"code": 0, "data": []})):
            http, client = self._client(STATION, reply)
            with self.assertRaises(api.MySigenConnectionError):
                await client.async_override_status()


def _challenge(number):
    return _Reply(200, {"code": 2001, "msg": "mfa required", "data": {
        "challenge_id": f"secret-{number}", "masked_target": "u***@example.invalid", "expires_in": 300}})


class TestEmailedCode(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.object(api, "encrypt_password", return_value="ENC")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.saved = []

    def _client(self, tokens, gets=(), **kwargs):
        class Http(_Session):
            def post(self, url, **kwargs):
                self.forms.append(kwargs["data"])
                return super().post(url, **kwargs)

        async def save(token):
            self.saved.append(token)

        http = Http(gets)
        http.forms, http.tokens = [], list(tokens)
        return http, api.MySigenSession(http, "eu", "u", "p", save=save, **kwargs)

    async def test_the_password_is_sent_once_and_the_code_signs_in(self):
        http, client = self._client([_challenge(1), TOKEN], [STATION])
        clock = [1000.0]
        with patch.object(api.time, "monotonic", lambda: clock[0]):
            for _ in range(5):
                # Every password would email another code, so only one is sent.
                with self.assertRaises(api.MySigenCodeRequired) as caught:
                    await client.async_station_id()
                clock[0] += 7200
        self.assertEqual(http.posts, ["password"])
        self.assertNotIn("secret", str(caught.exception))
        self.assertTrue(client.waiting_for_code)
        await client.async_submit_code("123456")
        self.assertEqual(http.forms[1], {
            "grant_type": "login_mfa", "challenge_id": "secret-1", "verification_code": "123456"})
        self.assertFalse(client.waiting_for_code)
        self.assertEqual(await client.async_station_id(), "42")
        self.assertEqual(self.saved, ["r"])
        self.assertEqual(client.signed_in_with, "code")

    async def test_a_new_session_after_a_failed_setup_asks_for_no_second_code(self):
        guard = api.SignInGuard()
        http, client = self._client([_challenge(1)], guard=guard)
        with self.assertRaises(api.MySigenCodeRequired):
            await client.async_sign_in()
        http, client = self._client([], guard=guard)
        with self.assertRaises(api.MySigenCodeRequired):
            await client.async_sign_in()
        self.assertEqual(http.posts, [])
        # Signed in through the form meanwhile: the saved sign-in is used.
        client.restore("saved")
        await client.async_sign_in()
        self.assertEqual(http.posts, ["refresh_token"])
        self.assertIsNone(guard.refusal)
        # Refusals of another password say nothing about this one.
        guard.refusal = api.MySigenAuthError("x")
        api.MySigenSession(http, "eu", "u", "changed", guard=guard)
        self.assertIsNone(guard.refusal)

    async def test_the_form_can_use_the_code_the_connection_asked_for(self):
        clock = [1000.0]
        with patch.object(api.time, "monotonic", lambda: clock[0]):
            guard = api.SignInGuard()
            _, client = self._client([_challenge(1)], guard=guard)
            with self.assertRaises(api.MySigenCodeRequired):
                await client.async_sign_in()
            # Same password: no new email, and the first code signs in.
            http, form = self._client([TOKEN], guard=guard.with_valid_code())
            with self.assertRaises(api.MySigenCodeRequired):
                await form.async_sign_in()
            await form.async_submit_code("123456")
            self.assertEqual(http.posts, ["login_mfa"])
            # Another password starts anew, and the connection still waits.
            api.MySigenSession(http, "eu", "u", "changed", guard=guard.with_valid_code())
            self.assertTrue(client.waiting_for_code)
            # An old code is no use, so the form asks for a new one.
            clock[0] += 300
            self.assertIsNone(guard.with_valid_code())

    async def test_wrong_and_expired_codes(self):
        wrong, expired = (_Reply(200, {"code": code, "data": None}) for code in (2010, 2004))
        http, client = self._client([_challenge(1), wrong, _Reply(429, None), _Reply(500, None),
                                     expired])
        with self.assertRaises(api.MySigenCodeRequired):
            await client.async_sign_in()
        with self.assertRaises(api.MySigenCodeError) as caught:
            await client.async_submit_code("1")
        self.assertFalse(caught.exception.expired)
        for error in (api.MySigenRateLimitError, api.MySigenConnectionError):
            with self.assertRaises(error):
                await client.async_submit_code("2")
            self.assertTrue(client.waiting_for_code)
        with self.assertRaises(api.MySigenCodeError) as caught:
            await client.async_submit_code("3")
        self.assertTrue(caught.exception.expired)
        # Only now may the password be sent again.
        self.assertFalse(client.usable)
        await client.async_sign_in()
        self.assertEqual(http.posts[-1], "password")

    async def test_a_saved_sign_in_needs_no_password(self):
        fresh = _Reply(200, {"data": {"access_token": "b", "refresh_token": "r2", "expires_in": 3600}})
        kept = _Reply(200, {"data": {"access_token": "c", "expires_in": 3600}})
        http, client = self._client([fresh, kept], [STATION])
        client.restore("r1")
        await client.async_station_id()
        self.assertEqual(http.forms, [{"grant_type": "refresh_token", "refresh_token": "r1"}])
        self.assertEqual(self.saved, ["r2"])
        self.assertEqual(client.signed_in_with, "saved")
        # An answer without a new refresh token keeps the one in use.
        client._expires_at = 0.0
        await client.async_sign_in()
        self.assertEqual((client.refresh_token, self.saved), ("r2", ["r2"]))
        self.assertEqual(client.signed_in_with, "refresh")


if __name__ == "__main__":
    unittest.main()
