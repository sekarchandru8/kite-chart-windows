"""Tests for everything that fetches from Zerodha: instruments, quotes,
circuit limits, leverage, the market sweep, candles, the raw HTTP layer and
the live-tick hub. A stand-in for Kite (FakeKite) answers in Kite's own
formats (instrument CSV, quote and candle JSON), so the real Rust parsers
run too. No network: test_kitedesktop's guards apply."""

from __future__ import annotations

import io
import json
import queue
import threading
import time
import unittest
import zipfile
from datetime import datetime, timedelta
from unittest import mock

import requests
from kiteconnect import exceptions as kite_ex

from test_kitedesktop import AppTestCase  # noqa: F401  (also blocks the network, no keyring)
from kitechart import kite, kite_candles, kite_client, kite_market, kite_quotes, market_cap, store, ticker, web
from kitechart.kite_client import FastKiteConnect, KiteError, SessionExpired

IST = store.IST
CSV_HEAD = "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange\n"

# symbol: (token, company name, previous close, last price, day volume)
STOCKS = {
    "SBIN": (779521, "STATE BANK OF INDIA", 1000.0, 1050.0, 9_000_000),
    "INFY": (408065, "INFOSYS", 1500.0, 1440.0, 5_000_000),
    "TCS": (2953217, "TATA CONSULTANCY SERV", 3000.0, 3030.0, 2_000_000),
    "BAJAJ-AUTO": (4267265, "BAJAJ AUTO", 8000.0, 8480.0, 400_000),
    "SBIN-BE": (1, "STATE BANK OF INDIA", 1000.0, 1000.0, 10),       # BE series: not in the lists
    "NIFTYBEES": (2, "NIPPON INDIA ETF NIFTY BEES", 250.0, 255.0, 1_000_000),   # an ETF
}


def instruments_csv(stocks=STOCKS) -> bytes:
    rows = [f'{t},{t // 256},{s},"{n}",0,,0,0.05,1,EQ,NSE,NSE' for s, (t, n, *_r) in stocks.items()]
    return (CSV_HEAD + "\n".join(rows) + "\n").encode()


class Reply:
    """A requests.Response, as far as the app looks at one."""

    def __init__(self, body, status=200, ctype="application/json"):
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status_code = status
        self.headers = {"content-type": ctype}


class FakeKite:
    """Stands in for FastKiteConnect (the logged-in client)."""

    def __init__(self, stocks=STOCKS, day="2026-12-21"):
        self.stocks = dict(stocks)
        self.day = day
        self.calls: list[str] = []
        self.margin_fails: set[str] = set()     # symbols whose MIS margin lookup errors
        self.quote_error: Exception | None = None
        self.ltp_error: Exception | None = None
        self.hist_bars = 30

    # instruments
    def instruments_index(self, exchange="NSE"):
        self.calls.append("instruments")
        import kitecore
        return kitecore.instruments_from_csv(instruments_csv(self.stocks))

    def _get_raw(self, route, url_args, params=None):
        self.calls.append(route)
        if route == "market.instruments":           # NFO dump: futures on SBIN and TCS
            nfo = CSV_HEAD + "".join(
                f'{9000 + i},1,{s}26DECFUT,"{s}",0,2026-12-30,0,0.05,750,FUT,NFO-FUT,NFO\n'
                for i, s in enumerate(("SBIN", "TCS")))
            return Reply(nfo.encode(), ctype="text/csv")
        if route == "market.quote":
            data = {}
            for key in params["i"]:
                s = key[4:]
                tok, _n, close, ltp, vol = self.stocks[s]
                data[key] = {"instrument_token": tok, "last_price": ltp, "volume": vol,
                             "average_price": (close + ltp) / 2,
                             "ohlc": {"open": close, "high": max(close, ltp), "low": min(close, ltp), "close": close},
                             "last_trade_time": f"{self.day} 15:29:55", "timestamp": f"{self.day} 16:00:00",
                             "upper_circuit_limit": close * 1.2, "lower_circuit_limit": close * 0.8}
            return Reply({"status": "success", "data": data})
        raise AssertionError(route)

    def _raise_for(self, r):
        FastKiteConnect._raise_for(self, r)

    session_expiry_hook = None

    # quotes (kiteconnect parses these: datetimes are datetimes)
    def ltp(self, keys):
        self.calls.append("ltp")
        if self.ltp_error:
            raise self.ltp_error
        return {k: {"last_price": self.stocks[k[4:]][3]} for k in keys if k[4:] in self.stocks}

    def quote(self, keys):
        self.calls.append("quote")
        if self.quote_error:
            raise self.quote_error
        out = {}
        for k in keys:
            if k[4:] not in self.stocks:
                continue
            _t, _n, close, ltp, vol = self.stocks[k[4:]]
            out[k] = {"last_price": ltp, "volume": vol, "ohlc": {"open": close + 1, "close": close},
                      "last_trade_time": datetime.strptime(self.day + " 15:29:55", "%Y-%m-%d %H:%M:%S"),
                      "upper_circuit_limit": close * 1.2, "lower_circuit_limit": close * 0.8}
        return out

    def trades(self):
        self.calls.append("trades")
        return [{"tradingsymbol": "SBIN", "quantity": 1}]

    def basket_order_margins(self, orders, consider_positions=True):
        self.calls.append(f"margins:{len(orders)}")
        assert consider_positions is False
        if any(o["tradingsymbol"] in self.margin_fails for o in orders):
            raise kite_ex.InputException("MIS not allowed")
        # margin = a quarter of the price (4x), INFY a third (3x)
        return {"orders": [{"tradingsymbol": o["tradingsymbol"],
                            "total": self.stocks[o["tradingsymbol"]][3] / (3 if o["tradingsymbol"] == "INFY" else 4),
                            "leverage": 9} for o in orders]}

    # candles
    def historical_series(self, token, from_dt, to_dt, interval, rule, pace=None):
        self.calls.append(f"hist:{interval}:{from_dt:%Y-%m-%d %H:%M}")
        import kitecore
        step = {"5minute": 300, "day": 86400}[interval]
        start = datetime(2026, 12, 21, 9, 15, tzinfo=IST) if interval != "day" else datetime(2026, 11, 2, tzinfo=IST)
        bars = [[(start + timedelta(seconds=i * step)).strftime("%Y-%m-%dT%H:%M:%S+0530"),
                 100 + i, 101 + i, 99 + i, 100.5 + i, 1000 + i] for i in range(self.hist_bars)]
        return kitecore.kite_candles(json.dumps({"status": "success", "data": {"candles": bars}}).encode(), rule)


class KiteDataCase(AppTestCase):
    def setUp(self):
        super().setUp()
        self.logged_in()
        self.svc = kite.service
        self.fake = FakeKite()
        self.svc._client = lambda: self.fake
        self.svc._pacer = kite_candles._HistPacer(0)
        p = mock.patch.object(kite_quotes, "QUOTE_MIN_GAP", 0)
        p.start()
        self.addCleanup(p.stop)
        kite_client._warn_seen.clear()

    def count(self, what: str) -> int:
        return sum(1 for c in self.fake.calls if c == what or c.startswith(what + ":"))


# =============================================================================
# instruments, quotes, circuit limits, leverage (kite_quotes.py)
# =============================================================================
class InstrumentTests(KiteDataCase):
    def test_loaded_once_an_hour_with_search_and_etfs(self):
        self.assertEqual(self.svc.token_for("SBIN"), 779521)
        self.assertEqual(self.svc.token_for("NSE:INFY"), 408065)
        self.assertEqual(self.count("instruments"), 1)            # cached
        self.assertIn("SBIN", [r["symbol"] for r in self.svc.search_symbols("SB")])
        self.assertEqual(self.svc._etfs, {"NIFTYBEES"})
        self.svc._instruments_loaded_at -= 3601                   # an hour later: fetched again
        self.svc.token_for("SBIN")
        self.assertEqual(self.count("instruments"), 2)

    def test_unknown_symbol(self):
        with self.assertRaisesRegex(KiteError, "Instrument not found for NOPE"):
            self.svc.token_for("NOPE")

    def test_universe_keeps_equities_only(self):
        keys = self.svc._universe_keys("all")
        self.assertEqual(sorted(keys), ["NSE:BAJAJ-AUTO", "NSE:INFY", "NSE:SBIN", "NSE:TCS"])   # no -BE, no ETF
        self.assertEqual(sorted(self.svc._universe_keys("fno")), ["NSE:SBIN", "NSE:TCS"])
        self.svc._universe_keys("fno")
        self.assertEqual(self.count("market.instruments"), 1)     # NFO dump cached too

    def test_nfo_dump_that_isnt_csv_is_an_error(self):
        self.fake._get_raw = lambda *a, **k: Reply({"status": "error", "error_type": "GeneralException",
                                                     "message": "down"}, status=503)
        with self.assertRaisesRegex(kite_ex.GeneralException, "down"):
            self.svc._ensure_fno()


class QuoteTests(KiteDataCase):
    def test_ltp_and_watchlist_quotes(self):
        self.assertEqual(self.svc.ltp(["SBIN", "INFY", "NOPE"]), {"SBIN": 1050.0, "INFY": 1440.0})
        q = self.svc.quotes_many(["SBIN", "NOPE"])
        self.assertEqual(set(q), {"SBIN"})
        self.assertEqual((q["SBIN"]["ltp"], q["SBIN"]["volume"]), (1050.0, 9_000_000))

    def test_open_is_the_last_sessions_until_today_has_traded(self):
        # The fake quotes' last trade is on self.day, whatever today is.
        self.assertEqual(self.svc.circuits("SBIN")["open"], self.svc.quotes_many(["SBIN"])["SBIN"]["open"])
        self.assertGreater(self.svc.circuits("SBIN")["open"], 0)
        self.assertIsNone(kite_quotes.QuotesMixin._session_open({}))

    def test_circuits_cached_then_refreshed_in_one_call(self):
        a = self.svc.circuits_many(["SBIN", "INFY"])
        self.assertEqual(a["SBIN"]["upper"], 1200.0)
        self.assertEqual(self.count("quote"), 1)
        self.svc.circuits_many(["SBIN", "INFY"])
        self.assertEqual(self.count("quote"), 1)                   # still fresh
        for s in ("SBIN", "INFY"):
            self.svc._circuits[s] = (self.svc._circuits[s][0] - 60, self.svc._circuits[s][1])
        self.svc.circuits_many(["SBIN", "INFY"])
        self.assertEqual(self.count("quote"), 2)                   # both stale: ONE call
        self.assertEqual(self.svc.circuits("TCS")["lower"], 2400.0)

    def test_a_failed_refresh_keeps_the_last_known_limits(self):
        first = self.svc.circuits_many(["SBIN"])["SBIN"]
        self.fake.quote_error = RuntimeError("timeout")
        with self.assertLogs("kitechart", "WARNING") as logs:
            again = self.svc.circuits_many(["SBIN"], max_age=0)["SBIN"]
        self.assertEqual(again, first)
        self.assertIn("keeping last known", logs.output[0])

    def test_a_rejected_token_logs_out(self):
        self.fake.quote_error = kite_ex.TokenException("expired")
        with self.assertRaises(SessionExpired):
            self.svc.circuits_many(["SBIN"])
        self.assertEqual(store.load()["kite"]["access_token"], "")

    def test_trades(self):
        self.assertEqual(self.svc.trades_today(), [{"tradingsymbol": "SBIN", "quantity": 1}])


class LeverageTests(KiteDataCase):
    def test_from_price_and_margin_one_call_then_cached(self):
        self.assertEqual(self.svc.leverage_many(["SBIN", "INFY"]), {"SBIN": 4.0, "INFY": 3.0})
        self.assertEqual(self.fake.calls.count("margins:2"), 1)
        self.svc.leverage_many(["SBIN", "INFY"])
        self.assertEqual(self.count("margins"), 1)                 # cached

    def test_one_stock_without_mis_doesnt_sink_the_rest(self):
        self.fake.margin_fails = {"TCS"}
        with self.assertLogs("kitechart", "WARNING"):
            lev = self.svc.leverage_many(["SBIN", "TCS", "INFY"])
        self.assertEqual(lev, {"SBIN": 4.0, "INFY": 3.0})          # asked one by one after the basket failed

    def test_kites_own_figure_when_prices_fail_and_last_known_after(self):
        self.fake.ltp_error = RuntimeError("down")
        self.assertEqual(self.svc.leverage_many(["SBIN"]), {"SBIN": 9.0})
        self.fake.ltp_error = None
        self.fake.margin_fails = {"SBIN"}
        with self.assertLogs("kitechart", "WARNING"):
            self.assertEqual(self.svc.leverage_many(["SBIN"], max_age=0), {"SBIN": 9.0})   # kept

    def test_a_rejected_token_logs_out(self):
        self.fake.basket_order_margins = mock.Mock(side_effect=kite_ex.TokenException("expired"))
        with self.assertRaises(SessionExpired):
            self.svc.leverage_many(["SBIN"])


class QuotePacingTests(KiteDataCase):
    def test_quote_calls_are_spaced_out(self):
        clock = [100.0]
        slept = []

        def sleep(s):
            slept.append(round(s, 2))
            clock[0] += s
        with mock.patch.object(kite_quotes, "QUOTE_MIN_GAP", 1.05), \
                mock.patch.object(kite_quotes.time, "monotonic", lambda: clock[0]), \
                mock.patch.object(kite_quotes.time, "sleep", sleep):
            self.svc._quote_wait()
            clock[0] += 0.3
            self.svc._quote_wait()
            clock[0] += 2
            self.svc._quote_wait()
        self.assertEqual(slept, [0.75])                            # only the call 0.3 s after the last


# =============================================================================
# the market sweep behind pages 1/3/4/6 (kite_market.py)
# =============================================================================
class MarketTests(KiteDataCase):
    def test_top_100_companies_left_out_when_unticked(self):
        f = {"universe": "all", "min_price": 0, "max_price": 100000, "min_volume": 0}
        mc = market_cap.MarketCapRanks()
        mc._loaded, mc._next_check = True, float("inf")
        with mock.patch.object(kite_market, "market_cap", mc), mock.patch.object(kite_market, "TOP_COMPANIES", 2):
            hide = {**f, "show_top100": False}
            self.assertEqual(self.svc.lists(hide)["top_gainers"], self.svc.lists(f)["top_gainers"])   # no ranks yet
            mc._use("2026-12-21", ["SBIN", "INFY", "TCS"])
            d = self.svc.lists(hide)
            self.assertEqual([r["symbol"] for r in d["top_gainers"]], ["BAJAJ-AUTO", "TCS"])
            self.assertEqual(d["top_losers"], [])
            self.assertFalse({"SBIN", "INFY"} & {r["symbol"] for r in d["active_gainers"] + d["active_losers"]})
            shown = self.svc.lists({**f, "show_top100": True})
            self.assertIn("SBIN", [r["symbol"] for r in shown["top_gainers"]])

    def test_four_lists_from_one_sweep_with_company_names(self):
        f = {"universe": "all", "min_price": 0, "max_price": 100000, "min_volume": 0}
        d = self.svc.lists(f)
        self.assertEqual([r["symbol"] for r in d["top_gainers"]], ["BAJAJ-AUTO", "SBIN", "TCS"])
        self.assertEqual([r["symbol"] for r in d["top_losers"]], ["INFY"])
        self.assertEqual(d["top_gainers"][1]["name"], "STATE BANK OF INDIA")
        self.assertEqual(d["session"], "2026-12-21")
        self.assertEqual(d["breadth"]["total"], 4)
        self.svc.lists(f)
        self.assertEqual(self.count("market.quote"), 1)            # the sweep is reused

    def test_price_and_volume_filters(self):
        d = self.svc.lists({"universe": "all", "min_price": 1100, "max_price": 5000, "min_volume": 3_000_000})
        self.assertEqual([r["symbol"] for r in d["top_gainers"]], [])     # SBIN under 1100, TCS low volume
        self.assertEqual([r["symbol"] for r in d["top_losers"]], ["INFY"])

    def test_big_universes_are_swept_500_at_a_time(self):
        many = {f"S{i:04d}": (10_000 + i, f"CO {i}", 100.0, 101.0, 1000) for i in range(1200)}
        self.fake.stocks = many
        self.svc.market("all")
        self.assertEqual(self.count("market.quote"), 3)            # 500 + 500 + 200

    def test_stale_sweep_served_while_a_new_one_runs(self):
        first = self.svc.market("all")
        self.svc._scan = (time.time() - 60, "all", first)           # stale (> 20 s), still servable (< 120 s)
        with mock.patch.object(kite_market, "_market_live", lambda now=None: True):
            self.assertIs(self.svc.market("all"), first)            # returned at once
            for _ in range(100):                                     # ... and re-swept in the background
                if self.svc._scan[2] is not first:
                    break
                time.sleep(0.02)
        self.assertIsNot(self.svc._scan[2], first)
        self.svc._scan = (time.time() - 10_000, "all", first)       # too old: swept before answering
        self.assertIsNot(self.svc.market("all"), first)

    def test_logged_out_is_reported_even_with_a_saved_sweep(self):
        self.svc.market("all")
        self.svc._client = mock.Mock(side_effect=SessionExpired("Session expired."))
        with self.assertRaises(SessionExpired):
            self.svc.lists({"universe": "all"})

    def test_a_reply_rust_cant_read(self):
        self.fake._get_raw = lambda *a, **k: Reply(b'{"status": "success", "data": 7}')
        self.svc._ensure_instruments()
        with self.assertRaisesRegex(KiteError, "Unexpected quote reply"):
            self.svc.market("all")

    def test_market_hours(self):
        at = lambda *t: datetime(*t, tzinfo=IST)
        self.assertTrue(kite_market._market_live(at(2026, 12, 21, 9, 0)))      # Monday, pre-open
        self.assertTrue(kite_market._market_live(at(2026, 12, 21, 15, 35)))
        self.assertFalse(kite_market._market_live(at(2026, 12, 21, 15, 36)))
        self.assertFalse(kite_market._market_live(at(2026, 12, 21, 8, 59)))
        self.assertFalse(kite_market._market_live(at(2026, 12, 19, 11, 0)))    # Saturday

    def test_failed_background_sweep_is_logged(self):
        self.svc._do_scan = mock.Mock(side_effect=KiteError("Quote error: down"))
        with self.assertLogs("kitechart", "WARNING") as logs:
            self.svc._rescan_bg("all")
        self.assertIn("Market scan failed", logs.output[0])
        self.assertFalse(self.svc._scan_lock.locked())


# =============================================================================
# candles (kite_candles.py)
# =============================================================================
class CandleTests(KiteDataCase):
    def test_full_load_then_shared_then_refresh_since(self):
        series, sent = self.svc.candles("SBIN", "5minute")
        bars = json.loads(series.json)
        self.assertEqual(len(bars), 30)
        self.assertAlmostEqual(sent, time.time(), delta=5)
        self.svc.candles("SBIN", "5minute")                        # a second chart, same stock
        self.assertEqual(self.count("hist"), 1)
        since = int(time.time()) - 600
        self.svc._candle_store = __import__("kitecore").CandleStore()
        self.svc.candles("SBIN", "5minute", since=since)
        want = datetime.fromtimestamp(since - 300, IST).strftime("%Y-%m-%d %H:%M")   # one bar earlier
        self.assertIn(f"hist:5minute:{want}", self.fake.calls)

    def test_week_is_resampled_from_days(self):
        series, _ = self.svc.candles("SBIN", "week")
        self.assertTrue(any(c.startswith("hist:day:") for c in self.fake.calls))
        self.assertLess(len(json.loads(series.json)), 30)          # 30 days -> a handful of weeks

    def test_unsupported_interval_and_unknown_stock(self):
        with self.assertRaisesRegex(KiteError, "Unsupported interval"):
            self.svc.candles("SBIN", "2minute")
        with self.assertRaisesRegex(KiteError, "Instrument not found"):
            self.svc.candles("NOPE", "5minute")

    def test_kite_errors_are_reported(self):
        self.fake.historical_series = mock.Mock(side_effect=kite_ex.NetworkException("Gateway timed out"))
        with self.assertRaisesRegex(KiteError, "Historical data error: Gateway timed out"):
            self.svc.candles("SBIN", "5minute")

    def test_visible_charts_go_before_background_ones(self):
        pacer = kite_candles._HistPacer(0.15)
        pacer._last = time.monotonic()                              # the next call must wait
        order = []

        def call(name, urgent):
            pacer.wait(urgent)
            order.append(name)
        threads = [threading.Thread(target=call, args=("background 1", False))]
        threads[0].start()
        time.sleep(0.03)
        for name, urgent in (("visible", True), ("background 2", False)):
            threads.append(threading.Thread(target=call, args=(name, urgent)))
            threads[-1].start()
            time.sleep(0.03)
        for t in threads:
            t.join(5)
        self.assertEqual(order, ["visible", "background 1", "background 2"])


# =============================================================================
# company-size ranks from NSE's market-cap file (market_cap.py)
# =============================================================================
MCAP_HEAD = "Trade Date,Symbol,Series,Security Name,Category,Issue Size,Market Cap(Rs.)              \n"


def pr_zip(*rows, name="mcap21122026.csv", head=MCAP_HEAD) -> bytes:
    """NSE's end-of-day zip with (symbol, series, market cap) rows, padded like the real one."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("readme.txt", "x")
        z.writestr(name, head + "".join(f"21 DEC 2026,{s},{se},NAME   ,Listed,   10,   {cap}   \n" for s, se, cap in rows))
    return buf.getvalue()


PR_ZIP = pr_zip(("INFY", "EQ", "500.00"), ("Total", "", "9999.00"), ("SBIN", "EQ", "900.00"), ("TINY", "SM", "5.00"),
                ("ABC", "BE", "50.00"), ("AREIT", "RR", "800.00"), ("BAJAJ-AUTO", "EQ", "300.00"))


class MarketCapTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.asked: list[str] = []
        self.files = {"PR211226.zip": PR_ZIP}
        for target, name, new in ((market_cap.requests, "get", self.fake_get), (market_cap, "datetime", mock.Mock())):
            p = mock.patch.object(target, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.today(2026, 12, 23)
        self.mc = market_cap.MarketCapRanks()

    def today(self, *ymd):
        market_cap.datetime.now.return_value = datetime(*ymd, 12, 0, tzinfo=IST)

    def fake_get(self, url, **_kw):
        name = url.rsplit("/", 1)[1]
        self.asked.append(name)
        r = requests.Response()
        r.status_code = 200 if name in self.files else 404
        r._content = self.files.get(name, b"")
        return r

    def test_eq_companies_only_biggest_first(self):
        self.assertEqual(market_cap.parse(PR_ZIP), ["SBIN", "INFY", "BAJAJ-AUTO"])   # no BE, SME, REIT or total

    def test_newest_file_is_found_ranked_and_kept_for_the_next_start(self):
        self.mc.refresh()
        self.assertEqual(self.asked, ["PR231226.zip", "PR221226.zip", "PR211226.zip"])
        again = market_cap.MarketCapRanks()                        # a restart, NSE not needed
        again._next_check = float("inf")
        self.assertEqual(again.ranks(["SBIN", "ABC-BE", "BAJAJ-AUTO", "NIFTYBEES", "SBIN-N1"]),
                         {"SBIN": [1, 3], "ABC-BE": None, "BAJAJ-AUTO": [3, 3], "NIFTYBEES": None, "SBIN-N1": None})
        self.asked.clear()
        again.refresh()                                            # nothing newer: not downloaded again
        self.assertEqual(self.asked, ["PR231226.zip", "PR221226.zip"])
        self.files["PR231226.zip"] = pr_zip(("INFY", "EQ", "1000"), ("SBIN", "EQ", "900"))
        again.refresh()
        self.assertEqual(again.ranks(["INFY"]), {"INFY": [1, 2]})

    def test_background_check_keeps_the_old_list_when_nse_fails(self):
        self.mc.refresh()
        self.files = {"PR231226.zip": b"<html>blocked</html>"}
        self.assertTrue(self.mc._lock.acquire(blocking=False))
        self.mc._refresh_bg()                                      # what the thread runs: never raises
        self.assertFalse(self.mc._lock.locked())
        self.assertLessEqual(self.mc._next_check, time.monotonic() + market_cap.RETRY_AFTER)
        self.assertEqual(self.mc.ranks(["SBIN"]), {"SBIN": [1, 3]})

    def test_ranks_start_the_background_check(self):
        go, get = threading.Event(), market_cap.requests.get
        with mock.patch.object(market_cap.requests, "get", lambda *a, **k: go.wait(5) and get(*a, **k)):
            self.assertEqual(self.mc.ranks(["SBIN"]), {"SBIN": None})   # NSE is slow: answers at once
            go.set()
            self.join_check()
        self.assertEqual(self.mc.ranks(["SBIN"]), {"SBIN": [1, 3]})

    @staticmethod
    def join_check():
        for t in threading.enumerate():
            if t.name == "market-cap":
                t.join(5)

    def test_damaged_files(self):
        for body in (b"nope", pr_zip(name="other.csv"), pr_zip(), pr_zip(("A", "EQ", "1"), head="a,b\n")):
            with self.assertRaises(ValueError):
                market_cap.parse(body)
        # damaged, or saved by the version that ranked every series: not used
        for saved in ('{"day": 5}', '{"day": "2026-12-21", "symbols": ["SBIN"]}'):
            with open(self.mc._path(), "w") as f:
                f.write(saved)
            mc = market_cap.MarketCapRanks()
            mc._next_check = float("inf")
            self.assertEqual((mc.ranks(["SBIN"]), mc._day), ({"SBIN": None}, ""))

    def test_route(self):
        self.mc.refresh()
        self.mc._next_check = float("inf")
        with mock.patch.object(web, "market_cap", self.mc):
            r = self.client.get("/api/ranks?symbols=INFY,NOPE", headers={"Host": "127.0.0.1:5000"})
        self.assertEqual(r.get_json(), {"ranks": {"INFY": [2, 3], "NOPE": None}})


# =============================================================================
# the routes the page calls (web.py): request in, JSON and status code out
# =============================================================================
class RouteTests(KiteDataCase):
    HOST = {"Host": "127.0.0.1:5000"}
    SAME = {**HOST, "Origin": "http://127.0.0.1:5000"}

    def setUp(self):
        super().setUp()
        store.update(lambda c: c["nse"].update(min_price=0, max_price=100000, min_volume=0))   # every stock in range

    def get(self, path):
        return self.client.get(path, headers=self.HOST)

    def logged_out(self):
        self.svc._client = mock.Mock(side_effect=SessionExpired("Session expired. Please log in again."))

    def test_lists(self):
        r = self.get("/api/lists?want=top_gainers,top_losers")
        d = r.get_json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["symbol"] for x in d["top_gainers"]], ["BAJAJ-AUTO", "SBIN", "TCS"])
        self.assertEqual(d["active_gainers"], [])                  # not asked for: no leverage lookups
        self.assertEqual((d["session"], d["universe"], d["source"]), ("2026-12-21", "all", "kite"))
        self.logged_out()
        r = self.get("/api/lists")
        self.assertEqual((r.status_code, r.get_json()["code"]), (401, "session_expired"))
        self.svc._client = mock.Mock(side_effect=KiteError("Quote error: down"))
        self.assertEqual(self.get("/api/lists").status_code, 502)

    def test_lists_leave_out_stocks_without_leverage(self):
        self.fake.margin_fails = {"SBIN"}
        with self.assertLogs("kitechart", "WARNING"):
            d = self.get("/api/lists?want=top_gainers").get_json()
        self.assertEqual([x["symbol"] for x in d["top_gainers"]], ["BAJAJ-AUTO", "TCS"])

    def test_symbol_routes(self):
        self.assertEqual(self.get("/api/ltp?symbols=SBIN,INFY").get_json(), {"ltp": {"SBIN": 1050.0, "INFY": 1440.0}})
        self.assertEqual(self.get("/api/circuits?symbols=SBIN").get_json()["circuits"]["SBIN"]["upper"], 1200.0)
        self.assertEqual(self.get("/api/quotes?symbols=TCS").get_json()["quotes"]["TCS"]["ltp"], 3030.0)
        self.fake.margin_fails = {"NOPE"}
        self.fake.stocks["NOPE"] = (5, "NO MIS", 10.0, 10.0, 1)
        with self.assertLogs("kitechart", "WARNING"):
            lev = self.get("/api/leverage?symbols=SBIN,NOPE").get_json()["leverage"]
        self.assertEqual(lev, {"SBIN": 4.0, "NOPE": None})          # null: Zerodha gave none
        self.assertEqual(self.get("/api/ltp?symbols=").get_json(), {"ltp": {}})
        self.svc._client = mock.Mock(side_effect=KiteError("API key not set."))
        r = self.get("/api/ltp?symbols=SBIN")
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "API key not set."))

    def test_search(self):
        self.assertEqual(self.get("/api/search?q=").get_json(), {"results": []})
        self.assertIn("INFY", [x["symbol"] for x in self.get("/api/search?q=INF").get_json()["results"]])
        self.logged_out()                                          # the instrument list loaded above still answers
        self.assertTrue(self.get("/api/search?q=INF").get_json()["results"])
        self.svc._instruments = {}                                  # never loaded + logged out:
        d = self.get("/api/search?q=INF").get_json()                # no suggestions, and no error box
        self.assertEqual(d["results"], [])
        self.assertIn("Session expired", d["error"])

    def test_candles(self):
        r = self.get("/api/candles?symbol=SBIN&interval=5minute")
        d = r.get_json()                                           # Rust's candle JSON spliced in: still valid JSON
        self.assertEqual((r.status_code, d["symbol"], d["instrument_token"], len(d["candles"])), (200, "SBIN", 779521, 30))
        self.assertEqual(d["circuits"]["upper"], 1200.0)
        self.assertEqual(self.get("/api/candles?symbol=").status_code, 400)
        r = self.get("/api/candles?symbol=NOPE")
        self.assertEqual(r.status_code, 400)
        self.assertIn("Instrument not found", r.get_json()["error"])
        self.logged_out()
        with self.assertLogs("kitechart", "WARNING"):
            r = self.get("/api/candles?symbol=SBIN")
        self.assertEqual((r.status_code, r.get_json()["code"]), (401, "session_expired"))

    def test_brokerage_data(self):
        r = self.get("/x/brk/data")
        self.assertEqual(r.status_code, 200)
        self.assertIn("rates_checked", r.get_json())
        self.assertIn("no-store", r.headers["Cache-Control"])
        self.svc._client = mock.Mock(side_effect=KiteError("Trades error: down"))
        self.assertEqual(self.get("/x/brk/data").status_code, 400)

    def test_live_stream_delivers_ticks_and_cleans_up(self):
        hub = ticker.ticker_hub
        with hub._lock:
            hub._tok2sym = {779521: "SBIN"}
        before = hub.health()["listeners"]
        hub.set_symbols = mock.Mock()
        hub._wants["popout-9"] = ["SBIN"]
        r = self.client.get("/api/stream?client=popout-9", headers=self.HOST, buffered=False)
        self.assertEqual(r.mimetype, "text/event-stream")
        chunks = iter(r.response)
        self.assertEqual(next(chunks), b"retry: 3000\n\n")
        hub._on_ticks(None, [{"instrument_token": 779521, "last_price": 1060.0}])
        self.assertIn(b'"price":1060.0', next(chunks))
        self.assertEqual(hub.health()["listeners"], before + 1)
        with mock.patch.object(hub, "_apply_symbols"):
            r.close()                                              # the window closed
        self.assertEqual(hub.health()["listeners"], before)
        self.assertNotIn("popout-9", hub._wants)                   # its symbols are dropped

    def test_popout_outside_the_app_window(self):
        post = lambda body: self.client.post("/api/popout", json=body, headers=self.SAME)
        self.assertEqual(post({"page": 2}).get_json(), {"ok": False})     # plain browser: page uses window.open
        self.assertEqual(post({"page": 9}).status_code, 400)
        self.assertEqual(post({"stock": "X" * 41}).status_code, 400)


# =============================================================================
# the raw HTTP layer (kite_client.py)
# =============================================================================
class RawClientTests(unittest.TestCase):
    def client(self, *replies):
        k = FastKiteConnect(api_key="key1", access_token="tok")
        k.reqsession = mock.Mock()
        k.reqsession.request.side_effect = list(replies)
        return k

    def test_requests_carry_the_login_and_rust_parses_the_reply(self):
        k = self.client(Reply(instruments_csv(), ctype="text/csv"))
        inst, idx = k.instruments_index("NSE")
        self.assertEqual(inst["NSE:SBIN"], 779521)
        self.assertEqual(idx.name_of("INFY"), "INFOSYS")
        args, kw = k.reqsession.request.call_args
        self.assertEqual(args[0], "GET")
        self.assertTrue(args[1].endswith("/instruments/NSE"))
        self.assertEqual(kw["headers"]["Authorization"], "token key1:tok")
        self.assertTrue(kw["verify"])

    def test_kite_errors_become_kiteconnect_exceptions(self):
        hook = mock.Mock()
        k = self.client(Reply({"status": "error", "error_type": "TokenException", "message": "Token is invalid"}, 403))
        k.set_session_expiry_hook(hook)
        with self.assertRaisesRegex(kite_ex.TokenException, "Token is invalid"):
            k.instruments_index()
        hook.assert_called_once()
        k = self.client(Reply(b"<html>Bad gateway</html>", 502, "text/html"))
        with self.assertRaisesRegex(kite_ex.DataException, "Unexpected reply \\(502\\)"):
            k.instruments_index()
        k = self.client(Reply(b"{not json", 500))
        with self.assertRaisesRegex(kite_ex.DataException, "Couldn't parse"):
            k.instruments_index()
        k = self.client(Reply({"status": "error", "error_type": "NoSuchThing", "message": "odd"}, 500))
        with self.assertRaisesRegex(kite_ex.GeneralException, "odd"):
            k.instruments_index()

    def test_candles_rust_reads_and_the_fallbacks(self):
        bars = [["2026-12-21T09:15:00+0530", 1, 2, 0.5, 1.5, 10], ["2026-12-21T09:20:00+0530", 1.5, 3, 1, 2, 20]]
        k = self.client(Reply({"status": "success", "data": {"candles": bars}}))
        s = k.historical_series(779521, datetime(2026, 12, 21, 9, 0), datetime(2026, 12, 21, 10, 0), "5minute", None)
        self.assertEqual([b["close"] for b in json.loads(s.json)], [1.5, 2])
        params = k.reqsession.request.call_args[1]["params"]
        self.assertEqual((params["from"], params["interval"]), ("2026-12-21 09:00:00", "5minute"))
        # an error reply that Rust can't use as candles goes to kiteconnect's handling
        k = self.client(Reply({"status": "error", "error_type": "InputException", "message": "bad range"}),)
        with self.assertRaisesRegex(kite_ex.InputException, "bad range"):
            k.historical_series(1, datetime(2026, 12, 21), datetime(2026, 12, 21), "day", None)

    def zerodha_days(self, listed=datetime(2000, 1, 1)):
        """A client whose Zerodha has a bar for every day since `listed`, and
        like the real one refuses more than 2000 days in one request."""
        def answer(_method, _url, params, **_kw):
            start, end = (datetime.strptime(params[k], "%Y-%m-%d %H:%M:%S") for k in ("from", "to"))
            if end - start > timedelta(days=2000):
                return Reply({"status": "error", "error_type": "InputException",
                              "message": "interval exceeds max limit: 2000 days"}, 400)
            d, bars = max(start.replace(hour=0, minute=0, second=0), listed), []
            while d <= end:
                bars.append([d.strftime("%Y-%m-%dT00:00:00+0530"), 10, 12, 8, 11, 1])
                d += timedelta(days=1)
            return Reply({"status": "success", "data": {"candles": bars}})
        k = self.client()
        k.reqsession.request.side_effect = answer
        return k

    def test_every_interval_stays_within_zerodhas_range_limit(self):
        now = datetime(2026, 12, 22, 10, 57, 3)
        for interval, n_requests in (("day", 1), ("week", 1), ("month", 2)):
            with self.subTest(interval=interval):
                native, lookback = store.INTERVAL_PLAN[interval]
                k, pace = self.zerodha_days(), mock.Mock()
                # the request leaves a little after its start was worked out (pacing)
                k.historical_series(1, now - lookback, now + timedelta(seconds=5), native,
                                    None if interval == "day" else interval, pace)
                self.assertEqual(k.reqsession.request.call_count, n_requests)
                self.assertEqual(pace.call_count, n_requests - 1, "each extra request waits its turn")

    def test_monthly_bars_are_whole_across_the_two_requests(self):
        now = datetime(2026, 12, 22, 10, 57, 3)
        start = now - store.INTERVAL_PLAN["month"][1]
        k = self.zerodha_days()
        bars = json.loads(k.historical_series(1, start, now, "day", "month").json)
        months = [datetime.fromtimestamp(b["time"], IST).strftime("%Y-%m") for b in bars]
        self.assertEqual(len(months), (now.year - start.year) * 12 + now.month - start.month + 1)
        self.assertEqual(months, sorted(set(months)), "each month once, in order")
        # one unit of volume a day: every day counted once, none lost at the cut
        self.assertEqual(sum(b["volume"] for b in bars), (now.date() - start.date()).days + 1)

    def test_monthly_bars_of_a_newly_listed_stock(self):
        now = datetime(2026, 12, 22, 10, 57, 3)
        k = self.zerodha_days(listed=datetime(2026, 11, 10))       # nothing in the older request
        bars = json.loads(k.historical_series(1, now - timedelta(days=3990), now, "day", "month").json)
        self.assertEqual([b["volume"] for b in bars], [21, 22])

    def test_an_error_in_either_monthly_request_is_reported(self):
        now = datetime(2026, 12, 22, 10, 57, 3)
        good = Reply({"status": "success", "data": {"candles": [["2017-01-02T00:00:00+0530", 1, 2, 1, 2, 5]]}})
        bad = Reply({"status": "error", "error_type": "InputException", "message": "bad range"}, 400)
        odd = Reply({"status": "error", "error_type": "InputException", "message": "bad range"})   # an error sent as 200
        for replies in ([bad], [good, bad], [odd], [good, odd]):
            with self.subTest(replies=len(replies)), self.assertRaisesRegex(kite_ex.InputException, "bad range"):
                self.client(*replies).historical_series(1, now - timedelta(days=3990), now, "day", "month")

    def test_a_403_that_means_a_dead_session(self):
        e = kite_ex.PermissionException("Invalid `api_key` or `access_token`.", code=403)
        self.assertTrue(kite_client._looks_like_bad_token(e))
        self.assertFalse(kite_client._looks_like_bad_token(kite_ex.PermissionException("Not allowed", code=403)))
        self.assertFalse(kite_client._looks_like_bad_token(kite_ex.GeneralException("token", code=500)))

    def test_repeated_warnings_are_rate_limited(self):
        kite_client._warn_seen.clear()
        with self.assertLogs("kitechart", "WARNING") as logs:
            for _ in range(5):
                kite_client.warn_throttled("same", "the same problem")
            kite_client.warn_throttled("other", "another problem")
        self.assertEqual(len(logs.output), 2)


# =============================================================================
# live ticks: one websocket for every open window (ticker.py)
# =============================================================================
class FakeTicker:
    """Stands in for FastKiteTicker (no websocket)."""
    MODE_QUOTE = "quote"
    made: list["FakeTicker"] = []
    fail_connect = False

    def __init__(self, api_key, access_token):
        self.api_key, self.access_token = api_key, access_token
        self.subscribed: set[int] = set()
        self.modes: list = []
        self.connected = False
        self.closed = False
        FakeTicker.made.append(self)

    def connect(self, threaded=False):
        if FakeTicker.fail_connect:
            raise OSError("no route to host")
        self.connected = True

    def is_connected(self):
        return self.connected

    def subscribe(self, toks):
        self.subscribed |= set(toks)

    def unsubscribe(self, toks):
        self.subscribed -= set(toks)

    def set_mode(self, mode, toks):
        self.modes.append((mode, sorted(toks)))

    def close(self):
        self.closed = True


class TickerHubTests(KiteDataCase):
    def setUp(self):
        super().setUp()
        FakeTicker.made, FakeTicker.fail_connect = [], False
        p = mock.patch.object(ticker, "FastKiteTicker", FakeTicker)
        p.start()
        self.addCleanup(p.stop)
        self.hub = ticker.TickerHub(self.svc)

    def test_streams_the_union_of_every_windows_symbols(self):
        self.hub.set_symbols(["SBIN", "INFY"], "main")
        ws = FakeTicker.made[0]
        self.assertEqual(ws.subscribed, {779521, 408065})
        self.assertEqual(ws.modes[-1], ("quote", [408065, 779521]))
        self.hub.set_symbols(["NSE:TCS", "SBIN", "NOPE", ""], "popout-2")   # unknown / empty skipped
        self.assertEqual(ws.subscribed, {779521, 408065, 2953217})
        self.hub.set_symbols(["SBIN"], "main")                     # INFY no longer anywhere
        self.assertEqual(ws.subscribed, {779521, 2953217})
        self.hub.drop_client("popout-2")                           # window closed
        self.assertEqual(ws.subscribed, {779521})
        self.hub.drop_client("never-opened")
        self.assertEqual(len(FakeTicker.made), 1)                  # one socket throughout

    def test_ticks_reach_every_listener_with_a_snapshot_for_new_ones(self):
        self.hub.set_symbols(["SBIN"], "main")
        a = self.hub.add_client()
        self.hub._on_ticks(None, [{"instrument_token": 779521, "last_price": 1051.5, "volume_traded": 9_100_000},
                                  {"instrument_token": 1, "last_price": 3},              # not on screen
                                  {"instrument_token": None, "last_price": 1}])
        msg = a.get_nowait()
        self.assertEqual(json.loads(msg[6:]), {"ticks": [{"symbol": "SBIN", "price": 1051.5, "volume": 9_100_000}]})
        b = self.hub.add_client()                                  # a window opened later
        self.assertEqual(json.loads(b.get_nowait()[6:])["ticks"][0]["price"], 1051.5)
        self.assertEqual(self.hub.health(), {"connected": True, "instruments": 1, "listeners": 2})
        self.hub.remove_client(b)
        self.assertEqual(self.hub.health()["listeners"], 1)

    def test_a_slow_window_never_blocks_the_others(self):
        self.hub.set_symbols(["SBIN"], "main")
        slow, fast = self.hub.add_client(), self.hub.add_client()

        def flood():
            for i in range(150):                                    # more than a queue holds
                self.hub._on_ticks(None, [{"instrument_token": 779521, "last_price": 1000 + i}])
                fast.get_nowait()
        t = threading.Thread(target=flood, daemon=True)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive(), "a window that doesn't read its ticks blocked the others")
        self.assertEqual(slow.qsize(), 100)
        self.assertRaises(queue.Empty, fast.get_nowait)

    def test_reopened_after_a_new_login_and_resubscribed_on_connect(self):
        self.hub.set_symbols(["SBIN"], "main")
        first = FakeTicker.made[0]
        self.vault.set("access_token", "tok2")
        store.update(lambda c: c["kite"].update(access_token="tok2"))
        self.hub.set_symbols(["SBIN"], "main")
        self.assertTrue(first.closed)
        second = FakeTicker.made[1]
        self.assertEqual(second.access_token, "tok2")
        fresh = FakeTicker("key1", "tok2")
        self.hub._on_connect(fresh, None)                            # e.g. after a reconnect
        self.assertEqual(fresh.subscribed, {779521})

    def test_connect_failure_is_logged_and_retried_next_time(self):
        FakeTicker.fail_connect = True
        with self.assertLogs("kitechart", "WARNING") as logs:
            self.hub.set_symbols(["SBIN"], "main")
        self.assertIn("websocket connect failed", logs.output[0])
        self.assertIsNone(self.hub._kws)
        FakeTicker.fail_connect = False
        self.hub.set_symbols(["SBIN"], "main")
        self.assertTrue(self.hub.health()["connected"])

    def test_nothing_opened_when_logged_out(self):
        store.update(lambda c: c["kite"].update(access_token=""))
        self.vault.set("access_token", "")
        self.hub.set_symbols(["SBIN"], "main")
        self.assertEqual(FakeTicker.made, [])



class TickDecoderTests(unittest.TestCase):
    def test_rust_decodes_frames_and_full_mode_falls_back(self):
        import struct
        quote_pkt = struct.pack(">11I", 779521, 105000, 1, 104900, 9_000_000, 10, 20, 104000, 106000, 103000, 100000)
        frame = struct.pack(">HH", 1, len(quote_pkt)) + quote_pkt
        t = ticker.FastKiteTicker.__new__(ticker.FastKiteTicker)
        ticks = t._parse_binary(frame)
        self.assertEqual((ticks[0]["instrument_token"], ticks[0]["last_price"]), (779521, 1050.0))
        full = struct.pack(">HH", 1, 184) + bytes(184)                # full mode: kiteconnect decodes it
        with mock.patch.object(ticker.KiteTicker, "_parse_binary", return_value=["kiteconnect"]) as slow:
            self.assertEqual(t._parse_binary(full), ["kiteconnect"])
            slow.assert_called_once()


if __name__ == "__main__":
    unittest.main()
