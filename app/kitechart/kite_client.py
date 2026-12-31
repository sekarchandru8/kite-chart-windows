"""Shared pieces of the Kite service: the app log (+ warn_throttled), the error
types, small helpers, FastKiteConnect (Kite's client with the two bulky
downloads parsed in Rust) and ServiceState (what the service holds)."""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urljoin

from kiteconnect import KiteConnect

import kitecore  # Rust core (./kitecore): built by packaging/build.ps1
from kiteconnect import exceptions as kite_ex

if TYPE_CHECKING:
    from .kite_candles import _HistPacer


# App log (stderr -> kitechart.log, see winapp.open_log). werkzeug's request log
# only shows "400"; the reason Kite gave goes here.
log = logging.getLogger("kitechart")
if not log.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False

_warn_seen: dict[str, float] = {}
_warn_lock = threading.Lock()


def warn_throttled(key: str, msg: str, every: float = 60.0) -> None:
    """Log a warning, but the same `key` at most once per `every` seconds —
    a failing refresh loop would otherwise write thousands of identical lines."""
    now = time.monotonic()
    with _warn_lock:
        if now - _warn_seen.get(key, -every) < every:
            return
        _warn_seen[key] = now
    log.warning(msg)


class KiteError(Exception):
    pass


class SessionExpired(KiteError):
    """Kite rejected (or we already dropped) the access token: the browser
    must stop refreshing and ask for a fresh login."""


def _nse_key(symbol: str) -> str:
    """Kite's instrument key for an NSE ticker: "SBIN" -> "NSE:SBIN"."""
    return symbol if symbol.startswith("NSE:") else f"NSE:{symbol}"


def _split_fresh(cache: dict, symbols: list[str], max_age: float, now: float) -> tuple[dict, list]:
    """From a {symbol: (fetched_at, value)} cache: the values still younger than
    `max_age`, and the symbols that need fetching again."""
    out, stale = {}, []
    for s in symbols:
        hit = cache.get(s)
        if hit and now - hit[0] < max_age:
            out[s] = hit[1]
        else:
            stale.append(s)
    return out, stale


def _looks_like_bad_token(e: Exception) -> bool:
    """A 403 that is really a dead session but didn't arrive as TokenException."""
    if getattr(e, "code", None) != 403:
        return False
    m = str(e).lower()
    return "access_token" in m or "api_key" in m or "session" in m or "token" in m


class ServiceState:
    """What KiteService holds (set in its __init__, kite.py), and the methods
    its parts call on each other. KiteService is built from four mixins
    (kite_auth / kite_quotes / kite_market / kite_candles); each inherits
    this, so a type checker knows the state every one of them uses. Only
    declarations: nothing here exists when the app runs."""

    _kite: FastKiteConnect | None                     # the logged-in client (one per API key)
    _instruments: dict[str, int]                      # "NSE:SYMBOL" -> instrument token
    _instruments_loaded_at: float
    _search_index: kitecore.SymbolIndex               # Rust: (tradingsymbol, company name)
    _etfs: set[str]                                   # ETF symbols, kept out of the lists
    _fno: set[str]                                    # F&O stocks, from Kite's NFO dump
    _fno_loaded_at: float
    _circuits: dict[str, tuple[float, dict]]          # symbol -> (fetched_at, limits)
    _leverage: dict[str, tuple[float, float]]         # symbol -> (fetched_at, MIS leverage)
    _quote_gate: threading.Lock                       # quote/LTP calls: Kite allows 1 a second
    _quote_last: float
    _scan_lock: threading.Lock                        # the market sweep behind pages 1/3/4/6
    _scan: tuple[float, str, kitecore.Market] | None  # (at, universe, sweep)
    _pacer: _HistPacer                                # paces historical calls, visible page first
    _candle_store: kitecore.CandleStore               # Rust: fetched candles, shared by charts
    _key_locks: dict[str, threading.Lock]
    _key_locks_lock: threading.Lock
    _login_lock: threading.Lock
    # Login begun by the Login button: (at, Zerodha session, user_id, request_id, twofa_type)
    _pending_login: tuple[float, Any, str, Any, Any] | None
    _browser_login: tuple[float, str] | None          # login through Zerodha's site: (at, state)

    if TYPE_CHECKING:                                 # defined in one mixin, used by the others
        def _client(self) -> FastKiteConnect: ...
        def _call(self, what: str, fn: Callable[..., Any], *args: Any) -> Any: ...
        def _expired(self, why: str = "") -> SessionExpired: ...
        def _quote_wait(self) -> None: ...
        def _ensure_instruments(self) -> None: ...
        def _ensure_fno(self) -> set[str]: ...
        def token_for(self, symbol: str) -> int: ...
        def ltp(self, symbols: list[str]) -> dict[str, float]: ...


# Kite refuses a longer range of day bars in one historical-data request.
DAY_BARS_MAX = timedelta(days=2000)


def _day_windows(from_dt: datetime, to_dt: datetime) -> list[tuple[datetime, datetime]]:
    """[from, to] cut into ranges Kite accepts for day bars, oldest first. Cuts
    fall at midnight, so no day is in two ranges or in none."""
    out = []
    while to_dt - from_dt > DAY_BARS_MAX:
        cut = from_dt.replace(hour=0, minute=0, second=0, microsecond=0) + DAY_BARS_MAX
        out.append((from_dt, cut - timedelta(seconds=1)))
        from_dt = cut
    return [*out, (from_dt, to_dt)]


class FastKiteConnect(KiteConnect):
    """KiteConnect whose two bulky downloads skip kiteconnect's Python parsing:
    the raw HTTP body goes straight to Rust. Same URL, headers and error
    handling (kiteconnect exceptions) as KiteConnect._request; any reply Rust
    doesn't recognise is handed back to kiteconnect's own parser."""

    def _get_raw(self, route: str, url_args: dict, params: dict | None = None):
        url = urljoin(self.root, self._routes[route].format(**url_args))
        headers = {"X-Kite-Version": self.kite_header_version, "User-Agent": self._user_agent()}
        if self.api_key and self.access_token:
            headers["Authorization"] = f"token {self.api_key}:{self.access_token}"
        r = self.reqsession.request("GET", url, params=params, headers=headers,
                                    verify=not self.disable_ssl, allow_redirects=True,
                                    timeout=self.timeout, proxies=self.proxies)
        if r.status_code != 200:
            self._raise_for(r)
        return r

    def _raise_for(self, r):
        """kiteconnect's error handling for a reply Rust couldn't use."""
        if "json" not in r.headers.get("content-type", ""):
            raise kite_ex.DataException(f"Unexpected reply ({r.status_code}): {r.content[:200]!r}")
        try:
            data = json.loads(r.content)
        except ValueError:
            raise kite_ex.DataException(f"Couldn't parse the JSON response received from the server: {r.content[:200]!r}")
        if data.get("status") == "error" or data.get("error_type"):
            if self.session_expiry_hook and r.status_code == 403 and data.get("error_type") == "TokenException":
                self.session_expiry_hook()
            exp = getattr(kite_ex, data.get("error_type") or "", kite_ex.GeneralException)
            raise exp(data.get("message", "Kite error"), code=r.status_code)
        raise kite_ex.DataException(f"Unexpected reply ({r.status_code})")

    def historical_series(self, token: int, from_dt: datetime, to_dt: datetime,
                          interval: str, rule: str | None,
                          pace: Callable[[], None] = lambda: None) -> "kitecore.CandleSeries":
        """historical_data() + candle conversion (+ week/month resample) in Rust.
        Day bars over more than Kite's 2000 days take several requests, with
        `pace` called before each one after the first (Kite's rate limit)."""
        windows = _day_windows(from_dt, to_dt) if interval == "day" else [(from_dt, to_dt)]
        older: list = []               # bars of every window but the newest
        for start, end in windows[:-1]:
            r = self._historical_raw(token, start, end, interval)
            older += self._raw_candles(r)
            pace()
        r = self._historical_raw(token, *windows[-1], interval)
        body = r.content
        if older:                      # join before resampling: a month may span the cut
            body = json.dumps({"status": "success", "data": {"candles": older + self._raw_candles(r)}}).encode()
        try:
            return kitecore.kite_candles(body, rule)
        except ValueError:
            pass
        data = json.loads(body)        # odd payload: kiteconnect's parser decides
        if data.get("status") == "error" or data.get("error_type"):
            self._raise_for(r)
        return kitecore.candles_series_obj(self._format_historical(data["data"]), rule)

    def _historical_raw(self, token: int, from_dt: datetime, to_dt: datetime, interval: str):
        fmt = "%Y-%m-%d %H:%M:%S"
        return self._get_raw("market.historical", {"instrument_token": token, "interval": interval},
                             {"from": from_dt.strftime(fmt), "to": to_dt.strftime(fmt),
                              "interval": interval, "continuous": 0, "oi": 0})

    def _raw_candles(self, r) -> list:
        """The candle rows of one historical reply; Kite's error if it has none."""
        try:
            return json.loads(r.content)["data"]["candles"]
        except (ValueError, KeyError, TypeError):
            self._raise_for(r)
            raise

    def instruments_index(self, exchange: str = "NSE"):
        """instruments(exchange) -> ({"NSE:SYM": token}, SymbolIndex), CSV parsed in Rust."""
        r = self._get_raw("market.instruments", {"exchange": exchange})
        if "csv" not in r.headers.get("content-type", ""):
            self._raise_for(r)
        try:
            return kitecore.instruments_from_csv(r.content)
        except ValueError:
            return kitecore.build_instruments(self._parse_instruments(r.content))
