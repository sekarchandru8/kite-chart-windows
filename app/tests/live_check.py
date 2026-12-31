"""Live check against the real Zerodha, using the session the app has saved
(log in in the app first). Run by hand, not part of the tests:

    python app/tests/live_check.py

Read-only: no orders, nothing saved. Calls the app's own code paths (the Rust
parsers included): instruments + search, quotes, circuit limits, MIS
leverage, the market sweep behind the lists, candles (full, refresh, day,
week, month), today's trades + the brokerage report, and the live-tick websocket
with its certificate check (each tick also decoded by kiteconnect to compare
with the Rust decoder). Best during market hours (09:15-15:30 IST): outside
them prices don't move and the websocket may send few ticks."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import kitecore                                    # noqa: E402
from kiteconnect import KiteTicker                 # noqa: E402

from kitechart import kite, store, ticker          # noqa: E402

SYMBOLS = ["SBIN", "INFY", "RELIANCE"]
results: list[tuple[str, bool, str]] = []
svc = kite.service

# Read-only: a session Zerodha rejects is reported, not saved as logged out.
rejected: list[str] = []
svc._invalidate = lambda: rejected.append("Zerodha rejected the saved session")


def _norm(ticks):
    """Ticks as comparable values (kiteconnect gives datetimes in full mode only)."""
    return [sorted((k, repr(v)) for k, v in t.items()) for t in (ticks or [])]


def check(name: str):
    def run(fn):
        t0 = time.monotonic()
        try:
            detail = fn()
            ok = True
        except Exception as e:  # report every failure, then go on with the next check
            detail = f"{type(e).__name__}: {e}"
            if os.environ.get("LIVE_CHECK_TRACE"):
                traceback.print_exc()
            ok = False
        results.append((name, ok, f"{detail}  [{time.monotonic() - t0:.1f}s]"))
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}  [{time.monotonic() - t0:.1f}s]", flush=True)
        return fn
    return run


@check("saved session")
def _():
    st = svc.status()
    if not st["logged_in"]:
        raise RuntimeError("not logged in: log in in the app first")
    return f"{(st['session_expires_at'] - time.time()) / 3600:.1f} h left on this login (8 h, or until Zerodha's 06:00 IST logout)"


@check("HTTPS certificates")
def _():
    import requests
    verify = requests.Session().merge_environment_settings("https://api.kite.trade", {}, None, True, None)["verify"]
    return f"requests checks Zerodha against {verify}"


@check("instruments (Rust CSV parser) + search")
def _():
    svc._ensure_instruments()
    toks = {s: svc.token_for(s) for s in SYMBOLS}
    hits = [r["symbol"] for r in svc.search_symbols("RELI", 5)]
    if "RELIANCE" not in hits:
        raise AssertionError(f"search 'RELI' gave {hits}")
    return f"{len(svc._instruments):,} NSE instruments, {len(svc._etfs)} ETFs; tokens {toks}; search ok"


@check("quotes (watchlist)")
def _():
    q = svc.quotes_many(SYMBOLS)
    bad = [s for s in SYMBOLS if not (q.get(s) or {}).get("ltp")]
    if bad:
        raise AssertionError(f"no last price for {bad}")
    return ", ".join(f"{s} ₹{q[s]['ltp']} vol {q[s]['volume']:,}" for s in SYMBOLS)


@check("circuit limits")
def _():
    c = svc.circuits_many(SYMBOLS, max_age=0)
    bad = [s for s in SYMBOLS if not (c[s]["upper"] and c[s]["lower"] and c[s]["lower"] < c[s]["upper"])]
    if bad:
        raise AssertionError(f"bad limits for {bad}: {c}")
    return ", ".join(f"{s} {c[s]['lower']}-{c[s]['upper']}" for s in SYMBOLS)


@check("MIS leverage (margin calculator)")
def _():
    lev = svc.leverage_many(SYMBOLS, max_age=0)
    if not any(v and v >= 1 for v in lev.values()):
        raise AssertionError(f"no leverage numbers: {lev}")
    return ", ".join(f"{s} {v}x" for s, v in lev.items())


@check("market sweep + the four lists (Rust ranking)")
def _():
    nse = store.load()["nse"]
    for universe in ("fno", "all"):
        data = svc.lists({**nse, "universe": universe}, limit=4)
        b = data["breadth"]
        if b["total"] < (100 if universe == "fno" else 1000):
            raise AssertionError(f"{universe}: only {b['total']} stocks in the sweep")
        if universe == "fno":
            fno = b["total"]
    lists = {k: [r["symbol"] for r in data[k]] for k in ("top_gainers", "top_losers", "active_gainers", "active_losers")}
    return (f"session {data['session']}; F&O sweep {fno} stocks, all-NSE {b['total']} "
            f"(up {b['advances']} / down {b['declines']}); top gainers {lists['top_gainers']}, "
            f"most active gainers {lists['active_gainers']}")


@check("candles (Rust parser): full, refresh, day, week, month")
def _():
    out = []
    for iv in ("5minute", "day", "week", "month"):
        series, _sent = svc.candles("SBIN", iv)
        bars = json.loads(series.json)
        times = [b["time"] for b in bars]
        if len(bars) < 20 or times != sorted(times) or len(set(times)) != len(times):
            raise AssertionError(f"{iv}: {len(bars)} bars, times sorted={times == sorted(times)}")
        out.append(f"{iv} {len(bars)} bars (last close {series.last_close})")
        if iv == "5minute":
            time.sleep(0.4)
            since = times[-2]
            part, _ = svc.candles("SBIN", iv, since=since, urgent=True)
            pbars = json.loads(part.json)
            if not pbars or pbars[0]["time"] > since:
                raise AssertionError(f"refresh since {since} gave {len(pbars)} bars")
            out.append(f"refresh {len(pbars)} bars")
    return "; ".join(out)


@check("today's trades + brokerage report (Rust)")
def _():
    trades = svc.trades_today()
    rep = kitecore.brokerage_report(trades)
    return (f"{len(trades)} trades today; report: {len(rep['rows'])} rows, net ₹{rep['net']}, "
            f"rates checked {rep['rates_checked']}")


@check("live-tick websocket (certificate checked; Rust vs kiteconnect decoder)")
def _():
    k = store.load()["kite"]
    toks = [svc.token_for(s) for s in SYMBOLS]
    got, frames, mismatch, events = [], [0], [], []
    connected = threading.Event()

    class Checked(ticker.FastKiteTicker):
        def _parse_binary(self, bin):
            mine = super()._parse_binary(bin)
            theirs = KiteTicker._parse_binary(self, bin) if len(bin) else []
            frames[0] += 1
            if len(bin) > 1 and _norm(mine) != _norm(theirs):
                mismatch.append(len(bin))
            return mine

    kws = Checked(k["api_key"], k["access_token"])

    def on_connect(ws, _response):
        events.append("connected")
        ws.subscribe(toks)
        ws.set_mode(ws.MODE_QUOTE, toks)
        connected.set()

    kws.on_connect = on_connect
    kws.on_ticks = lambda ws, ticks: got.extend(ticks)
    kws.on_error = lambda ws, code, reason: events.append(f"error {code} {reason}")
    kws.on_close = lambda ws, code, reason: events.append(f"closed {code} {reason}")
    kws.connect(threaded=True)
    if not connected.wait(20):
        raise AssertionError(f"no connection in 20 s: {events}")
    time.sleep(15)
    trouble = [e for e in events if e != "connected"]
    kws.close()
    if trouble:
        raise AssertionError(f"the connection had problems: {trouble}")
    if mismatch:
        raise AssertionError(f"Rust and kiteconnect decoded {len(mismatch)} frames differently")
    return (f"connected over a checked TLS connection; {len(got)} ticks in 15 s "
            f"({frames[0]} frames, Rust = kiteconnect on all) for {SYMBOLS}"
            + ("" if got else " — none: normal outside market hours"))


print()
fails = [r for r in results if not r[1]]
if rejected:
    print("NOTE:", rejected[0], "(not saved; log in again in the app)")
print(f"{len(results) - len(fails)} of {len(results)} checks passed.")
sys.exit(1 if fails else 0)
