"""Flask backend: request guard, the page and its files, and every /api route
(login, settings, lists, candles, ticks, day P&L)."""

from __future__ import annotations

import functools
import hashlib
import logging
import os
import queue
import re
import secrets
import sys
import threading
import time
from datetime import datetime
from typing import Any, TypedDict
from urllib.parse import urlencode

from flask import Flask, Response, jsonify, redirect, request, stream_with_context
from flask.json.provider import DefaultJSONProvider

import kitecore  # Rust core (./kitecore): built by packaging/build.ps1
from werkzeug.exceptions import HTTPException
from . import transfer
from .store import CHART_KEYS, finite, INTERVAL_PLAN, IST, PAGES, SECRET_FIELDS, WEB_DIR, _clean_hidden, _clean_watchlist, _web_file, load, update
from .kite import KiteError, SessionExpired, log, service, warn_throttled
from .market_cap import market_cap
from .ticker import ticker_hub


# =============================================================================
# Frontend  (app/templates/index.html, app/static/style.css, app/static/js/*.js)
# =============================================================================
INDEX_HTML = _web_file("templates/index.html")


# Day P&L report window. Standalone (doesn't load app.js) and fetches its data
# fresh each time; closing the window discards it.
BRK_HTML = _web_file("templates/brokerage.html")


STYLE_CSS = _web_file("static/style.css")


# The page's script, in load order. Plain <script> files sharing one global
# scope; index.html loads them in this order and boot.js starts the page.
JS_FILES = ("core.js", "indicators.js",
            "chart-panel.js", "chart-panel-load.js", "chart-panel-live.js", "chart-panel-draw.js",
            "session.js", "sync.js", "toolbar.js", "tabs.js", "watchlist.js", "boot.js")
JS_SOURCES = {name: _web_file(f"static/js/{name}") for name in JS_FILES}
APP_JS = "".join(JS_SOURCES.values())   # the whole script (fingerprint, Floorplan checks)

# Chart library (TradingView lightweight-charts): a local copy, so charts draw
# offline. Kept as raw bytes: the page checks its sha384 (index.html integrity=).
CHART_LIB = "lightweight-charts-4.1.3.standalone.production.js"
with open(os.path.join(WEB_DIR, "static", "vendor", CHART_LIB), "rb") as _f:
    CHART_LIB_BYTES = _f.read()


# =============================================================================
# Flask backend
# =============================================================================
# static_folder=None: every file is served by the routes below (from memory, no-store).
class JSONProvider(DefaultJSONProvider):
    """Flask's JSON (Python's json module), compact, in the order replies were
    built, with NaN / Infinity sent as null: bare NaN isn't JSON, and the
    page's parser would reject the whole reply over one bad number."""

    sort_keys = False
    compact = True

    def dumps(self, obj, **kwargs):
        kwargs["allow_nan"] = False
        try:
            return super().dumps(obj, **kwargs)
        except ValueError:
            return super().dumps(finite(obj), **kwargs)


app = Flask(__name__, static_folder=None)
app.json = JSONProvider(app)


# ---- request guard: only this app's own pages may drive the backend --------
# The server listens on 127.0.0.1, but any website open in a normal browser can
# still send requests to 127.0.0.1:<port>. Three checks stop that:
#   * Host must be 127.0.0.1 / localhost (blocks DNS rebinding, where an
#     attacker's domain is pointed at 127.0.0.1).
#   * A POST must be Content-Type: application/json. A browser only sends that
#     cross-site after a CORS preflight, which this server never approves, so
#     a foreign page can't send "simple" text/plain or form posts.
#   * A POST that carries an Origin header must come from this server itself.
_LOCAL_HOSTNAMES = ("127.0.0.1", "localhost")
_SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def _body() -> dict:
    """The request's JSON object; {} for a missing / malformed body or one that
    isn't an object (a list, a number...)."""
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


def _text(msg: str, status: int) -> Response:
    """Plain text, so nothing in it (Zerodha's message, the URL) runs as HTML."""
    return Response(msg, status=status, mimetype="text/plain")


@app.errorhandler(Exception)
def _unhandled(e: Exception):
    """Errors a route didn't handle. The page's api() expects JSON with an
    `error` message, so /api/ and /x/ answer that (not Flask's HTML page);
    unexpected ones are logged with their traceback, once per request."""
    is_data = request.path.startswith(("/api/", "/x/"))
    if isinstance(e, HTTPException):                 # 404, 405, bad request...
        if not is_data:
            return e
        return jsonify({"error": e.description or e.name}), e.code
    log.exception("%s %s failed", request.method, request.path)
    msg = f"Internal error ({type(e).__name__}): {e}"
    return (jsonify({"error": msg}), 500) if is_data else _text(msg, 500)


def _str(body: dict, key: str) -> str:
    """body[key] if it is text, else "" (a number or list where text belongs)."""
    v = body.get(key)
    return v if isinstance(v, str) else ""


@app.before_request
def _guard_request():
    hostname = (request.host or "").rsplit(":", 1)[0]
    if hostname not in _LOCAL_HOSTNAMES:
        log.warning("blocked request with Host %r: %s %s", request.host, request.method, request.path)
        return jsonify({"error": "forbidden host"}), 403
    if request.method in _SAFE_METHODS:
        return None
    if request.mimetype != "application/json":
        log.warning("blocked non-JSON %s %s (%s)", request.method, request.path, request.mimetype or "no type")
        return jsonify({"error": "Content-Type must be application/json"}), 415
    origin = request.headers.get("Origin")
    if origin is not None and origin != f"{request.scheme}://{request.host}":
        log.warning("blocked cross-origin %s %s from %r", request.method, request.path, origin)
        return jsonify({"error": "cross-origin request refused"}), 403
    return None


# ---- page ---------------------------------------------------------------
class Frontend(TypedDict):
    page: bytes
    css: bytes
    brk: bytes
    js: dict[str, bytes]


@functools.cache
def _frontend() -> Frontend:
    """The page, script and stylesheet as bytes, built once (read from
    app/templates/ and app/static/ at startup). The page links the other two with a ?v= fingerprint: WebView2
    keeps a disk cache across runs, so without it an edit to APP_JS/STYLE_CSS
    could stay invisible even after restarting the app."""
    v = hashlib.md5((APP_JS + STYLE_CSS).encode("utf-8")).hexdigest()[:8]
    page = re.sub(r'"(/static/(?:js/[\w.-]+\.js|style\.css))"', rf'"\1?v={v}"', INDEX_HTML)
    return Frontend(page=page.encode(), css=STYLE_CSS.encode(), brk=BRK_HTML.encode(),
                    js={name: text.encode() for name, text in JS_SOURCES.items()})


@app.get("/")
def index():
    return app.response_class(_frontend()["page"], mimetype="text/html")


# page (1-4, 6), "stock:SYMBOL" or "brk" -> its open pywebview window
_popouts: dict[object, Any] = {}       # values: webview.Window


# ---- windows that must not stay blank ------------------------------------
# Antivirus / ad-blocking programs that look inside web traffic also look at
# this app's own pages on 127.0.0.1, and drop some. localpages.py keeps them off
# the network; this is the safety net under it. A window whose page
# hasn't fully started after a few seconds is therefore loaded again. "Started"
# is what the page does last: it opens its live stream (the Brokerage window:
# asks for its data), naming the window.
PAGE_WAITS = (3, 4, 6, 9, 13, 20)      # seconds before each new try
_page_up: dict[str, threading.Event] = {}


def expect_page(client: str) -> threading.Event:
    """Call before the window opens, so its page can't be missed."""
    up = _page_up[client] = threading.Event()
    return up


def _page_started(client: str) -> None:
    up = _page_up.pop(client, None)
    if up is not None:
        up.set()


def keep_loading(win, url: str, up: threading.Event) -> None:
    """In the background: load `url` again until its page has started."""
    def work():
        try:
            for wait in PAGE_WAITS:
                if up.wait(wait) or win.events.closed.is_set():
                    return
                log.warning("a window's page did not load within %s s: loading it again", wait)
                win.load_url(url)
        except Exception as e:             # the window was closed at that moment
            warn_throttled("page:reload", f"could not load a window again: {e!r}")
    threading.Thread(target=work, name="page-watch", daemon=True).start()


def _native_window(key, title: str, url: str, size: tuple, min_size: tuple, client: str):
    """Open `url` in its own native window, or bring the open one forward.
    Outside pywebview (a plain browser) answers ok=False, and the page falls
    back to window.open."""
    try:
        import webview
    except ImportError:
        return jsonify({"ok": False})
    if not webview.windows:
        return jsonify({"ok": False})
    win = _popouts.get(key)
    if win is not None:            # already open: bring it forward instead
        try:
            win.restore()
            win.show()
        except Exception as e:
            warn_throttled("popout:restore", f"could not bring the {title!r} window forward: {e!r}")
        return jsonify({"ok": True})
    up = expect_page(client)
    win = webview.create_window(title, url, width=size[0], height=size[1], min_size=min_size)
    if win is None:                # pywebview couldn't make it: the page falls back to window.open
        _page_up.pop(client, None)
        return jsonify({"ok": False})
    keep_loading(win, url, up)
    _popouts[key] = win
    win.events.closed += lambda: _popouts.pop(key, None)
    return jsonify({"ok": True})


@app.post("/api/popout")
def api_popout():
    """Open one tab's page (the main window keeps it too), or one stock's
    1m/5m/15m/1D charts, in its own native window. Outside pywebview (plain
    browser) answers ok=False and the frontend falls back to window.open."""
    body = _body()
    stock = _str(body, "stock").strip()
    page = body.get("page")
    if stock:
        if len(stock) > 40:
            return jsonify({"ok": False, "error": "bad symbol"}), 400
        key = "stock:" + stock
        query = urlencode({"stock": stock, "name": str(body.get("name") or ""),
                           "ind": str(body.get("ind") or "")})
        title = stock
    elif page in (1, 2, 3, 4, 6):
        key = page
        query = f"popout={page}"
        title = str(body.get("title") or f"Page {page}")
    else:
        return jsonify({"ok": False, "error": "bad page"}), 400
    client = f"popout-{secrets.token_hex(4)}"        # names the window (core.js: CLIENT_ID)
    return _native_window(key, f"Kite — {title}", f"{request.host_url}?{query}&w={client}",
                          (1200, 800), (700, 500), client)


def _no_store(resp):
    """The frontend files are read once at startup, so an edit only reaches the
    WebView (after a restart) if it never serves a cached copy."""
    resp.headers["Cache-Control"] = "no-store, must-revalidate"
    return resp


@app.get(f"/static/vendor/{CHART_LIB}")
def static_chart_lib():
    return _no_store(app.response_class(CHART_LIB_BYTES, mimetype="application/javascript"))


@app.get("/static/style.css")
def static_css():
    return _no_store(app.response_class(_frontend()["css"], mimetype="text/css"))


def _static_js(name: str):
    def view():
        return _no_store(app.response_class(_frontend()["js"][name], mimetype="application/javascript"))
    return view


# One route per script file (no <name> pattern, so the Floorplan lists each).
for _name in JS_FILES:
    app.add_url_rule(f"/static/js/{_name}", f"static_js_{_name}", _static_js(_name))


# ---- clock --------------------------------------------------------------
@app.get("/api/time")
def api_time():
    """IST reference clock. The frontend syncs to this instead of trusting the
    device's own clock, so candle roll-over and the 09:15-15:30 session gate stay
    on Indian market time even if the PC (or the phone) is set to another zone or
    has drifted."""
    now = datetime.now(IST)
    return jsonify({
        "epoch": time.time(),                          # true epoch, TZ-independent
        "ist": now.strftime("%Y-%m-%d %H:%M:%S"),      # IST wall clock, for display
        "date": now.date().isoformat(),
    })


# ---- memory -------------------------------------------------------------
@app.get("/api/mem")
def api_mem():
    """Live RAM use of the app (Python + WebView2 helper processes) and of
    the system, for the top-bar meter. One process snapshot in Rust (private
    working set per process, as in Task Manager)."""
    return jsonify(kitecore.mem_report(os.getpid()))


# ---- auth ---------------------------------------------------------------
@app.get("/api/status")
def api_status():
    return jsonify(service.status())


@app.post("/api/keys")
def api_keys():
    body = _body()
    api_key = _str(body, "api_key").strip()
    api_secret = _str(body, "api_secret").strip()
    user_id = _str(body, "user_id").strip()
    password = _str(body, "password")            # keep as typed (may contain spaces)
    cur = load()["kite"]
    if not api_key:
        return jsonify({"error": "api_key required"}), 400
    # Secret is optional if one is already saved (lets you keep it without retyping).
    if not api_secret and not cur["api_secret"]:
        return jsonify({"error": "api_secret required"}), 400
    # Optional: an encrypted copy of the login that travels with the folder.
    passphrase = _str(body, "passphrase")
    if passphrase and len(passphrase) < transfer.MIN_PASSPHRASE:
        return jsonify({"error": f"The passphrase needs at least {transfer.MIN_PASSPHRASE} characters"}), 400
    transfer_key = transfer.new_key(passphrase) if passphrase else ""

    changed = (api_key != cur["api_key"]) or (api_secret and api_secret != cur["api_secret"])

    def _mut(c):
        c["kite"]["api_key"] = api_key
        if api_secret:
            c["kite"]["api_secret"] = api_secret
        # User ID / password are remembered for one-click login. Blank => keep
        # whatever is already stored (so you needn't retype the password).
        if user_id:
            c["kite"]["user_id"] = user_id
        if password:
            c["kite"]["password"] = password
        if changed:                       # only a real key change invalidates the token
            c["kite"]["access_token"] = ""
        if transfer_key:
            c["kite"]["transfer_key"] = transfer_key
    saved = update(_mut)["kite"]
    # Keep an existing copy in step with a changed key or password too.
    if transfer_key or (saved["transfer_key"] and transfer.exists()):
        transfer.save(saved)
    return jsonify({"ok": True})


@app.post("/api/keys/restore")
def api_keys_restore():
    """New PC: unlock the login copy that came with the folder."""
    try:
        transfer.restore(_str(_body(), "passphrase"))
    except KiteError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(service.status())


@app.post("/api/login/start")
def api_login_start():
    """Login clicked: send User ID + password now so the app code reaches the phone."""
    try:
        twofa_type = service.start_login()
    except KiteError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"twofa_type": twofa_type})


@app.post("/api/login")
def api_login():
    try:
        service.auto_login(_str(_body(), "twofa"))
    except KiteError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(service.status())


@app.post("/api/logout")
def api_logout():
    service.logout()
    return jsonify(service.status())


@app.get("/login/browser")
def login_browser():
    """Log in through Zerodha's own website (link in the API keys box), e.g.
    when the Login button's 2FA flow fails. Zerodha sends the browser back to
    /callback with the one-time state made here."""
    try:
        return redirect(service.browser_login_url())
    except KiteError as e:
        return _text(f"Login failed: {e}", 400)


@app.get("/callback")
def callback():
    request_token = request.args.get("request_token", "")
    if not request_token:
        return _text("Missing request_token", 400)
    if request.args.get("status", "success") != "success":
        return _text("Zerodha reported the login as not successful.", 400)
    try:
        service.complete_login(request_token, request.args.get("state", ""))
    except KiteError as e:
        warn_throttled("callback", f"/callback refused: {e}")
        return _text(f"Login failed: {e}", 400)
    # Bounce straight back to the app (same tab), and see that it gets there.
    windows = getattr(sys.modules.get("webview"), "windows", None)
    if windows:
        keep_loading(windows[0], request.host_url, expect_page("main"))
    return (
        "<html><head><meta http-equiv='refresh' content='0; url=/'></head>"
        "<body style='font-family:sans-serif;background:#0b0e11;color:#eee'>"
        "<script>location.replace('/')</script>Logged in, returning…</body></html>"
    )


# ---- config -------------------------------------------------------------
@app.get("/api/config")
def api_get_config():
    cfg = load()
    # Never leak the login secrets to the browser (the page needs none of them).
    hidden = set(SECRET_FIELDS)
    safe = {**cfg, "kite": {k: v for k, v in cfg["kite"].items() if k not in hidden}}
    safe["kite"]["has_secret"] = bool(cfg["kite"]["api_secret"])
    safe["kite"]["has_password"] = bool(cfg["kite"].get("password"))
    safe["kite"]["has_transfer"] = transfer.exists()
    return jsonify(safe)


@app.post("/api/config")
def api_patch_config():
    patch = _body()

    def _mut(c):
        if isinstance(patch.get("nse"), dict):
            c["nse"].update({k: v for k, v in patch["nse"].items()
                             if k in c["nse"] and _same_kind(v, c["nse"][k])})
        for key in CHART_KEYS:
            if isinstance(patch.get(key), list):
                for i, ch in enumerate(patch[key]):
                    if 0 <= i < len(c[key]) and isinstance(ch, dict):
                        c[key][i] = _merge_chart(c[key][i], ch)
        if "active_page" in patch and patch["active_page"] in PAGES:
            c["active_page"] = patch["active_page"]
        if patch.get("default_tf") in INTERVAL_PLAN:
            c["default_tf"] = patch["default_tf"]
        if "hidden_tabs" in patch:
            c["hidden_tabs"] = _clean_hidden(patch["hidden_tabs"])
        if isinstance(patch.get("plan_hidden"), bool):
            c["plan_hidden"] = patch["plan_hidden"]
        if "watchlist" in patch:
            c["watchlist"] = _clean_watchlist(patch["watchlist"])
        if isinstance(patch.get("watchlist_chart"), dict):
            c["watchlist_chart"] = _merge_chart(c["watchlist_chart"], patch["watchlist_chart"])
    update(_mut)
    return jsonify({"ok": True})


def _same_kind(new, old) -> bool:
    """A toolbar setting keeps its kind: a number stays a number (int or
    float), a switch true/false, text text. Anything else is ignored."""
    if isinstance(old, bool) or isinstance(new, bool):
        return isinstance(old, bool) and isinstance(new, bool)
    if isinstance(old, (int, float)):
        return isinstance(new, (int, float))
    return isinstance(new, type(old))


def _merge_chart(base: dict, patch: dict) -> dict:
    out = dict(base)
    for k, v in patch.items():
        if k == "indicators" and isinstance(v, dict):
            merged = dict(base.get("indicators", {}))
            for ind, val in v.items():
                if not isinstance(val, dict):
                    continue
                cur = dict(merged.get(ind, {}))
                cur.update(val)
                merged[ind] = cur
            out["indicators"] = merged
        else:
            out[k] = v
    return out


# ---- data ---------------------------------------------------------------
# Rank this many candidates per list, so stocks with no leverage (or that fail
# the leverage filter) can be replaced by the next ones down.
LEV_CANDIDATES = 15


def _lev_filter(lists: dict[str, list[dict]], nse: dict, limit: int = 4) -> dict[str, list[dict]]:
    """Per list, keep the first `limit` rows that have an MIS leverage (and,
    with the leverage filter on, pass it). One leverage lookup covers every
    list. A stock with no leverage — MIS not allowed, or not logged in so it
    can't be fetched — is never shown."""
    symbols = list(dict.fromkeys(r["symbol"] for rows in lists.values() for r in rows))
    try:
        levs = service.leverage_many(symbols) if symbols else {}
    except KiteError:
        return {k: [] for k in lists}
    return {k: kitecore.lev_filter(rows, levs, nse, limit) for k, rows in lists.items()}


LIST_NAMES = ("top_gainers", "top_losers", "active_gainers", "active_losers")


@app.get("/api/lists")
def api_lists():
    """Kite's own lists for pages 1/6 (top gainers / losers) and 3/4 (most
    active gainers / losers), from one quote sweep. ?want=top_gainers,... picks
    which lists get the (leverage-checked) stocks; the others come back empty,
    so a hidden tab costs no leverage lookups."""
    nse = load()["nse"]
    want = [w for w in request.args.get("want", ",".join(LIST_NAMES)).split(",") if w in LIST_NAMES]
    try:
        data = service.lists(nse, limit=LEV_CANDIDATES)
    except SessionExpired as e:
        return jsonify({"error": str(e), "code": "session_expired"}), 401
    except (RuntimeError, KiteError) as e:
        return jsonify({"error": str(e)}), 502
    out: dict[str, list[dict]] = {k: [] for k in LIST_NAMES}
    out |= _lev_filter({k: data[k] for k in want}, nse)
    return jsonify({**out, "session": data["session"], "breadth": data["breadth"],
                    "universe": data["universe"], "source": "kite"})


def _by_symbols(key: str, fetch, shape=lambda symbols, data: data):
    """Body of the ?symbols=A,B,C routes: {key: fetch(symbols)}, or 400 + error."""
    symbols = [s for s in request.args.get("symbols", "").strip().split(",") if s]
    if not symbols:
        return jsonify({key: {}})
    try:
        data = fetch(symbols)
    except KiteError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({key: shape(symbols, data)})


@app.get("/api/ltp")
def api_ltp():
    return _by_symbols("ltp", service.ltp)


@app.get("/api/circuits")
def api_circuits():
    return _by_symbols("circuits", service.circuits_many)


@app.get("/api/quotes")
def api_quotes():
    return _by_symbols("quotes", service.quotes_many)


@app.get("/api/leverage")
def api_leverage():
    # null for a symbol Zerodha gave no leverage for, so the page can tell
    # "none" (hide it under the filter) from "not fetched yet".
    return _by_symbols("leverage", service.leverage_many,
                       lambda symbols, data: {s: data.get(s) for s in symbols})


@app.get("/api/ranks")
def api_ranks():
    # [rank, companies] by market cap (NSE's list); null for a symbol without one.
    return _by_symbols("ranks", market_cap.ranks)


@app.post("/api/subscribe")
def api_subscribe():
    """Tell the live websocket which symbols are currently on screen."""
    body = _body()
    raw = body.get("symbols")
    symbols = [s for s in raw if isinstance(s, str) and s] if isinstance(raw, list) else []
    ticker_hub.set_symbols(symbols, _str(body, "client") or "main")
    return jsonify({"ok": True, "count": len(symbols)})


@app.get("/api/stream")
def api_stream():
    """Server-Sent Events: pushes live LTP ticks from KiteTicker to the browser."""
    q = ticker_hub.add_client()
    client = request.args.get("client", "")
    _page_started(client)

    def gen():
        try:
            # Open the stream immediately so EventSource fires `onopen`.
            yield "retry: 3000\n\n"
            while True:
                try:
                    msg = q.get(timeout=15)
                except queue.Empty:
                    yield ": ping\n\n"          # heartbeat keeps the connection warm
                    continue
                yield msg
        finally:
            ticker_hub.remove_client(q)
            # A closed popout's stream ends here (within one 15s heartbeat).
            if client.startswith("popout"):
                ticker_hub.drop_client(client)

    resp = Response(stream_with_context(gen()), mimetype="text/event-stream")
    resp.headers["Cache-Control"] = "no-cache"
    resp.headers["X-Accel-Buffering"] = "no"   # disable any proxy buffering
    resp.headers["Connection"] = "keep-alive"
    return resp


@app.get("/api/search")
def api_search():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"results": []})
    try:
        results = service.search_symbols(q, limit=12)
    except KiteError as e:
        # Not logged in yet (instruments need a session) — no suggestions, but
        # don't error the box; the frontend just shows nothing.
        return jsonify({"results": [], "error": str(e)})
    return jsonify({"results": results})


@app.get("/api/candles")
def api_candles():
    symbol = request.args.get("symbol", "").strip()
    interval = request.args.get("interval", "5minute").strip()
    if not symbol:
        return jsonify({"error": "symbol required"}), 400
    try:
        token = service.token_for(symbol)
        since = request.args.get("since", type=int)
        data, fetched_at = service.candles(symbol, interval, recent=request.args.get("recent") == "1",
                               since=since, urgent=request.args.get("urgent", "1") != "0")
        circuits = service.circuits(symbol)
    except SessionExpired as e:
        warn_throttled("candles:session", f"candles {symbol} {interval}: {e}")
        return jsonify({"error": str(e), "code": "session_expired"}), 401
    except KiteError as e:
        # One line per distinct reason per minute, not one per chart per poll.
        warn_throttled(f"candles:{e}", f"candles {symbol} {interval}: {e}")
        return jsonify({"error": str(e)}), 400
    # The candle array is already JSON (built in Rust): splice it in rather
    # than turning it into Python objects and serialising them again.
    head = app.json.dumps({
        "symbol": symbol, "interval": interval,
        "instrument_token": token, "last_close": data.last_close,
        "circuits": circuits, "fetched_at": fetched_at,
    }).encode()
    body = b"".join((head[:-1], b',"candles":', data.json.encode(), b"}"))
    return app.response_class(body, mimetype="application/json")


# ---- day P&L after Zerodha charges ------------------------------------------
# Computed in Rust (kitecore/src/brokerage.rs, which holds the Zerodha rate
# card): today's trades per stock -> gross P&L, charges breakdown, net P&L.
brokerage_report = kitecore.brokerage_report


# Request log (data/kitechart.log): only what's worth reading. Every chart polls
# every 30 s, so logging each successful request wrote ~2 MB of identical lines
# a day. Kept: every failed request (4xx/5xx) and the login/logout steps.
# Brokerage report requests are never logged: the report lives only in the
# window showing it.
_LOG_ALWAYS = ("/api/login", "/api/logout", "/api/keys", "/callback")
_STATUS_RE = re.compile(r'" (\d{3}) ')
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")   # werkzeug colours error lines for a terminal


class _QuietBrk(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        msg = _ANSI_RE.sub("", record.getMessage())
        record.msg, record.args = msg, ()   # the log is a file: plain text
        if "/x/brk" in msg:
            return False
        m = _STATUS_RE.search(msg)
        if not m:                       # not a request line (startup banner etc.)
            return True
        return m.group(1)[0] in "45" or any(p in msg for p in _LOG_ALWAYS)


logging.getLogger("werkzeug").addFilter(_QuietBrk())


@app.get("/x/brk")
def brk_page():
    return _no_store(app.response_class(_frontend()["brk"], mimetype="text/html"))


@app.get("/x/brk/data")
def brk_data():
    _page_started("brk")
    try:
        resp = jsonify(brokerage_report(service.trades_today()))
    except KiteError as e:
        resp = jsonify({"error": str(e)})
        resp.status_code = 400
    return _no_store(resp)


@app.post("/x/brk/open")
def brk_open():
    """Open the report in its own native window; ok=False outside pywebview."""
    return _native_window("brk", "Zerodha Brokerage", f"{request.host_url}x/brk",
                          (1000, 640), (700, 400), "brk")
