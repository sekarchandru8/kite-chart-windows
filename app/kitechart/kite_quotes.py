"""Kite instruments and quotes: the NSE / NFO instrument maps (+ symbol
search), last prices, circuit limits, watchlist quotes and MIS leverage,
all through one gate that keeps to Kite's 1 quote call per second."""

from __future__ import annotations

import time

from kiteconnect.exceptions import TokenException

import kitecore  # Rust core (./kitecore): built by packaging/build.ps1
from .kite_client import KiteError, ServiceState, _nse_key, _split_fresh, warn_throttled


QUOTE_MIN_GAP = 1.05       # seconds between quote/LTP calls (Kite: 1 per second)
# Exchange-traded funds aren't stocks: kept out of the lists (Kite's own
# instrument names / symbols mark them).
ETF_NAME_WORDS = (" ETF", "ETF ", "BEES")
ETF_SYMBOL_ENDS = ("BEES", "ETF", "IETF", "-ETF")


class QuotesMixin(ServiceState):
    """KiteService's instrument and quote methods."""

    def _ensure_instruments(self):
        # Refresh the instrument map at most once per hour.
        if self._instruments and (time.time() - self._instruments_loaded_at) < 3600:
            return
        kite = self._client()
        # Rust: NSE cash segment only, "EQ" wins ticker collisions; also builds
        # the sorted index behind the page-2 search box's autocomplete.
        self._instruments, self._search_index = self._call("Instruments", kite.instruments_index, "NSE")
        self._instruments_loaded_at = time.time()
        self._etfs = set(self._search_index.matching(list(ETF_NAME_WORDS), list(ETF_SYMBOL_ENDS)))

    def _ensure_fno(self) -> set[str]:
        """F&O stocks (NSE tickers with futures), from Kite's NFO instrument
        dump, refreshed at most once per hour."""
        if self._fno and (time.time() - self._fno_loaded_at) < 3600:
            return self._fno
        kite = self._client()
        r = self._call("Instruments (NFO)", kite._get_raw, "market.instruments", {"exchange": "NFO"})
        if "csv" not in r.headers.get("content-type", ""):
            kite._raise_for(r)
        self._fno = set(kitecore.fno_underlyings(r.content))   # Rust
        self._fno_loaded_at = time.time()
        return self._fno

    def token_for(self, symbol: str) -> int:
        self._ensure_instruments()
        token = self._instruments.get(_nse_key(symbol))
        if token is None:
            raise KiteError(f"Instrument not found for {symbol}")
        return token

    def search_symbols(self, query: str, limit: int = 12) -> list[dict]:
        """Autocomplete for the page-2 search box: match the typed text against
        the NSE ticker and company name. Ticker-prefix hits rank first."""
        self._ensure_instruments()
        return self._search_index.search(query or "", limit)   # Rust

    def ltp(self, symbols: list[str]) -> dict[str, float]:
        """Last traded price for several symbols in one call (for live ticks)."""
        keys = {s: _nse_key(s) for s in symbols}
        kite = self._client()
        self._quote_wait()
        raw = self._call("LTP", kite.ltp, list(keys.values()))
        return {s: raw[k].get("last_price") for s, k in keys.items() if k in raw}

    def trades_today(self) -> list[dict]:
        """Every trade executed today on this account (Kite clears the list daily)."""
        return self._call("Trades", self._client().trades)

    def circuits(self, symbol: str) -> dict:
        # Generous max_age: the frontend's batched 1-minute circuit tick keeps
        # these fresh, so candle loads rarely need a quote call of their own.
        return self.circuits_many([symbol], max_age=90)[symbol]

    def circuits_many(self, symbols: list[str], max_age: float = 50) -> dict[str, dict]:
        """Upper/lower circuit limits straight from Zerodha's quote API. Entries
        older than `max_age` seconds are re-fetched in ONE batched quote call
        (under 60 so the frontend's 1-minute tick always gets fresh values), so
        a 1-minute refresh of every charted stock stays far under Kite's 1 req/s
        limit. Failures aren't cached — the next refresh simply retries."""
        now = time.time()
        out, stale = _split_fresh(self._circuits, symbols, max_age, now)
        if stale:
            keys = {s: _nse_key(s) for s in stale}
            try:
                kite = self._client()
                self._quote_wait()
                raw = kite.quote(list(keys.values()))
            except TokenException:
                raise self._expired()
            except Exception as e:
                warn_throttled("quote:refresh", f"quote refresh failed, keeping last known prices: {e}")
                raw = {}                         # quote hiccup: keep last known
            for s, key in keys.items():
                q = raw.get(key) or {}
                lim = {"upper": q.get("upper_circuit_limit") or None,
                       "lower": q.get("lower_circuit_limit") or None,
                       "open": self._session_open(q)}
                if lim["upper"] or lim["lower"]:
                    self._circuits[s] = (now, lim)
                elif s in self._circuits:
                    lim = self._circuits[s][1]   # fetch failed: keep last known
                out[s] = lim
        return out

    def quotes_many(self, symbols: list[str]) -> dict[str, dict]:
        """Last price, opening price and day volume per symbol, in one quote
        call (for the watchlist). The open is today's once the pre-open auction
        has set it; before that, the last session's, so it matches the last
        price and volume, which are also still the last session's."""
        keys = {s: _nse_key(s) for s in symbols}
        kite = self._client()
        self._quote_wait()
        raw = self._call("Quote", kite.quote, list(keys.values()))
        out = {}
        for s, key in keys.items():
            q = raw.get(key)
            if not q:
                continue
            out[s] = {
                "ltp": q.get("last_price"),
                "open": self._session_open(q),
                "volume": q.get("volume"),
            }
        return out

    def leverage_many(self, symbols: list[str], max_age: float = 290) -> dict[str, float]:
        """Intraday (MIS) leverage per symbol, e.g. 5.0 for 5x, from Zerodha's
        margin calculator: a 1-share MIS buy, ignoring open positions so a
        position you already hold can't skew the number. Leverage = order value
        / margin blocked. Cached just under 5 minutes so the frontend's 5-minute
        tick always gets fresh values; one batched call for all stale symbols."""
        now = time.time()
        out, stale = _split_fresh(self._leverage, symbols, max_age, now)
        if not stale:
            return out
        kite = self._client()                    # not logged in -> KiteError to caller
        order = lambda s: {
            "exchange": "NSE", "tradingsymbol": s, "transaction_type": "BUY",
            "variety": "regular", "product": "MIS", "order_type": "MARKET",
            "quantity": 1, "price": 0, "trigger_price": 0,
        }
        rows, prices = {}, {}
        try:
            res = kite.basket_order_margins([order(s) for s in stale], consider_positions=False)
            rows = {r.get("tradingsymbol"): r for r in (res or {}).get("orders") or []}
        except TokenException:
            raise self._expired()
        except Exception as e:
            if len(stale) == 1:
                # Normal for a stock that doesn't allow MIS; logged rarely, for clues.
                warn_throttled("margins:one", f"MIS margin lookup failed for {stale[0]}: {e}", every=600)
            # One bad symbol (e.g. MIS not allowed) can fail the whole basket:
            # ask one at a time so the rest still get a number.
            for s in stale if len(stale) > 1 else []:
                try:
                    res = kite.basket_order_margins([order(s)], consider_positions=False)
                    rows.update({r.get("tradingsymbol"): r for r in (res or {}).get("orders") or []})
                except TokenException:
                    raise self._expired()
                except Exception as e:
                    # Normal for a stock that doesn't allow MIS: it just gets
                    # no leverage (and is skipped). Logged rarely, for clues.
                    warn_throttled("margins:one", f"MIS margin lookup failed for {s} (and maybe others): {e}", every=600)
        try:
            prices = self.ltp(stale)
        except KiteError:
            pass                                 # fall back to Kite's own leverage field
        for s in stale:
            r = rows.get(s) or {}
            # Work it out from price / margin so the decimals are exact (3.83x);
            # Kite's own `leverage` field is only the fallback.
            lev = r.get("leverage")
            if r.get("total") and prices.get(s):
                lev = prices[s] / r["total"]
            if lev and lev > 0:
                lev = round(float(lev), 2)
                self._leverage[s] = (now, lev)
                out[s] = lev
            elif s in self._leverage:
                out[s] = self._leverage[s][1]    # fetch failed: keep last known
        return out

    @staticmethod
    def _session_open(q: dict) -> float | None:
        """The opening price from a quote: today's once the 09:00-09:08 pre-open
        auction has set it; before that (and on holidays) the last session's,
        matching the last price and volume, which are the last session's too."""
        return (q.get("ohlc") or {}).get("open") or None

    def _quote_wait(self) -> None:
        """Space quote/LTP calls QUOTE_MIN_GAP apart (Kite allows 1 per second)."""
        with self._quote_gate:
            wait = self._quote_last + QUOTE_MIN_GAP - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._quote_last = time.monotonic()
