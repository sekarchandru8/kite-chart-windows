"""The Kite Connect service: one KiteService (`service`) that the routes and
the live-tick hub share. Its methods are split by topic:

  kite_client.py   the app log (+ warn_throttled), errors, FastKiteConnect
  kite_auth.py     login (User ID + password + 2FA), the session (8 h / 06:00 IST)
  kite_quotes.py   instruments, symbol search, quotes, circuits, MIS leverage
  kite_market.py   Kite's own market lists (top gainers / losers / most active)
  kite_candles.py  historical candles for the charts (paced, cached in Rust)

Everything else imports from here (`from .kite import service, KiteError, ...`)."""

from __future__ import annotations

import threading

import kitecore  # Rust core (./kitecore): built by packaging/build.ps1
from .kite_auth import AuthMixin
from .kite_candles import HIST_MIN_GAP, CandlesMixin, _HistPacer
from .kite_client import (FastKiteConnect, KiteError, SessionExpired, _warn_seen, log,
                          warn_throttled)
from .kite_market import UNIVERSES, MarketMixin
from .kite_quotes import QuotesMixin

__all__ = ["FastKiteConnect", "KiteError", "KiteService", "SessionExpired", "UNIVERSES", "_warn_seen", "log", "service", "warn_throttled"]


class KiteService(AuthMixin, QuotesMixin, MarketMixin, CandlesMixin):
    def __init__(self) -> None:
        # What each of these is: ServiceState (kite_client.py).
        self._kite = None
        self._instruments = {}
        self._instruments_loaded_at = 0.0
        self._search_index = kitecore.SymbolIndex()
        self._etfs = set()
        self._fno = set()
        self._fno_loaded_at = 0.0
        self._circuits = {}
        self._leverage = {}
        self._quote_gate = threading.Lock()
        self._quote_last = 0.0
        self._scan_lock = threading.Lock()
        self._scan = None
        self._pacer = _HistPacer(HIST_MIN_GAP)
        self._candle_store = kitecore.CandleStore()
        self._key_locks = {}
        self._key_locks_lock = threading.Lock()
        self._login_lock = threading.Lock()
        self._pending_login = None
        self._browser_login = None

service = KiteService()
