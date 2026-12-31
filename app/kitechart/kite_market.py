"""Kite's own market lists (pages 1/3/4/6): the quote sweep of the universe,
kept fresh in the background, ranked in Rust."""

from __future__ import annotations

import threading
import time
from datetime import datetime

import kitecore  # Rust core (./kitecore): built by packaging/build.ps1
from .store import IST
from .kite_client import KiteError, ServiceState, warn_throttled
from .market_cap import market_cap


# =============================================================================
# Kite's own market lists: Top Gainers / Top Losers / Most Active
# =============================================================================
# Every stock list comes from Zerodha Kite Connect. KiteService.market() sweeps the chosen
# universe with Kite's /quote API (500 instruments per call, Kite's 1 quote call
# per second) and hands the raw replies to Rust (kitecore.Market), which ranks:
#   * Top Gainers  (page 1): biggest % rise vs the previous close
#   * Top Losers   (page 6): biggest % fall vs the previous close
#     (both: LTP range + minimum day volume from the toolbar)
#   * Active Stock Gainers / Losers (pages 3/4): the MOST_ACTIVE_TOP highest-
#     volume and MOST_ACTIVE_TOP highest-traded-value stocks of the universe,
#     then the LTP range, then their biggest % gainers / losers
# Universe (toolbar "Universe"): every NSE equity listed in Kite's instrument
# dump (~2,900 after dropping BE/SM/GB… series and ETFs, ~6 quote calls), or
# only F&O stocks (from Kite's NFO instrument dump, 1 quote call).
MARKET_SCAN_TTL = 20.0     # seconds a sweep counts as fresh while the market is open
MARKET_SCAN_STALE = 120.0  # older than TTL but younger than this: served while re-sweeping
MARKET_CLOSED_TTL = 300.0  # outside market hours prices don't move: sweep every 5 min
QUOTE_CHUNK = 500          # Kite's max instruments per quote call
MOST_ACTIVE_TOP = 20       # like an exchange's 20-row most-active lists
UNIVERSES = ("all", "fno")
TOP_COMPANIES = 100        # how many the toolbar's "Top 100" box shows or leaves out


def _market_live(now: datetime | None = None) -> bool:
    """True from the 09:00 pre-open to just after the 15:30 close, Mon-Fri (IST)."""
    now = now or datetime.now(IST)
    if now.weekday() >= 5:
        return False
    mins = now.hour * 60 + now.minute
    return 9 * 60 <= mins <= 15 * 60 + 35


class MarketMixin(ServiceState):
    """KiteService's market-sweep and list methods."""

    def _universe_keys(self, universe: str) -> list[str]:
        """Kite quote keys ("NSE:SYM") of every stock in the universe."""
        self._ensure_instruments()
        # Plain "SYMBOL" is the EQ series. Other series carry a two-letter
        # suffix ("-BE", "-SM", "-GB", "-N1"...) and can't be traded MIS anyway;
        # longer hyphenated names (BAJAJ-AUTO, NAM-INDIA) are equities.
        keys = [k for k in self._instruments
                if ("-" not in k or len(k.rsplit("-", 1)[1]) != 2) and k[4:] not in self._etfs]
        if universe == "fno":
            fno = self._ensure_fno()
            keys = [k for k in keys if k[4:] in fno]
        return keys

    def market(self, universe: str = "all") -> "kitecore.Market":
        """Quote sweep of the universe (kitecore.Market, rows held in Rust).
        Fresh for MARKET_SCAN_TTL seconds (MARKET_CLOSED_TTL outside market
        hours); after that, up to MARKET_SCAN_STALE seconds old, the last sweep
        is returned at once while a new one runs in the background (an all-NSE
        sweep takes ~6 s at Kite's 1 quote call per second)."""
        universe = universe if universe in UNIVERSES else "all"
        ttl = MARKET_SCAN_TTL if _market_live() else MARKET_CLOSED_TTL
        sc = self._scan
        if sc is not None and sc[1] == universe:
            age = time.time() - sc[0]
            if age < ttl:
                return sc[2]
            if age < max(MARKET_SCAN_STALE, ttl * 2):
                if not self._scan_lock.locked():
                    threading.Thread(target=self._rescan_bg, args=(universe,),
                                     name="market-scan", daemon=True).start()
                return sc[2]
        with self._scan_lock:
            sc = self._scan
            if sc and sc[1] == universe and time.time() - sc[0] < ttl:
                return sc[2]
            return self._do_scan(universe)

    def _rescan_bg(self, universe: str) -> None:
        if not self._scan_lock.acquire(blocking=False):
            return
        try:
            self._do_scan(universe)
        except Exception as e:                   # next request retries / reports it
            warn_throttled("market-scan", f"Market scan failed: {e}")
        finally:
            self._scan_lock.release()

    def _do_scan(self, universe: str) -> "kitecore.Market":
        kite = self._client()                    # not logged in -> KiteError to caller
        keys = self._universe_keys(universe)
        if not keys:
            raise KiteError("Kite returned no instruments for this universe")
        bodies: list[bytes] = []
        for i in range(0, len(keys), QUOTE_CHUNK):
            self._quote_wait()
            r = self._call("Quote", kite._get_raw, "market.quote", {}, {"i": keys[i:i + QUOTE_CHUNK]})
            bodies.append(r.content)
        try:
            # Rust parses the raw replies without the GIL: LTP, day volume,
            # traded value, % change vs previous close; only stocks that traded
            # in the latest session are kept.
            mk = kitecore.Market(bodies)
        except ValueError as e:
            raise KiteError(f"Unexpected quote reply from Kite: {e}")
        self._scan = (time.time(), universe, mk)
        return mk

    def _with_names(self, rows: list[dict]) -> list[dict]:
        """Fill in company names (Kite instrument list) for the rows shown."""
        for r in rows:
            if not r.get("name"):
                r["name"] = self._search_index.name_of(r["symbol"])
        return rows

    def lists(self, f: dict, limit: int = 4) -> dict:
        """All four Kite lists from one sweep, `limit` candidates each:
        top_gainers / top_losers (LTP range + min volume) and active_gainers /
        active_losers (most active by volume and value, LTP range), plus the
        sweep's session date and market breadth. With show_top100 off, the
        TOP_COMPANIES biggest companies are left out of all four."""
        u = f.get("universe")
        universe = u if isinstance(u, str) and u in UNIVERSES else "all"
        self._client()               # logged out -> SessionExpired, even with a cached sweep
        mk = self.market(universe)
        lo, hi = f.get("min_price"), f.get("max_price")
        skip = set() if f.get("show_top100", True) else market_cap.biggest(TOP_COMPANIES)
        mv = mk.movers(lo, hi, float(f.get("min_volume") or 0), limit, skip)        # Rust
        act = mk.most_active(lo, hi, MOST_ACTIVE_TOP, limit, skip)                   # Rust
        return {
            "top_gainers": self._with_names(mv["up"]),
            "top_losers": self._with_names(mv["down"]),
            "active_gainers": self._with_names(act["up"]),
            "active_losers": self._with_names(act["down"]),
            "session": mk.session,
            "breadth": mk.breadth(),
            "universe": universe,
        }
