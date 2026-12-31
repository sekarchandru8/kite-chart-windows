"""Kite login: the session (8 h, or until Zerodha's 6 AM logout), the Login button's User ID + password + 2FA
flow against Zerodha's web login, the request_token exchange, and the
authenticated client every other call goes through."""

from __future__ import annotations

import hmac
import secrets
import time
from datetime import datetime, timedelta
from urllib.parse import parse_qs, quote, urljoin, urlparse

import requests

from kiteconnect.exceptions import TokenException

from . import transfer
from .store import IST, load, update
from .kite_client import FastKiteConnect, KiteError, ServiceState, SessionExpired, _looks_like_bad_token


# How long a login lasts: 8 hours, but never past 06:00 IST, when Zerodha ends
# every login (its access tokens expire then each day). The page counts down
# to whichever comes first and logs off on reaching it. Should Zerodha reject
# the token earlier anyway, the TokenException logs the app off then.
SESSION_VALID_SECONDS = 8 * 3600
ZERODHA_LOGOUT_HOUR = 6          # 06:00 IST


def session_end(login_time: float) -> tuple[float, str]:
    """(epoch second the login made at `login_time` ends, why): "8h", or
    "zerodha" when Zerodha's next 06:00 IST logout comes first."""
    t = datetime.fromtimestamp(login_time, IST)
    cutoff = t.replace(hour=ZERODHA_LOGOUT_HOUR, minute=0, second=0, microsecond=0)
    if cutoff <= t:                  # 06:00 today has passed: tomorrow's
        cutoff += timedelta(days=1)
    eight = login_time + SESSION_VALID_SECONDS
    return (cutoff.timestamp(), "zerodha") if cutoff.timestamp() < eight else (eight, "8h")

# Zerodha's own (undocumented) web-login endpoints. We POST the remembered
# User ID + password, then the 2FA/TOTP code the user types, to obtain the
# session cookie, then walk the Kite Connect redirect to grab a request_token.
KITE_LOGIN_URL = "https://kite.zerodha.com/api/login"
KITE_TWOFA_URL = "https://kite.zerodha.com/api/twofa"
KITE_CONNECT_URL = "https://kite.zerodha.com/connect/login"

# How long a login started by the Login button stays usable for the code.
LOGIN_PENDING_SECONDS = 240

# How long a login through Zerodha's website (the API-keys box link) may take.
# /callback only accepts the request_token Zerodha sends back with that
# login's one-time `state`: any other page sending the browser to /callback
# (to log the app in to someone else's Zerodha account) is refused.
BROWSER_LOGIN_SECONDS = 600

_LOGIN_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "X-Kite-Version": "3",
    "Referer": "https://kite.zerodha.com/",
}


class AuthMixin(ServiceState):
    """KiteService's login / session methods."""

    @staticmethod
    def _session_expiry(cfg: dict) -> float:
        """Epoch second at which the current login lapses (0 if not logged in)."""
        k = cfg["kite"]
        if not k["access_token"]:
            return 0.0
        return session_end(float(k.get("access_token_time") or 0))[0]

    @classmethod
    def _token_valid(cls, cfg: dict) -> bool:
        # Strictly valid for SESSION_VALID_SECONDS (8h) from login — the session
        # is meant to auto-expire on the dot, not linger for the calendar day.
        exp = cls._session_expiry(cfg)
        return exp > time.time()

    def _invalidate(self) -> None:
        def _mut(c):
            c["kite"]["access_token"] = ""
            c["kite"]["access_token_time"] = 0
        update(_mut)

    def _expired(self, why: str = "") -> SessionExpired:
        """Kite rejected the token: drop the saved session, return the error to raise."""
        self._invalidate()
        return SessionExpired(f"Session expired{why}. Please log in again.")

    def _kite_for(self, api_key: str) -> FastKiteConnect:
        if self._kite is None or self._kite.api_key != api_key:
            self._kite = FastKiteConnect(api_key=api_key)
        return self._kite

    def _client(self) -> FastKiteConnect:
        cfg = load()
        api_key = cfg["kite"]["api_key"]
        if not api_key:
            raise KiteError("API key not set. Save your API key/secret first.")
        kite = self._kite_for(api_key)
        if not self._token_valid(cfg):
            raise SessionExpired("Session expired. Please log in again.")
        kite.set_access_token(cfg["kite"]["access_token"])
        return kite

    def _call(self, what: str, fn, *args):
        """Run a Kite API call; an expired token drops the saved session."""
        try:
            return fn(*args)
        except TokenException:
            raise self._expired()
        except Exception as e:
            if _looks_like_bad_token(e):
                raise self._expired(f" ({e})")
            raise KiteError(f"{what} error: {e}")

    def browser_login_url(self) -> str:
        """Zerodha's login page for this app's API key, carrying a fresh
        one-time `state` that Zerodha hands back to /callback."""
        k = load()["kite"]
        if not k["api_key"] or not k["api_secret"]:
            raise KiteError("Save your API key/secret first.")
        state = secrets.token_urlsafe(24)
        with self._login_lock:
            self._browser_login = (time.time(), state)
        return (f"{KITE_CONNECT_URL}?v=3&api_key={quote(k['api_key'], safe='')}"
                f"&redirect_params={quote('state=' + state, safe='')}")

    def complete_login(self, request_token: str, state: str = "") -> None:
        """/callback: only for the browser login this app started (matching
        one-time state, within BROWSER_LOGIN_SECONDS); used up once it matches."""
        with self._login_lock:
            p = self._browser_login
            if not (p and time.time() - p[0] < BROWSER_LOGIN_SECONDS
                    and hmac.compare_digest(state.encode(), p[1].encode())):
                raise KiteError("This login wasn't started from Kite Chart (or took over 10 "
                                "minutes). Use the app's Login button, or start the website "
                                "login again from the API keys box.")
            self._browser_login = None           # one use; a wrong state doesn't cancel it
        k = load()["kite"]
        if not k["api_key"] or not k["api_secret"]:
            raise KiteError("Save your API key/secret first.")
        self._finish_login(k["api_key"], k["api_secret"], request_token)

    def _finish_login(self, api_key: str, api_secret: str, request_token: str) -> None:
        """Exchange a request_token for an access token and save it."""
        kite = self._kite_for(api_key)
        try:
            data = kite.generate_session(request_token, api_secret=api_secret)
        except Exception as e:  # kiteconnect raises its own exception types
            raise KiteError(f"Login failed: {e}")
        access_token = data["access_token"]

        def _mut(c):
            c["kite"]["access_token"] = access_token
            c["kite"]["access_token_time"] = time.time()
        update(_mut)
        kite.set_access_token(access_token)

    def _login_creds(self) -> tuple[str, str, str, str]:
        k = load()["kite"]
        if not k["api_key"] or not k["api_secret"]:
            raise KiteError("Save your API key/secret first.")
        if not k.get("user_id") or not k.get("password"):
            raise KiteError("Save your Zerodha User ID and password first (API keys).")
        return k["api_key"], k["api_secret"], k["user_id"], k["password"]

    @staticmethod
    def _login_step1(user_id: str, password: str) -> tuple:
        """User ID + password -> (session, request_id, twofa_type). This is the
        step that makes Zerodha send the app code to the Kite mobile app."""
        sess = requests.Session()
        sess.headers.update(_LOGIN_HEADERS)
        try:
            r = sess.post(KITE_LOGIN_URL,
                          data={"user_id": user_id, "password": password}, timeout=10)
            j = r.json()
        except Exception as e:
            raise KiteError(f"Could not reach Zerodha login: {e}")
        if j.get("status") != "success":
            raise KiteError(j.get("message") or "Wrong User ID or password.")
        return sess, j["data"]["request_id"], j["data"].get("twofa_type", "totp")

    def start_login(self) -> str:
        """Run step 1 as soon as Login is clicked, so the app code is already on
        the phone when the code box opens. Returns Zerodha's 2FA type."""
        _, _, user_id, password = self._login_creds()
        with self._login_lock:
            sess, request_id, twofa_type = self._login_step1(user_id, password)
            self._pending_login = (time.time(), sess, user_id, request_id, twofa_type)
        return twofa_type

    def auto_login(self, twofa: str) -> None:
        """Finish the login with the 2FA / app code the user typed. Uses the
        login Login already started; if there is none (or it is stale), sends
        the User ID + password first."""
        api_key, api_secret, user_id, password = self._login_creds()
        twofa = (twofa or "").strip()
        if not twofa:
            raise KiteError("Enter your 2FA / app code.")

        with self._login_lock:
            p = self._pending_login
            if p and p[2] == user_id and time.time() - p[0] < LOGIN_PENDING_SECONDS:
                _, sess, _, request_id, twofa_type = p
            else:
                sess, request_id, twofa_type = self._login_step1(user_id, password)
                self._pending_login = (time.time(), sess, user_id, request_id, twofa_type)

            # Step 2 — the code -> a valid session cookie. On a wrong code the
            # started login is kept, so the user can simply retype it.
            try:
                r = sess.post(KITE_TWOFA_URL, data={
                    "user_id": user_id, "request_id": request_id,
                    "twofa_value": twofa, "twofa_type": twofa_type, "skip_session": "",
                }, timeout=10)
                j2 = r.json()
            except Exception as e:
                raise KiteError(f"2FA request failed: {e}")
            if j2.get("status") != "success":
                raise KiteError(j2.get("message") or "Invalid 2FA / app code.")
            self._pending_login = None

        # Walk the Connect redirect chain to pull out the request_token, then
        # exchange it for an access token exactly like the manual callback does.
        request_token = self._grab_request_token(sess, api_key)
        self._finish_login(api_key, api_secret, request_token)

    def _grab_request_token(self, sess: requests.Session, api_key: str) -> str:
        """Follow the Kite Connect login redirects (without hitting our own
        /callback) and return the request_token handed back in the URL."""
        url = f"{KITE_CONNECT_URL}?v=3&api_key={api_key}"
        for _ in range(10):
            try:
                resp = sess.get(url, allow_redirects=False, timeout=10)
            except Exception as e:
                raise KiteError(f"Could not obtain request token: {e}")
            loc = resp.headers.get("Location", "")
            if not loc:
                qs = parse_qs(urlparse(resp.url).query)
                if "request_token" in qs:
                    return qs["request_token"][0]
                raise KiteError(
                    "Zerodha did not return a request token. Check that your Kite "
                    "app's redirect URL is set to this app's /callback address.")
            if "request_token=" in loc:
                return parse_qs(urlparse(loc).query)["request_token"][0]
            url = urljoin(url, loc)
        raise KiteError("Too many redirects while logging in.")

    def logout(self) -> None:
        """Drop the saved session (used by the 8h auto-logoff and manual logout)."""
        self._invalidate()

    def status(self) -> dict:
        cfg = load()
        k = cfg["kite"]
        valid = self._token_valid(cfg)
        return {
            "has_keys": bool(k["api_key"] and k["api_secret"]),
            # Both credentials remembered => the Login button only needs the 2FA code.
            "has_credentials": bool(k.get("user_id") and k.get("password")),
            # A copied folder on a new PC: ask for the passphrase (transfer.py).
            "can_restore": transfer.can_restore(k),
            "logged_in": valid,
            # When the session lapses (epoch seconds) and why ("8h" / "zerodha":
            # its 06:00 IST logout) — the UI counts down to this and logs off
            # automatically on reaching it. 0 / "" when logged out.
            "session_expires_at": self._session_expiry(cfg) if valid else 0,
            "session_ends": session_end(float(k.get("access_token_time") or 0))[1] if valid else "",
        }
