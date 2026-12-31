"""Company-size rank (the "-12/2470" after a chart's symbol): the companies in
NSE's normal EQ series by market capitalisation, 1 = the biggest.

Kite has no market caps, so this is the one list that comes from NSE: the
market-cap CSV inside its public end-of-day file (PRddmmyy.zip, out by about
17:15 IST on trading days, no login). Looked for in the background, kept in
data/market-cap.json, and the last list stays in use when NSE can't be reached."""

from __future__ import annotations

import csv
import io
import json
import os
import threading
import time
import zipfile
from datetime import date, datetime, timedelta

import requests

from . import store
from .kite_client import warn_throttled

URL = "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR{:%d%m%y}.zip"
# Only normally traded shares, like the app's lists. Left out: trade-to-trade
# (BE / BZ), SME (SM / ST / SZ), REITs, InvITs and the file's total rows.
SERIES = "EQ"
CHECK_EVERY = 3600.0       # look for a newer file this often
RETRY_AFTER = 600.0        # ...or this soon after a failure
DAYS_BACK = 10             # the newest file is at most a few holidays old


def parse(body: bytes) -> list[str]:
    """NSE's PR zip -> its EQ companies' symbols, biggest market cap first.
    ValueError if it isn't the file expected."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            name = next(n for n in z.namelist() if n.lower().startswith("mcap"))
            text = z.read(name).decode("utf-8-sig")
        caps: dict[str, float] = {}
        for raw in csv.DictReader(io.StringIO(text), restval=""):
            r = {k.strip(): v.strip() for k, v in raw.items() if k}
            cap = float(r["Market Cap(Rs.)"] or 0)
            if r["Series"] == SERIES and cap > 0:
                caps[r["Symbol"]] = max(cap, caps.get(r["Symbol"], 0.0))
    except (zipfile.BadZipFile, StopIteration, KeyError, UnicodeDecodeError, csv.Error) as e:
        raise ValueError(f"unexpected market-cap file from NSE ({type(e).__name__}: {e})") from e
    if not caps:
        raise ValueError("NSE's market-cap file lists no companies")
    return sorted(caps, key=lambda s: (-caps[s], s))


class MarketCapRanks:
    def __init__(self) -> None:
        self._lock = threading.Lock()      # held while looking for a newer file
        self._day = ""                     # "YYYY-MM-DD" of the list in use
        self._ranks: dict[str, int] = {}
        self._loaded = False
        self._next_check = 0.0             # time.monotonic()

    @staticmethod
    def _path() -> str:
        return os.path.join(store.DATA_DIR, "market-cap.json")

    def _use(self, day: str, symbols: list[str]) -> None:
        self._ranks = {s: i for i, s in enumerate(symbols, 1)}
        self._day = day

    def _load(self) -> None:
        """The list saved by an earlier run, if there is a sound one."""
        self._loaded = True
        try:
            with open(self._path(), encoding="utf-8") as f:
                d = json.load(f)
            day, symbols = date.fromisoformat(d["day"]).isoformat(), d["eq_symbols"]
            if isinstance(symbols, list) and all(isinstance(s, str) for s in symbols):
                self._use(day, symbols)
        except (OSError, ValueError, KeyError, TypeError):
            pass                           # none yet, or damaged: downloaded again

    def refresh(self) -> None:
        """Get NSE's newest file, unless it is the one already in use."""
        today = datetime.now(store.IST).date()
        for back in range(DAYS_BACK):
            day = today - timedelta(days=back)
            if day.isoformat() <= self._day:
                return
            r = requests.get(URL.format(day), timeout=60, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 404:       # weekend, holiday, or not out yet
                continue
            r.raise_for_status()
            symbols = parse(r.content)
            self._use(day.isoformat(), symbols)
            store.write_private(self._path(), json.dumps({"day": self._day, "eq_symbols": symbols}).encode())
            return
        raise ValueError(f"no market-cap file from NSE in the last {DAYS_BACK} days")

    def _refresh_bg(self) -> None:
        wait = RETRY_AFTER
        try:
            self.refresh()
            wait = CHECK_EVERY
        except (requests.RequestException, OSError, ValueError) as e:
            warn_throttled("market-cap", f"Market-cap ranks not updated: {e}", CHECK_EVERY)
        finally:
            self._next_check = time.monotonic() + wait
            self._lock.release()

    def ranks(self, symbols: list[str]) -> dict[str, list[int] | None]:
        """{symbol: [rank, number of companies]}, None for one that isn't an EQ
        company (an ETF or SME stock, say). Answers at once from the list in use; a due
        check for a newer file runs in the background."""
        ranks = self._current()
        return {s: [ranks[s], len(ranks)] if s in ranks else None for s in symbols}

    def biggest(self, n: int) -> set[str]:
        """The n biggest companies' symbols (none before the first list is in)."""
        return {s for s, rank in self._current().items() if rank <= n}

    def _current(self) -> dict[str, int]:
        """{symbol: rank} in use; starts the background check when it is due."""
        if not self._loaded:
            self._load()
        if time.monotonic() >= self._next_check and self._lock.acquire(blocking=False):
            threading.Thread(target=self._refresh_bg, name="market-cap", daemon=True).start()
        return self._ranks


market_cap = MarketCapRanks()
