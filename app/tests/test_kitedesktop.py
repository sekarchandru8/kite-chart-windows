"""Tests for the Python side (app/kitedesktop.py and app/kitechart/).

Run from the project folder:
    python -m unittest discover -s app/tests -v

Every test works on a throw-away config in a temporary folder (never
data/config.json) and an in-memory stand-in for the system keyring (the real
one can't even be imported here), and all outgoing network connections are
blocked, so no test can reach Zerodha or change your real login.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import logging
import math
import os
import re
import shutil
import socket
import sys
import tempfile
import time
import subprocess
import unittest
from datetime import datetime
from unittest import mock
from urllib.parse import parse_qs, urlparse

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, APP_DIR)


# Twisted on Windows connects to itself (127.0.0.1) when its reactor is made:
# let it do that before the network is blocked.
from twisted.internet import reactor  # noqa: E402,F401


# ---- no network: blocked before the app is imported -------------------------
def _no_network(*_a, **_k):
    raise OSError("network access is disabled in tests")


socket.socket.connect = _no_network
socket.socket.connect_ex = _no_network
socket.create_connection = _no_network

# ---- no real keyring: `import keyring` fails from here on -------------------
sys.modules["keyring"] = None

import kitedesktop  # noqa: E402,F401  (after the network block on purpose; registers every route)
from kitechart import kite, kite_auth, localpages, store, ticker, tls, transfer, web, winapp  # noqa: E402

logging.getLogger("kitechart").setLevel(logging.CRITICAL)
logging.getLogger("werkzeug").setLevel(logging.CRITICAL)

HOST = {"Host": "127.0.0.1:5000"}
SAME_ORIGIN = {**HOST, "Origin": "http://127.0.0.1:5000"}


class MemoryVault:
    """Stand-in for the system keyring."""

    def __init__(self, data=None):
        self.data = dict(data or {})
        self.fail_get = self.fail_set = False
        self.calls = 0

    def get(self, field):
        self.calls += 1
        if self.fail_get:
            raise RuntimeError("keyring is locked")
        return self.data.get(field, "")

    def set(self, field, value):
        self.calls += 1
        if self.fail_set:
            raise RuntimeError("keyring refused")
        if value:
            self.data[field] = value
        else:
            self.data.pop(field, None)


class AppTestCase(unittest.TestCase):
    """Points the app at a fresh temporary config and a fresh KiteService."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kitechart-test-")
        self.cfg_path = os.path.join(self.tmp, "config.json")
        self._saved = (store.CONFIG_PATH, store.DATA_DIR)
        store.CONFIG_PATH = self.cfg_path
        store.DATA_DIR = self.tmp
        self.vault = MemoryVault()
        self.use_vault(lambda: self.vault)
        self._reset_service()
        self.client = web.app.test_client()

    def tearDown(self):
        store.CONFIG_PATH, store.DATA_DIR = self._saved
        self.use_vault(lambda: (_ for _ in ()).throw(ImportError("no keyring in tests")))
        self._reset_service()
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def use_vault(factory):
        """A fresh, unopened secrets store that will open `factory()`."""
        store._VAULT_FACTORY = factory
        store._vault, store._vault_state, store._secrets, store._rewrite_needed = None, "unopened", {}, False

    @staticmethod
    def _reset_service():
        # The one KiteService every module shares: wipe it (and any test
        # stand-ins set on it) back to a newly created state.
        kite.service.__dict__.clear()
        kite.service.__init__()

    # helpers
    def write_raw(self, text: str) -> None:
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            f.write(text)

    def write_cfg(self, data: dict) -> None:
        self.write_raw(json.dumps(data))

    def file_json(self) -> dict:
        """config.json exactly as on disk."""
        with open(self.cfg_path, encoding="utf-8") as f:
            return json.load(f)

    def saved(self) -> dict:
        """What the app has stored: config.json, with the login secrets from
        wherever they are kept (the keyring, or the file without one)."""
        data = self.file_json()
        k = data.setdefault("kite", {})
        for f in store.SECRET_FIELDS:
            k[f] = k.get(f) or self.vault.data.get(f, "")
        return data

    def logged_in(self, token_age: float = 60.0, **kite) -> None:
        """A saved config with keys, credentials and a token `token_age` s old."""
        self.write_cfg({"kite": {"api_key": "key1", "api_secret": "sec1", "user_id": "AB1234",
                                 "password": "pw", "access_token": "tok",
                                 "access_token_time": time.time() - token_age, **kite}})

    def post(self, path: str, body=None, headers=None):
        return self.client.post(path, json=body if body is not None else {}, headers=headers or SAME_ORIGIN)


# =============================================================================
# config.json: loading, repairing, saving
# =============================================================================
class ConfigStoreTests(AppTestCase):
    def test_missing_file_is_created_from_defaults(self):
        cfg = store.load()
        self.assertTrue(os.path.exists(self.cfg_path))
        self.assertEqual(cfg["kite"]["api_key"], "")
        self.assertEqual(cfg["active_page"], 1)

    def test_corrupt_or_wrong_type_file_falls_back_to_defaults(self):
        for text in ("{not json", "[1, 2, 3]", ""):
            with self.subTest(text=text):
                self.write_raw(text)
                cfg = store.load()
                self.assertEqual(cfg["nse"]["max_price"], 100000)
                self.assertEqual(len(cfg["charts"]), 4)

    def test_python_only_json_is_still_read(self):
        # NaN isn't strict JSON, but Python's json reads it, as the app always has
        self.write_raw('{"nse": {"min_price": NaN}}')
        self.assertTrue(math.isnan(store.load()["nse"]["min_price"]))

    def test_saved_values_kept_and_missing_keys_filled(self):
        self.write_cfg({"nse": {"min_price": 400}, "kite": {"api_key": "abc"}})
        cfg = store.load()
        self.assertEqual(cfg["nse"]["min_price"], 400)
        self.assertEqual(cfg["nse"]["max_price"], 100000)      # from defaults
        self.assertEqual(cfg["kite"]["api_key"], "abc")
        self.assertEqual(cfg["kite"]["access_token"], "")      # from defaults

    def test_invalid_values_are_repaired(self):
        self.write_cfg({
            "active_page": 9, "default_tf": "2hour", "plan_hidden": "yes",
            "nse": {"universe": "bse"},
            "hidden_tabs": [3, 3, 9, "a"],
            "locked_charts": [], "kite": {"access_token_date": "2026-01-01"},
        })
        cfg = store.load()
        self.assertEqual(cfg["active_page"], 1)
        self.assertEqual(cfg["default_tf"], "5minute")
        self.assertIs(cfg["plan_hidden"], False)
        self.assertEqual(cfg["nse"]["universe"], "all")
        self.assertEqual(cfg["hidden_tabs"], [3])
        self.assertNotIn("locked_charts", cfg)
        self.assertNotIn("access_token_date", cfg["kite"])

    def test_hiding_every_tab_is_undone(self):
        self.write_cfg({"hidden_tabs": [1, 2, 3, 4, 5, 6]})
        self.assertEqual(store.load()["hidden_tabs"], [])

    def test_every_page_has_exactly_four_chart_slots(self):
        self.write_cfg({"charts": [{"symbol": "INFY"}, {"symbol": "TCS"}],
                        "manual_charts": [{"symbol": str(i)} for i in range(6)]})
        cfg = store.load()
        for key in store.CHART_KEYS:
            self.assertEqual(len(cfg[key]), 4, key)
        self.assertEqual([c["symbol"] for c in cfg["charts"]], ["INFY", "TCS", "", ""])
        self.assertEqual([c["symbol"] for c in cfg["manual_charts"]], ["0", "1", "2", "3"])

    def test_watchlist_is_cleaned(self):
        self.write_cfg({"watchlist": [
            {"symbol": "INFY", "name": "Infosys"}, {"symbol": "INFY", "name": "dupe"},
            {"symbol": "  "}, "junk", None, {"symbol": "X" * 60, "name": "N" * 200},
        ]})
        wl = store.load()["watchlist"]
        self.assertEqual(wl[0], {"symbol": "INFY", "name": "Infosys"})
        self.assertEqual(len(wl), 2)
        self.assertEqual((len(wl[1]["symbol"]), len(wl[1]["name"])), (40, 120))

    def test_save_replaces_a_leftover_temp_file(self):
        tmp = self.cfg_path + ".tmp"
        with open(tmp, "w") as f:
            f.write("old")
        store.update(lambda c: c["nse"].update(min_price=123))
        self.assertFalse(os.path.exists(tmp))
        self.assertEqual(self.saved()["nse"]["min_price"], 123)


# =============================================================================
# Request guard: only the app's own pages may drive the backend
# =============================================================================
class RequestGuardTests(AppTestCase):
    def test_own_addresses_are_served(self):
        for host in ("127.0.0.1:5000", "localhost:5000", "127.0.0.1"):
            with self.subTest(host=host):
                self.assertEqual(self.client.get("/", headers={"Host": host}).status_code, 200)

    def test_foreign_host_is_refused(self):
        # DNS rebinding: an attacker's domain pointed at 127.0.0.1
        r = self.client.get("/api/config", headers={"Host": "evil.example:5000"})
        self.assertEqual(r.status_code, 403)

    def test_plain_text_post_from_a_website_does_nothing(self):
        self.logged_in()
        r = self.client.post("/api/logout", data="{}",
                             headers={**HOST, "Content-Type": "text/plain", "Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 415)
        self.assertEqual(self.saved()["kite"]["access_token"], "tok", "logout must not have run")

    def test_form_and_empty_posts_are_refused(self):
        self.logged_in()
        self.assertEqual(self.client.post("/api/logout", data={"a": "1"}, headers=HOST).status_code, 415)
        self.assertEqual(self.client.post("/api/logout", headers=HOST).status_code, 415)
        self.assertEqual(self.saved()["kite"]["access_token"], "tok")

    def test_cross_origin_json_post_cannot_change_keys(self):
        self.logged_in()
        for origin in ("https://evil.example", "http://127.0.0.1:8080", "null"):
            with self.subTest(origin=origin):
                r = self.post("/api/keys", {"api_key": "attacker", "api_secret": "x"}, {**HOST, "Origin": origin})
                self.assertEqual(r.status_code, 403)
        self.assertEqual(self.saved()["kite"]["api_key"], "key1")

    def test_same_origin_json_post_works(self):
        self.logged_in()
        self.assertEqual(self.post("/api/logout").status_code, 200)
        self.assertEqual(self.saved()["kite"]["access_token"], "")


# =============================================================================
# Login state, keys, logout
# =============================================================================
class AuthTests(AppTestCase):
    def test_status_when_nothing_is_saved(self):
        s = self.client.get("/api/status", headers=HOST).get_json()
        self.assertEqual((s["has_keys"], s["has_credentials"], s["logged_in"], s["session_expires_at"]),
                         (False, False, False, 0))

    def test_session_ends_after_8_hours_or_at_zerodhas_6am_logout(self):
        ist = lambda *t: datetime(*t, tzinfo=store.IST).timestamp()
        for login, end, why in (
            (ist(2026, 12, 21, 9, 0), ist(2026, 12, 21, 17, 0), "8h"),        # a day session: 8 h
            (ist(2026, 12, 21, 6, 30), ist(2026, 12, 21, 14, 30), "8h"),      # just after 06:00
            (ist(2026, 12, 21, 22, 0), ist(2026, 12, 22, 6, 0), "8h"),        # 8 h lands on 06:00
            (ist(2026, 12, 21, 23, 0), ist(2026, 12, 22, 6, 0), "zerodha"),   # evening: 7 h
            (ist(2026, 12, 22, 0, 4), ist(2026, 12, 22, 6, 0), "zerodha"),    # after midnight
            (ist(2026, 12, 22, 5, 59, 59), ist(2026, 12, 22, 6, 0), "zerodha"),
            (ist(2026, 12, 22, 6, 0), ist(2026, 12, 22, 14, 0), "8h"),        # at 06:00 itself
        ):
            with self.subTest(login=datetime.fromtimestamp(login, store.IST).strftime("%d %H:%M:%S")):
                self.assertEqual(kite_auth.session_end(login), (end, why))

    def test_status_counts_down_to_the_session_end(self):
        self.logged_in(token_age=60)
        s = self.client.get("/api/status", headers=HOST).get_json()
        end, why = kite_auth.session_end(time.time() - 60)
        self.assertTrue(s["logged_in"])
        self.assertAlmostEqual(s["session_expires_at"], end, delta=5)
        self.assertEqual(s["session_ends"], why)
        self.assertNotIn("session_seconds", s)                       # nothing on the page read it
        self.logged_in(token_age=8 * 3600 + 1)                        # past 8 h: over, whatever the hour
        s = self.client.get("/api/status", headers=HOST).get_json()
        self.assertEqual((s["logged_in"], s["session_expires_at"], s["session_ends"]), (False, 0, ""))

    def test_a_login_from_last_night_is_over_after_6am(self):
        # 23:30 -> 06:30 is only 7 h: the 8 h rule alone would still say logged in.
        login = datetime(2026, 12, 21, 23, 30, tzinfo=store.IST).timestamp()
        self.logged_in()
        store.update(lambda c: c["kite"].update(access_token_time=login))
        for hours_later, logged_in in ((6.4, True), (6.6, False)):          # 05:54, 06:06
            with self.subTest(at=hours_later), mock.patch.object(kite_auth.time, "time",
                                                                 return_value=login + hours_later * 3600):
                self.assertEqual(self.client.get("/api/status", headers=HOST).get_json()["logged_in"], logged_in)

    def test_config_never_sends_secret_or_password_to_the_page(self):
        self.logged_in()
        k = self.client.get("/api/config", headers=HOST).get_json()["kite"]
        self.assertNotIn("api_secret", k)
        self.assertNotIn("password", k)
        self.assertNotIn("access_token", k)
        self.assertTrue(k["has_secret"] and k["has_password"])
        self.assertNotIn("sec1", self.client.get("/api/config", headers=HOST).get_data(as_text=True))

    def test_keys_need_an_api_key_and_a_first_secret(self):
        self.assertEqual(self.post("/api/keys", {"api_secret": "s"}).status_code, 400)
        self.assertEqual(self.post("/api/keys", {"api_key": "k"}).status_code, 400)
        self.assertEqual(self.post("/api/keys", {"api_key": "k", "api_secret": "s"}).status_code, 200)
        self.assertEqual((self.saved()["kite"]["api_key"], self.saved()["kite"]["api_secret"]), ("k", "s"))

    def test_blank_fields_keep_what_is_saved(self):
        self.logged_in()
        self.assertEqual(self.post("/api/keys", {"api_key": "key1"}).status_code, 200)
        k = self.saved()["kite"]
        self.assertEqual((k["api_secret"], k["user_id"], k["password"]), ("sec1", "AB1234", "pw"))
        self.assertEqual(k["access_token"], "tok", "same key: still logged in")

    def test_password_kept_exactly_as_typed(self):
        self.logged_in()
        self.post("/api/keys", {"api_key": "key1", "password": " pass word "})
        self.assertEqual(self.saved()["kite"]["password"], " pass word ")

    def test_new_api_key_or_secret_logs_out(self):
        for change in ({"api_key": "key2"}, {"api_key": "key1", "api_secret": "sec2"}):
            with self.subTest(change=change):
                self.logged_in()
                self.post("/api/keys", change)
                self.assertEqual(self.saved()["kite"]["access_token"], "")

    def test_login_needs_saved_credentials_and_a_code(self):
        r = self.post("/api/login/start")                       # nothing saved
        self.assertEqual(r.status_code, 400)
        self.assertIn("API key", r.get_json()["error"])
        self.write_cfg({"kite": {"api_key": "k", "api_secret": "s"}})   # keys, no credentials
        r = self.post("/api/login/start")
        self.assertEqual(r.status_code, 400)
        self.assertIn("User ID and password", r.get_json()["error"])
        self.logged_in()
        r = self.post("/api/login", {"twofa": "  "})
        self.assertEqual(r.status_code, 400)
        self.assertIn("2FA", r.get_json()["error"])

    def test_callback_without_token(self):
        self.assertEqual(self.client.get("/callback", headers=HOST).status_code, 400)

    # ---- /callback: only the website login this app started -------------------
    def start_browser_login(self) -> str:
        """GET /login/browser -> Zerodha's login URL; returns the one-time state."""
        r = self.client.get("/login/browser", headers=HOST)
        self.assertEqual(r.status_code, 302)
        url = urlparse(r.headers["Location"])
        self.assertEqual((url.scheme, url.netloc, url.path), ("https", "kite.zerodha.com", "/connect/login"))
        q = parse_qs(url.query)
        self.assertEqual((q["v"], q["api_key"]), (["3"], ["key1"]))
        state = parse_qs(q["redirect_params"][0])["state"][0]
        self.assertGreaterEqual(len(state), 30)
        return state

    def callback(self, **args):
        return self.client.get("/callback", query_string=args, headers=HOST)

    def refused(self, **args):
        """A /callback that must be refused (and logged)."""
        kite._warn_seen.clear()                  # the warning is rate-limited
        with self.assertLogs("kitechart", "WARNING"):
            r = self.callback(**args)
        self.assertEqual(r.status_code, 400)
        return r

    def test_callback_refuses_a_login_the_app_did_not_start(self):
        self.logged_in()
        finished = []
        kite.service._finish_login = lambda key, secret, rt: finished.append(rt)
        for args in ({"request_token": "EVIL"},                          # no website login started
                     {"request_token": "EVIL", "state": "guess"}):
            self.assertIn("wasn't started from Kite Chart", self.refused(**args).get_data(as_text=True))
        state = self.start_browser_login()
        self.refused(request_token="EVIL", state=state + "x")
        self.assertEqual(finished, [])
        self.assertEqual(store.load()["kite"]["access_token"], "tok")   # the session is untouched
        # a wrong guess doesn't cancel the real login
        self.assertEqual(self.callback(request_token="RT1", state=state, action="login",
                                       status="success").status_code, 200)
        self.assertEqual(finished, ["RT1"])

    def test_callback_state_is_one_use_and_expires(self):
        self.logged_in()
        finished = []
        kite.service._finish_login = lambda key, secret, rt: finished.append(rt)
        state = self.start_browser_login()
        self.assertEqual(self.callback(request_token="RT1", state=state).status_code, 200)
        self.refused(request_token="RT2", state=state)                   # replay
        state = self.start_browser_login()
        at, st = kite.service._browser_login
        kite.service._browser_login = (at - kite_auth.BROWSER_LOGIN_SECONDS - 1, st)
        self.refused(request_token="RT3", state=state)                   # too late
        self.assertEqual(self.callback(request_token="RT4", state=state, status="cancelled").status_code, 400)
        self.assertEqual(finished, ["RT1"])

    def test_callback_messages_are_plain_text(self):
        self.logged_in()
        state = self.start_browser_login()
        def fail(key, secret, rt):
            raise kite.KiteError("Login failed: <script>alert(1)</script>")
        kite.service._finish_login = fail
        r = self.refused(request_token="<img src=x onerror=alert(1)>", state=state)
        self.assertEqual(r.mimetype, "text/plain")
        self.assertEqual(self.callback().mimetype, "text/plain")              # missing token

    def test_browser_login_needs_saved_keys(self):
        r = self.client.get("/login/browser", headers=HOST)
        self.assertEqual((r.status_code, r.mimetype), (400, "text/plain"))
        self.assertIn("API key", r.get_data(as_text=True))

    def test_logout_clears_the_token(self):
        self.logged_in()
        s = self.post("/api/logout").get_json()
        self.assertFalse(s["logged_in"])
        self.assertEqual((self.saved()["kite"]["access_token"], self.saved()["kite"]["access_token_time"]), ("", 0))


class LoginFlowTests(AppTestCase):
    """The 2FA login against a fake Zerodha (no network)."""

    class Resp:
        def __init__(self, url="", location="", body=None):
            self.url, self.headers, self._body = url, ({"Location": location} if location else {}), body

        def json(self):
            return self._body

    class Session:
        def __init__(self, posts=(), gets=()):
            self.posts, self.gets, self.get_urls = list(posts), list(gets), []

        def post(self, url, data=None, timeout=None):
            return self.posts.pop(0)

        def get(self, url, allow_redirects=True, timeout=None):
            self.get_urls.append(url)
            return self.gets.pop(0)

    def test_request_token_found_in_redirect_chain(self):
        sess = self.Session(gets=[self.Resp(location="/connect/finish?sess=1"),
                                  self.Resp(location="http://127.0.0.1:5000/callback?request_token=RT1&action=login")])
        self.assertEqual(kite.service._grab_request_token(sess, "key1"), "RT1")
        self.assertIn("api_key=key1", sess.get_urls[0])
        self.assertEqual(sess.get_urls[1], "https://kite.zerodha.com/connect/finish?sess=1")  # relative -> absolute

    def test_request_token_in_final_url(self):
        sess = self.Session(gets=[self.Resp(url="https://x/cb?request_token=RT2")])
        self.assertEqual(kite.service._grab_request_token(sess, "k"), "RT2")

    def test_missing_token_or_redirect_loop_is_reported(self):
        with self.assertRaisesRegex(kite.KiteError, "redirect URL"):
            kite.service._grab_request_token(self.Session(gets=[self.Resp(url="https://x/home")]), "k")
        loop = self.Session(gets=[self.Resp(location="/again") for _ in range(10)])
        with self.assertRaisesRegex(kite.KiteError, "Too many redirects"):
            kite.service._grab_request_token(loop, "k")

    def test_wrong_code_keeps_the_started_login_then_right_code_logs_in(self):
        self.logged_in(access_token="", access_token_time=0)
        sess = self.Session(
            posts=[self.Resp(body={"status": "error", "message": "Invalid TOTP"}),
                   self.Resp(body={"status": "success"})],
            gets=[self.Resp(location="http://127.0.0.1:5000/callback?request_token=RT9")])
        step1 = []
        kite.service._login_step1 = lambda u, p: step1.append((u, p)) or (sess, "req1", "app_code")
        finished = []
        kite.service._finish_login = lambda key, secret, rt: finished.append((key, secret, rt))

        r = self.post("/api/login", {"twofa": "111111"})
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "Invalid TOTP"))
        self.assertIsNotNone(kite.service._pending_login, "typing the code again needs no new password step")

        self.assertEqual(self.post("/api/login", {"twofa": "222222"}).status_code, 200)
        self.assertEqual(step1, [("AB1234", "pw")], "password sent to Zerodha once")
        self.assertEqual(finished, [("key1", "sec1", "RT9")])
        self.assertIsNone(kite.service._pending_login)

    def zerodha(self, *posts, gets=(), session=None):
        """Every step of the app's own login code runs; only Zerodha is fake:
        its two login pages (posts), the Connect redirects (gets) and the
        token exchange (generate_session)."""
        sess = self.Session(posts=posts, gets=gets or [self.Resp(location="http://127.0.0.1:5000/callback?request_token=RT7")])
        sent = []
        real_post = sess.post
        sess.post = lambda url, data=None, timeout=None: sent.append((url, dict(data))) or real_post(url)
        sess.headers = {}
        exchanged = []

        def generate_session(this, request_token, api_secret):
            exchanged.append((this.api_key, request_token, api_secret))
            if session is None:
                raise kite.KiteError("Token is invalid or has expired.")
            return session
        mock.patch.object(kite_auth.requests, "Session", lambda: sess).start()
        mock.patch.object(kite.FastKiteConnect, "generate_session", generate_session).start()
        self.addCleanup(mock.patch.stopall)
        return sent, exchanged

    def test_the_whole_login_from_password_to_saved_session(self):
        self.logged_in(access_token="", access_token_time=0)
        sent, exchanged = self.zerodha(
            self.Resp(body={"status": "success", "data": {"request_id": "req5", "twofa_type": "app_code"}}),
            self.Resp(body={"status": "success"}),
            session={"access_token": "fresh-token"})
        r = self.post("/api/login/start")                         # Login clicked: password goes now
        self.assertEqual(r.get_json(), {"twofa_type": "app_code"})
        self.assertEqual(sent[0], (kite_auth.KITE_LOGIN_URL, {"user_id": "AB1234", "password": "pw"}))
        r = self.post("/api/login", {"twofa": " 123456 "})        # then the code from the phone
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sent[1], (kite_auth.KITE_TWOFA_URL, {"user_id": "AB1234", "request_id": "req5",
                                   "twofa_value": "123456", "twofa_type": "app_code", "skip_session": ""}))
        self.assertEqual(exchanged, [("key1", "RT7", "sec1")])
        self.assertTrue(r.get_json()["logged_in"])
        self.assertEqual(self.saved()["kite"]["access_token"], "fresh-token")
        self.assertEqual(self.vault.data["access_token"], "fresh-token")     # in the keyring, not the file
        self.assertEqual(self.file_json()["kite"]["access_token"], "")
        self.assertAlmostEqual(self.saved()["kite"]["access_token_time"], time.time(), delta=5)

    def test_login_failures_say_what_went_wrong(self):
        self.logged_in(access_token="", access_token_time=0)
        self.zerodha(self.Resp(body={"status": "error", "message": "Invalid username or password."}))
        r = self.post("/api/login/start")
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "Invalid username or password."))
        mock.patch.stopall()

        self.zerodha(self.Resp(body={"status": "success", "data": {"request_id": "r", "twofa_type": "totp"}}),
                     self.Resp(body={"status": "success"}))        # token exchange refused (session=None)
        r = self.post("/api/login", {"twofa": "123456"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Login failed: Token is invalid", r.get_json()["error"])
        self.assertFalse(kite.service.status()["logged_in"])
        mock.patch.stopall()

        class Down:
            headers: dict = {}

            def post(self, *a, **k):
                raise ConnectionError("no route to host")
        mock.patch.object(kite_auth.requests, "Session", Down).start()
        r = self.post("/api/login", {"twofa": "123456"})
        self.assertIn("Could not reach Zerodha login: no route to host", r.get_json()["error"])
        self.assertIn("Enter your 2FA", self.post("/api/login", {"twofa": "  "}).get_json()["error"])
        self.write_cfg({"kite": {"api_key": "key1", "api_secret": "sec1"}})
        self.assertIn("User ID and password", self.post("/api/login/start").get_json()["error"])

    def test_an_expired_token_logs_out_on_the_next_call(self):
        self.logged_in()
        from kiteconnect.exceptions import TokenException
        forbidden = RuntimeError("Invalid `access_token`.")
        forbidden.code = 403                                   # a 403 that isn't a TokenException
        for err in (TokenException("Incorrect `api_key` or `access_token`."), forbidden):
            self.logged_in()
            with self.assertRaises(kite.SessionExpired):
                kite.service._call("Quote", mock.Mock(side_effect=err))
            self.assertFalse(kite.service.status()["logged_in"])
        with self.assertRaisesRegex(kite.KiteError, "Quote error: timed out"):
            kite.service._call("Quote", mock.Mock(side_effect=OSError("timed out")))


# =============================================================================
# Saving settings from the page
# =============================================================================
class ConfigPatchTests(AppTestCase):
    def test_only_known_filter_settings_are_saved(self):
        self.post("/api/config", {"nse": {"min_price": 500, "evil": 1}})
        nse = self.saved()["nse"]
        self.assertEqual(nse["min_price"], 500)
        self.assertNotIn("evil", nse)

    def test_login_details_cannot_be_changed_through_settings(self):
        self.logged_in()
        self.post("/api/config", {"kite": {"api_key": "x", "access_token": "forged"}, "server": {"port": 1}})
        cfg = self.saved()
        self.assertEqual((cfg["kite"]["api_key"], cfg["kite"]["access_token"]), ("key1", "tok"))
        self.assertEqual(cfg["server"]["port"], 5000)

    def test_chart_changes_merge_into_the_saved_chart(self):
        self.post("/api/config", {"charts": [{"symbol": "INFY", "indicators": {"sma": {"enabled": False}}}]})
        c = self.saved()["charts"][0]
        self.assertEqual(c["symbol"], "INFY")
        self.assertFalse(c["indicators"]["sma"]["enabled"])
        self.assertEqual(c["indicators"]["sma"]["periods"], [10, 20, 50, 100, 200])   # kept
        self.assertTrue(c["indicators"]["vwap"]["enabled"])                           # untouched

    def test_extra_chart_slots_and_bad_values_are_ignored(self):
        self.post("/api/config", {"charts": [{}] * 4 + [{"symbol": "FIFTH"}], "active_page": 42,
                                  "default_tf": "nope", "hidden_tabs": [1, 2, 3, 4, 5, 6], "plan_hidden": "x"})
        cfg = self.saved()
        self.assertEqual(len(cfg["charts"]), 4)
        self.assertEqual((cfg["active_page"], cfg["default_tf"], cfg["hidden_tabs"], cfg["plan_hidden"]),
                         (1, "5minute", [], False))

    def test_valid_page_settings_are_saved(self):
        self.post("/api/config", {"active_page": 3, "default_tf": "minute", "hidden_tabs": [2], "plan_hidden": True,
                                  "watchlist": [{"symbol": "TCS", "name": "Tata"}, {"symbol": "TCS"}]})
        cfg = self.saved()
        self.assertEqual((cfg["active_page"], cfg["default_tf"], cfg["hidden_tabs"], cfg["plan_hidden"]),
                         (3, "minute", [2], True))
        self.assertEqual(cfg["watchlist"], [{"symbol": "TCS", "name": "Tata"}])


# =============================================================================
# Data routes while not logged in (must fail cleanly, never crash)
# =============================================================================
class LoggedOutDataTests(AppTestCase):
    def test_lists_without_keys(self):
        r = self.client.get("/api/lists", headers=HOST)
        self.assertEqual(r.status_code, 502)
        self.assertIn("API key", r.get_json()["error"])

    def test_lists_and_candles_after_the_session_expired(self):
        self.logged_in(token_age=9 * 3600)
        r = self.client.get("/api/lists", headers=HOST)
        self.assertEqual((r.status_code, r.get_json()["code"]), (401, "session_expired"))
        r = self.client.get("/api/candles?symbol=INFY&interval=5minute", headers=HOST)
        self.assertEqual((r.status_code, r.get_json()["code"]), (401, "session_expired"))

    def test_candles_need_a_symbol(self):
        self.assertEqual(self.client.get("/api/candles", headers=HOST).status_code, 400)

    def test_search_box_stays_quiet_when_logged_out(self):
        self.assertEqual(self.client.get("/api/search?q=", headers=HOST).get_json(), {"results": []})
        r = self.client.get("/api/search?q=INF", headers=HOST)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["results"], [])

    def test_frontend_files_are_served(self):
        page = self.client.get("/", headers=HOST).get_data(as_text=True)
        # chart library: a local copy (no internet needed) that matches its integrity hash
        self.assertNotRegex(page, r'<script[^>]+src="https?://')
        m = re.search(r'<script src="(/static/vendor/[^"]+)"\s+integrity="(sha384-[^"]+)"', page)
        self.assertIsNotNone(m)
        lib = self.client.get(m.group(1), headers=HOST)
        self.assertEqual((lib.status_code, lib.mimetype), (200, "application/javascript"))
        self.assertEqual("sha384-" + base64.b64encode(hashlib.sha384(lib.data).digest()).decode(), m.group(2))
        self.assertIn(b"Lightweight Charts", lib.data[:300])
        # every script file, in load order, with the ?v= fingerprint
        srcs = re.findall(r'<script src="/static/js/([\w.-]+)\?v=\w+"', page)
        self.assertEqual(tuple(srcs), web.JS_FILES)
        for name in web.JS_FILES:
            with self.subTest(script=name):
                js = self.client.get(f"/static/js/{name}", headers=HOST)
                self.assertEqual((js.status_code, js.mimetype), (200, "application/javascript"))
                self.assertEqual(js.headers["Cache-Control"], "no-store, must-revalidate")
                self.assertEqual(js.get_data(as_text=True), web.JS_SOURCES[name])
        self.assertIn("boot();", web.JS_SOURCES["boot.js"])
        self.assertEqual(self.client.get("/static/app.js", headers=HOST).status_code, 404)  # the old single file


class SecretsTests(AppTestCase):
    """API secret, password and access token live in the system keyring."""

    def test_saved_secrets_go_to_the_keyring_not_the_file(self):
        self.post("/api/keys", {"api_key": "k", "api_secret": "s", "user_id": "AB1234", "password": "pw"})
        k = self.file_json()["kite"]
        self.assertEqual((k["api_key"], k["user_id"]), ("k", "AB1234"))
        self.assertEqual((k["api_secret"], k["password"], k["access_token"]), ("", "", ""))
        self.assertEqual(self.vault.data, {"api_secret": "s", "password": "pw"})
        self.assertEqual(store.load()["kite"]["api_secret"], "s")
        st = self.client.get("/api/status", headers=HOST).get_json()
        self.assertTrue(st["has_keys"] and st["has_credentials"])
        self.assertEqual(store.secrets_where(), "Windows Credential Manager")

    def test_secrets_an_older_version_saved_move_into_the_keyring(self):
        self.logged_in()                      # config.json with all three secrets in it
        cfg = store.load()
        self.assertEqual(self.vault.data, {"api_secret": "sec1", "password": "pw", "access_token": "tok"})
        k = self.file_json()["kite"]
        self.assertEqual((k["api_secret"], k["password"], k["access_token"]), ("", "", ""))
        self.assertEqual((k["api_key"], k["user_id"]), ("key1", "AB1234"))
        self.assertGreater(k["access_token_time"], 0)
        self.assertEqual(cfg["kite"]["access_token"], "tok")
        self.assertTrue(self.client.get("/api/status", headers=HOST).get_json()["logged_in"])

    def test_logout_removes_the_token_from_the_keyring(self):
        self.logged_in()
        store.load()
        self.post("/api/logout")
        self.assertNotIn("access_token", self.vault.data)
        self.assertEqual(self.vault.data["password"], "pw")

    def test_keyring_is_read_once_then_kept_in_memory(self):
        self.logged_in()
        store.load()
        calls = self.vault.calls
        for _ in range(20):
            store.load()
            self.client.get("/api/status", headers=HOST)
        self.assertEqual(self.vault.calls, calls)

    def test_without_a_keyring_secrets_stay_in_the_file(self):
        self.use_vault(lambda: (_ for _ in ()).throw(ImportError("No module named 'keyring'")))
        with self.assertLogs("kitechart", "WARNING") as logs:
            self.post("/api/keys", {"api_key": "k", "api_secret": "s", "password": "pw"})
        self.assertIn("kept in config.json", logs.output[0])
        k = self.file_json()["kite"]
        self.assertEqual((k["api_secret"], k["password"]), ("s", "pw"))
        self.assertEqual(store.secrets_where(), "config.json (no keyring)")

    def test_a_refusing_keyring_never_loses_a_secret(self):
        self.vault.fail_set = True
        self.logged_in()
        with self.assertLogs("kitechart", "WARNING"):
            self.assertEqual(store.load()["kite"]["password"], "pw")
        self.assertEqual(self.file_json()["kite"]["password"], "pw")   # still in the file
        self.post("/api/keys", {"api_key": "key1", "password": "new pw"})
        self.assertEqual(self.file_json()["kite"]["password"], "new pw")

    def test_a_keyring_that_fails_later_never_loses_a_secret(self):
        self.logged_in()
        store.load()                          # all three now in the keyring, file blanked
        self.assertEqual(self.file_json()["kite"]["api_secret"], "")
        self.vault.fail_set = True            # then it refuses a save
        with self.assertLogs("kitechart", "WARNING"):
            self.post("/api/keys", {"api_key": "key1", "password": "new pw"})
        k = self.file_json()["kite"]          # everything lands in the file instead
        self.assertEqual((k["password"], k["api_secret"], k["access_token"]), ("new pw", "sec1", "tok"))
        self.assertEqual(store.load()["kite"]["password"], "new pw")

    def test_a_locked_keyring_falls_back_to_the_file(self):
        self.vault.fail_get = True
        self.logged_in()
        with self.assertLogs("kitechart", "WARNING"):
            self.assertEqual(store.load()["kite"]["api_secret"], "sec1")

    def test_a_keyring_that_never_answers_times_out(self):
        import threading
        never = threading.Event()
        self.use_vault(lambda: never.wait() or self.vault)
        old, store.KEYRING_TIMEOUT = store.KEYRING_TIMEOUT, 0.2
        try:
            self.logged_in()
            start = time.monotonic()
            with self.assertLogs("kitechart", "WARNING") as logs:
                self.assertEqual(store.load()["kite"]["password"], "pw")
            self.assertLess(time.monotonic() - start, 5)
            self.assertIn("did not answer", logs.output[0])
        finally:
            store.KEYRING_TIMEOUT = old
            never.set()

    def test_a_missing_config_file_does_not_wipe_the_keyring(self):
        self.vault.data = {"api_secret": "s", "password": "pw"}
        cfg = store.load()                    # no config.json yet: created from defaults
        self.assertTrue(os.path.exists(self.cfg_path))
        self.assertEqual(self.vault.data, {"api_secret": "s", "password": "pw"})
        self.assertEqual(cfg["kite"]["api_secret"], "s")


class TransferTests(AppTestCase):
    """The encrypted login copy that moves with the folder (transfer.py)."""

    LOGIN = {"api_key": "k", "api_secret": "s3cret", "user_id": "AB1234", "password": "pa ss"}

    def setUp(self):
        super().setUp()
        p = mock.patch.object(transfer, "SCRYPT_N", 2 ** 10)     # fast
        p.start()
        self.addCleanup(p.stop)
        self.path = os.path.join(self.tmp, "login-transfer.json")

    def status(self):
        return self.client.get("/api/status", headers=HOST).get_json()

    def new_pc(self):
        """The same folder with an empty keyring."""
        self.vault = MemoryVault()
        self.use_vault(lambda: self.vault)
        self._reset_service()

    def test_the_login_moves_to_a_new_pc(self):
        self.assertEqual(self.post("/api/keys", {**self.LOGIN, "passphrase": "correct horse"}).status_code, 200)
        with open(self.path) as f, open(self.cfg_path) as c:
            text = f.read() + c.read()
        for secret in ("s3cret", "pa ss", "correct horse"):
            self.assertNotIn(secret, text)
        self.assertFalse(self.status()["can_restore"])
        self.new_pc()
        self.assertTrue(self.status()["can_restore"])
        r = self.post("/api/keys/restore", {"passphrase": "wrong horse"})
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "Wrong passphrase."))
        self.assertTrue(self.status()["can_restore"])
        r = self.post("/api/keys/restore", {"passphrase": "correct horse"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["has_keys"] and r.get_json()["has_credentials"])
        self.assertFalse(r.get_json()["can_restore"])
        k = store.load()["kite"]
        self.assertEqual({f: k[f] for f in self.LOGIN}, self.LOGIN)

    def test_a_password_changed_later_reaches_the_copy(self):
        self.post("/api/keys", {**self.LOGIN, "passphrase": "correct horse"})
        self.post("/api/keys", {"api_key": "k", "password": "newer"})
        self.new_pc()
        self.post("/api/keys/restore", {"passphrase": "correct horse"})
        self.assertEqual(store.load()["kite"]["password"], "newer")

    def test_no_copy_unless_asked_and_short_passphrases_refused(self):
        self.post("/api/keys", self.LOGIN)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(self.post("/api/keys", {**self.LOGIN, "passphrase": "short"}).status_code, 400)
        self.assertFalse(os.path.exists(self.path))

    def test_a_damaged_copy_is_explained(self):
        for text in ("", "[]", "{}", '{"salt": 1, "nonce": 2, "data": 3}'):
            with open(self.path, "w") as f:
                f.write(text)
            r = self.post("/api/keys/restore", {"passphrase": "correct horse"})
            self.assertEqual(r.status_code, 400, text)
            self.assertIn("damaged", r.get_json()["error"])

    def test_the_page_never_gets_the_key(self):
        self.post("/api/keys", {**self.LOGIN, "passphrase": "correct horse"})
        k = self.client.get("/api/config", headers=HOST).get_json()["kite"]
        self.assertTrue(k["has_transfer"])
        self.assertFalse(set(store.SECRET_FIELDS) & set(k))


class LoggingTests(AppTestCase):
    """Failures that used to vanish (`except: pass`) now leave one log line."""

    def test_websocket_errors_are_logged_once_a_minute(self):
        from kitechart import ticker
        kite._warn_seen.clear()
        with self.assertLogs("kitechart", "WARNING") as logs:
            for _ in range(5):
                ticker.ticker_hub._on_error(None, 1006, "connection lost")
        self.assertEqual(len(logs.output), 1)
        self.assertIn("live ticks: websocket error (1006 connection lost)", logs.output[0])

    def test_failed_resubscribe_after_reconnect_is_logged(self):
        from kitechart import ticker
        hub = ticker.ticker_hub

        class BrokenSocket:
            MODE_QUOTE = "quote"

            def subscribe(self, toks):
                raise ConnectionError("socket gone")

        kite._warn_seen.clear()
        hub._tokens.add(1)
        try:
            with self.assertLogs("kitechart", "WARNING") as logs:
                hub._on_connect(BrokenSocket(), None)
        finally:
            hub._tokens.discard(1)
        self.assertIn("re-subscribe after connect failed", logs.output[0])


class FloorplanTests(AppTestCase):
    """The Floorplan tab inspects the app itself (its files, routes and scripts),
    so it is the first thing a file move or rename breaks."""

    def test_floorplan_sees_every_route_file_and_script(self):
        r = self.client.get("/x/floorplan", headers=HOST)
        page = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertRegex(page, r"all \d+ routes the page calls are served")
        self.assertNotIn("the page calls routes the server", page)
        self.assertRegex(page, r"kitedesktop\.py \+ kitechart/ running \(pid \d+, \d+ lines in \d+ files\)")
        self.assertIn(f"{len(web.JS_FILES)} script files, all served and loaded in order", page)
        for name in web.JS_FILES:
            with self.subTest(script=name):
                self.assertIn(f"/static/js/{name}", page)
        self.assertNotIn('class="chip idle"', page)      # every route box has a known user


# =============================================================================
# bad requests and unexpected errors: always a JSON answer, never a crash
# =============================================================================
class BadInputTests(AppTestCase):
    def raw_post(self, path: str, data: str):
        return self.client.post(path, data=data, content_type="application/json", headers=SAME_ORIGIN)

    def test_malformed_bodies_get_a_clear_400_not_a_crash(self):
        self.logged_in()
        for data in ("not json", "[1, 2]", "42", "null", '{"api_key": 5, "api_secret": ["x"]}'):
            with self.subTest(body=data):
                r = self.raw_post("/api/keys", data)
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.get_json()["error"], "api_key required")
                r = self.raw_post("/api/login", data)
                self.assertEqual(r.status_code, 400)
                self.assertIn("2FA", r.get_json()["error"])
        self.assertEqual(store.load()["kite"]["api_key"], "key1")           # nothing was changed

    def test_config_patch_ignores_wrongly_typed_parts(self):
        before = store.load()
        r = self.post("/api/config", {
            "nse": {"min_volume": "lots", "auto_apply": 1, "universe": 7, "lev_value": 5,
                    "trade_amount": True, "not_a_setting": 1},
            "charts": "AAAA",                                   # not a list
            "manual_charts": [{"symbol": "SBIN", "indicators": {"sma": "on", "vwap": {"enabled": False}}}],
            "watchlist_chart": ["x"],
        })
        self.assertEqual(r.status_code, 200)
        after = store.load()
        self.assertEqual(after["nse"], {**before["nse"], "lev_value": 5})   # only the number for a number
        self.assertEqual(after["charts"], before["charts"])
        ch = after["manual_charts"][0]
        self.assertEqual(ch["symbol"], "SBIN")
        self.assertEqual(ch["indicators"]["sma"], before["manual_charts"][0]["indicators"]["sma"])
        self.assertFalse(ch["indicators"]["vwap"]["enabled"])
        self.assertEqual(after["watchlist_chart"], before["watchlist_chart"])
        self.assertEqual(self.raw_post("/api/config", "[]").status_code, 200)   # nothing to apply

    def test_subscribe_takes_only_a_list_of_symbols(self):
        seen = []
        orig = web.ticker_hub.set_symbols
        web.ticker_hub.set_symbols = lambda syms, client="main": seen.append((syms, client))
        try:
            self.assertEqual(self.post("/api/subscribe", {"symbols": "SBIN"}).get_json()["count"], 0)
            self.post("/api/subscribe", {"symbols": ["SBIN", 5, "", None, "TCS"], "client": ["x"]})
        finally:
            web.ticker_hub.set_symbols = orig
        self.assertEqual(seen, [([], "main"), (["SBIN", "TCS"], "main")])

    def test_nan_goes_out_as_null_so_the_reply_still_parses(self):
        import json
        nan = float("nan")
        kite.service.status = lambda: {"logged_in": False, "x": [1.5, nan, float("inf")], "y": {"z": nan}}
        r = self.client.get("/api/status", headers=HOST)
        body = json.loads(r.data, parse_constant=lambda c: self.fail(f"{c} in a reply"))
        self.assertEqual((body["x"], body["y"]), ([1.5, None, None], {"z": None}))
        sse = ticker._sse_ticks([{"s": "SBIN", "l": nan}])
        self.assertEqual(json.loads(sse[len(b"data: "):]), {"ticks": [{"s": "SBIN", "l": None}]})

    def test_unexpected_errors_are_logged_and_answered_as_json(self):
        def broken():
            raise RuntimeError("disk on fire")
        kite.service.status = broken
        with self.assertLogs("kitechart", "ERROR") as logs:
            r = self.client.get("/api/status", headers=HOST)
        self.assertEqual(r.status_code, 500)
        self.assertEqual(r.get_json()["error"], "Internal error (RuntimeError): disk on fire")
        self.assertIn("GET /api/status failed", logs.output[0])
        self.assertIn("Traceback", "\n".join(logs.output))
        r = self.client.get("/api/no-such-route", headers=HOST)
        self.assertEqual((r.status_code, r.is_json), (404, True))
        self.assertIn("error", r.get_json())
        r = self.client.get("/no-such-page", headers=HOST)
        self.assertEqual(r.status_code, 404)                      # pages keep Flask's own 404


# =============================================================================
# the log the app writes (data/kitechart.log): plain, readable text
# =============================================================================
class ServerLogTests(unittest.TestCase):
    def test_server_starts_quietly_and_logs_plain_text(self):
        probe = os.path.join(APP_DIR, "tests", "server_probe.py")
        r = subprocess.run([sys.executable, "-B", probe], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "done", r.stderr[-2000:])
        log_text = r.stderr
        self.assertRegex(log_text, r"INFO Kite Chart started: http://127\.0\.0\.1:\d+")
        for noise in ("Serving Flask app", "development server", "Press CTRL+C", "Debug mode"):
            self.assertNotIn(noise, log_text)
        self.assertNotIn("\x1b", log_text, "terminal colour codes in the log file")
        self.assertIn('"GET /api/no-such-route HTTP/1.1" 404', log_text)      # failures are kept
        self.assertNotIn("/api/status", log_text)                            # routine successes aren't


# =============================================================================
# certificate checks on the connections to Zerodha
# =============================================================================
class TlsTests(AppTestCase):
    def test_tick_websocket_checks_the_server_certificate(self):
        """Local TLS servers (tls_probe.py, its own process): a fake ws.kite.trade
        must not get the access token; a trusted certificate with the right
        name does (so the check isn't simply refusing everything)."""
        probe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tls_probe.py")
        r = subprocess.run([sys.executable, "-I", probe], capture_output=True, text=True, timeout=60)
        got = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(got["impostor"], "", "sent the access token to a fake server")
        self.assertEqual(got["wrong_name"], "", "accepted a certificate for another name")
        self.assertIn("access_token=SECRET", got["trusted"])

    def test_the_ticker_connects_with_those_checks(self):
        seen = []
        orig = (ticker.connectWS, ticker._start_reactor)
        ticker.connectWS = lambda factory, contextFactory=None, timeout=30: seen.append(contextFactory)
        ticker._start_reactor = lambda threaded: None
        try:
            ticker.FastKiteTicker("key1", "tok").connect(threaded=True, disable_ssl_verification=True)
        finally:
            ticker.connectWS, ticker._start_reactor = orig
        self.assertEqual(len(seen), 1)
        self.assertEqual(type(seen[0]).__name__, "ClientTLSOptions")   # not ClientContextFactory
        self.assertEqual(seen[0]._hostname, "ws.kite.trade")

    def test_https_uses_the_system_certificates(self):
        import requests
        self.assertGreater(len(tls._windows_roots()), 5)
        verify = requests.Session().merge_environment_settings(
            "https://api.kite.trade", {}, None, True, None)["verify"]
        self.assertEqual(verify, os.environ.get("REQUESTS_CA_BUNDLE"))
        self.assertTrue(os.path.isfile(verify))


class WindowsTests(AppTestCase):
    """What only the Windows version does (winapp.py, store.write_private)."""

    def test_settings_are_kept_out_of_onedrive_and_the_app_folder(self):
        code = "from kitechart import store; print(store.DATA_DIR)"
        env = {k: v for k, v in os.environ.items() if k != "KITE_DATA_DIR"}
        env["LOCALAPPDATA"] = self.tmp
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=APP_DIR, env=env, timeout=60)
        self.assertEqual(r.stdout.strip(), os.path.join(self.tmp, "Kite Chart"), r.stderr)

    def test_saving_waits_for_a_file_that_is_open_elsewhere(self):
        import threading
        store.load()
        f = open(self.cfg_path, "rb")                    # Windows won't replace an open file
        timer = threading.Timer(0.3, f.close)
        timer.start()
        try:
            store.update(lambda c: c["nse"].update(min_price=77))
        finally:
            timer.join()
        self.assertEqual(self.saved()["nse"]["min_price"], 77)

    def test_only_one_copy_runs(self):
        name = f"KiteChart-test-{os.getpid()}"
        code = f"from kitechart import winapp; print(winapp.only_copy({name!r}))"

        def other():
            return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=APP_DIR,
                                  timeout=60).stdout.strip()
        old = winapp._mutex
        try:
            self.assertTrue(winapp.only_copy(name))
            self.assertEqual(other(), "False")
            winapp._kernel32.CloseHandle(ctypes.c_void_p(winapp._mutex))    # this copy ends
            self.assertEqual(other(), "True")
        finally:
            winapp._mutex = old

    def test_a_port_in_use_is_refused_not_shared(self):
        from kitechart import desktop
        first = desktop.start_server(0)
        try:
            with self.assertRaises((OSError, SystemExit)), mock.patch("sys.stderr"):
                desktop.start_server(first.port)
        finally:
            first.shutdown()
            first.server_close()

    def test_the_log_is_trimmed_to_its_last_lines(self):
        path = os.path.join(self.tmp, "kitechart.log")
        winapp.trim_log(path)                            # none yet: nothing happens
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(f"{i} {'x' * 400}\n" for i in range(6000))
        winapp.trim_log(path)
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual((len(lines), lines[-1].split()[0]), (5000, "5999"))

    def test_pages_are_answered_without_the_network(self):
        here = "http://127.0.0.1:5000"
        for method, uri, want in (("GET", here + "/", True), ("GET", here + "/api/candles?symbol=SBIN", True),
                                  ("POST", here + "/api/logout", False), ("GET", here + "/api/stream?client=main", False),
                                  ("GET", here + "/callback?request_token=x", False), ("GET", "https://kite.zerodha.com/", False),
                                  ("GET", "http://127.0.0.1:50001/", False), ("GET", "http://127.0.0.1:5000@evil.example/", False)):
            with self.subTest(uri=uri):
                self.assertIs(localpages.answers(method, uri, here), want)
        body, status, headers = localpages.reply(here + "/?popout=1", here)
        self.assertEqual((status, body), (200, web._frontend()["page"]))
        self.assertIn("Content-Type: text/html", headers)
        body, status, _ = localpages.reply(here + "/api/candles?interval=day", here)
        self.assertEqual((status, json.loads(body)["error"]), (400, "symbol required"))

    def test_a_window_is_loaded_again_until_its_page_has_started(self):
        import threading
        loads, closed = [], threading.Event()

        class Window:
            class events:
                pass

            def load_url(self, url):
                loads.append(url)
                if len(loads) == 2:                      # the second try gets through
                    app_client.get("/api/stream?client=popout-x", headers=HOST, buffered=False).close()
        app_client, Window.events.closed = self.client, closed
        with mock.patch.object(web, "PAGE_WAITS", (0.05,) * 6):
            up = web.expect_page("popout-x")
            web.keep_loading(Window(), "http://127.0.0.1:5000/?w=popout-x", up)
            self.assertTrue(up.wait(5))
            time.sleep(0.3)
            self.assertEqual(len(loads), 2)              # and no more after that
            closed.set()                                 # a closed window is left alone
            web.keep_loading(Window(), "u", web.expect_page("popout-y"))
            time.sleep(0.3)
        self.assertEqual(len(loads), 2)

    def test_the_ram_meter_sees_this_process(self):
        j = self.client.get("/api/mem", headers=HOST).get_json()
        self.assertIn(os.getpid(), [p["pid"] for p in j["procs"]])
        self.assertGreater(j["app_mb"], 1)
        self.assertGreater(j["sys_total_mb"], j["sys_used_mb"])


class FloorplanDrawingTests(AppTestCase):
    def test_text_fits_its_box_and_only_checked_boxes_have_a_dot(self):
        from kitechart import floorplan
        page = floorplan._floorplan_html()
        labels = re.findall(r'class="ct">([^<]*)<', page)
        self.assertGreater(len(labels), 20)
        self.assertLessEqual(max(map(len, labels)), 17)                        # 118 px wide pills
        self.assertIn("/api/keys/restore", labels)                              # just fits: not cut
        self.assertIn("/static/vendor/lightweight-charts", page)               # whole name in the tooltip
        nodes = re.findall(r'<g class="node (\w+)" data-k="[^"]*">(.*?)</g>', page, re.S)
        self.assertEqual({st for st, body in nodes if "<circle" not in body}, {"plain"})
        for st, body in nodes:
            if st != "plain":
                self.assertIn(f'r="5" fill="{floorplan._FP_COLOR[st]}"', body)


class BrokerageRatesTests(AppTestCase):
    def test_floorplan_reports_when_the_rates_were_checked(self):
        import kitecore
        from kitechart import floorplan
        checked = kitecore.brokerage_report([])["rates_checked"]
        st, msg = floorplan._fp_brk_rates(None)
        self.assertEqual(st, floorplan.FP_OK, msg)
        self.assertIn(f"Zerodha rates checked {checked}", msg)
        old = floorplan.RATES_STALE_DAYS
        floorplan.RATES_STALE_DAYS = -1                      # pretend it is long ago
        try:
            st, msg = floorplan._fp_brk_rates(None)
        finally:
            floorplan.RATES_STALE_DAYS = old
        self.assertEqual(st, floorplan.FP_FAIL)
        self.assertIn("zerodha.com/charges", msg)


if __name__ == "__main__":
    unittest.main()
