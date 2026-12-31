"""Historical candles for the charts: paced Kite historical calls (visible
page first) through a short shared cache in Rust."""

from __future__ import annotations

import heapq
import threading
import time
from datetime import datetime, timedelta

import kitecore  # Rust core (./kitecore): built by packaging/build.ps1
from .store import INTERVAL_PLAN, IST
from .kite_client import KiteError, ServiceState


# Minimum spacing between Kite historical-data calls (limit is 3 req/sec).
HIST_MIN_GAP = 0.35

# Charts showing the same stock share one download for this long (page 1 and
# page 3 often hold the same stock; popouts and stock tabs repeat them too).
# Kept under the 30 s refresh so every refresh still gets new bars; the live
# websocket keeps the forming candle current in between.
CANDLE_CACHE_SECS = 12

# Bar length of each native Kite interval (for "bars since" refreshes).
NATIVE_SECS = {"minute": 60, "3minute": 180, "5minute": 300, "10minute": 600,
               "15minute": 900, "30minute": 1800, "60minute": 3600, "day": 86400}


class _HistPacer:
    """Spaces Kite historical calls HIST_MIN_GAP apart, serving urgent calls
    (charts on the page you are looking at) before background ones; FIFO
    within each class."""

    def __init__(self, gap: float):
        self._gap = gap
        self._cv = threading.Condition()
        self._queue: list[tuple[int, int]] = []
        self._seq = 0
        self._last = 0.0

    def wait(self, urgent: bool) -> None:
        with self._cv:
            me = (0 if urgent else 1, self._seq)
            self._seq += 1
            heapq.heappush(self._queue, me)
            self._cv.notify_all()            # a new urgent head must re-time
            while True:
                if self._queue[0] == me:
                    wait = self._last + self._gap - time.monotonic()
                    if wait <= 0:
                        heapq.heappop(self._queue)
                        self._last = time.monotonic()
                        self._cv.notify_all()
                        return
                    self._cv.wait(wait)
                else:
                    self._cv.wait()


class CandlesMixin(ServiceState):
    """KiteService's candle methods."""

    def _key_lock(self, key: str) -> threading.Lock:
        with self._key_locks_lock:
            return self._key_locks.setdefault(key, threading.Lock())

    def candles(self, symbol: str, interval: str, recent: bool = False,
                since: int | None = None, urgent: bool = True) -> "tuple[kitecore.CandleSeries, float]":
        """Candles for the chart.

        * full load (no `recent`/`since`): the interval's whole lookback.
        * `since` (epoch s of the chart's newest bar that came from Kite): live
          refresh, only bars from that one on — a few bars instead of days.
        * `recent` without `since`: the last few days (older frontends).
        week/month always load in full (they are resampled from day bars).
        Returns (series, epoch seconds when its Kite request was sent): the
        browser keeps live-tick values that are newer than that.
        Fetches go through a short shared cache, so two charts on the same
        stock cost one Kite call, and `urgent` (visible-page) calls jump the
        queue of background refreshes."""
        if interval not in INTERVAL_PLAN:
            raise KiteError(f"Unsupported interval {interval}")
        kite = self._client()
        token = self.token_for(symbol)
        native, lookback = INTERVAL_PLAN[interval]
        rule = interval if interval in ("week", "month") else None
        to_dt = datetime.now(IST)          # IST wall-clock, not PC-local time
        full = rule is not None or (since is None and not recent)
        if not full:
            lookback = min(lookback, timedelta(days=10 if interval == "day" else 5))
        from_ts = int((to_dt - lookback).timestamp())
        if not full and since is not None:
            # Start one bar before the newest Kite bar, so the reply overlaps
            # what the chart has (it then merges instead of reloading).
            from_ts = max(from_ts, int(since) - NATIVE_SECS[native])
        want = None if full else from_ts
        key = f"{symbol}|{interval}"

        store = self._candle_store
        hit = store.get(key, want, time.time(), CANDLE_CACHE_SECS)
        if hit is not None:
            return hit
        with self._key_lock(key):          # same chart requested twice: one fetch
            hit = store.get(key, want, time.time(), CANDLE_CACHE_SECS)
            if hit is not None:
                return hit
            self._pacer.wait(urgent)       # Kite: ~3 historical calls/sec
            sent = time.time()
            # Rust parses Kite's raw reply (no per-bar dateutil, no GIL) into
            # the chart's epoch-second series; week/month are aggregated from
            # day bars into ISO weeks / calendar months.
            from_dt = datetime.fromtimestamp(from_ts, IST)
            series = self._call("Historical data", kite.historical_series,
                                token, from_dt, datetime.now(IST), native, rule,
                                lambda: self._pacer.wait(urgent))
            store.put(key, series, from_ts, full, time.time(), sent)
            return series, sent
