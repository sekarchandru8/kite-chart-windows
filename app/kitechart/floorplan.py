"""Floorplan tab: a live map of the whole project, green = working, red = broken."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import sys
import threading
import time
from datetime import date, datetime

import kitecore  # Rust core (./kitecore): built by packaging/build.ps1
from . import store, winapp
from .store import APP_DIR, APP_ROOT, DATA_DIR, FROZEN, IST, SOURCE_ROOT, _port, _web_file
from .kite import log, service
from .ticker import ticker_hub
from .web import APP_JS, BRK_HTML, CHART_LIB, CHART_LIB_BYTES, JS_FILES, INDEX_HTML, _no_store, app


# ---- Floorplan tab: what is connected to what ----------------------------------
# The first tab draws the whole project as a floorplan: one room per layer
# (start-up, Python, data folder, front end, REST API, back end, Rust core, internet),
# one line per connection; green = working, red = broken, grey = not used.
# The checks run inside this app, so they read the live state directly (the
# Kite session, the tick websocket, the routes Flask serves, the loaded Rust
# module). Only the three outside hosts are probed: a plain TCP connect each, in
# parallel, so the whole check takes at most one timeout. Nothing is sent.
FP_OK, FP_FAIL, FP_IDLE = "ok", "fail", "idle"
FP_HOSTS = ("api.kite.trade", "ws.kite.trade", "kite.zerodha.com", "nsearchives.nseindia.com")
FP_ICON = os.path.join(APP_DIR if FROZEN else os.path.join(APP_ROOT, "packaging"), "icon.ico")
FP_BUILD = os.path.join(APP_DIR, "build.json")          # written by packaging/build.ps1
FP_RUST_SRC = os.path.join(SOURCE_ROOT, "kitecore", "src")
FP_LOG = os.path.join(DATA_DIR, "kitechart.log")
FP_RUST_ORDER = ("kitelists", "candles", "instruments", "leverage", "ticks", "brokerage", "procmem", "pyfloat")
_FP_WORD: dict[str | None, str] = {FP_OK: "WORKING", FP_FAIL: "BROKEN", FP_IDLE: "NOT USED"}
_FP_COLOR: dict[str | None, str] = {FP_OK: "#1f9d55", FP_FAIL: "#d64545", FP_IDLE: "#9aa3ad"}
_FP_FILL: dict[str | None, str] = {FP_OK: "#eaf7ef", FP_FAIL: "#fdecec", FP_IDLE: "#f1f3f5", None: "#ffffff"}
_floorplan_lock = threading.Lock()


def _fp_py_files() -> list[str]:
    """The app's Python sources: app/kitedesktop.py and app/kitechart/*.py."""
    pkg = os.path.join(SOURCE_ROOT, "app", "kitechart")
    return [os.path.join(os.path.dirname(pkg), "kitedesktop.py")] + sorted(
        os.path.join(pkg, f) for f in os.listdir(pkg) if f.endswith(".py"))


def _fp_read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def _fp_tcp(host: str, port: int = 443, timeout: float = 3.0) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"{host}:{port} reachable"
    except socket.gaierror:
        return False, f"cannot resolve {host} (no internet / DNS?)"
    except OSError as e:
        return False, f"{host}:{port} unreachable ({e.strerror or e})"


class _FloorplanFacts:
    """Everything the checks look at, gathered once per Floorplan request."""

    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor
        from importlib import metadata, util
        with ThreadPoolExecutor(len(FP_HOSTS)) as ex:
            self.hosts = dict(zip(FP_HOSTS, ex.map(_fp_tcp, FP_HOSTS)))
        self.py_files = _fp_py_files()
        self.src = "".join(_fp_read(p) for p in self.py_files)
        self.port = _port()
        # config.json: is the file itself sound? (load() quietly falls back to defaults)
        self.cfg_err, self.cfg_sections = "", 0
        try:
            with open(store.CONFIG_PATH, "rb") as f:
                raw = json.loads(f.read())
            if isinstance(raw, dict):
                self.cfg_sections = len(raw)
            else:
                self.cfg_err = "config.json is not a JSON object"
        except FileNotFoundError:
            self.cfg_err = "config.json missing (created on first run)"
        except (OSError, ValueError) as e:
            self.cfg_err = f"config.json is not valid JSON: {e}"
        self.status = service.status()
        self.ticks = ticker_hub.health()
        # what Flask serves vs. what the pages call
        self.routes: dict[str, set] = {}
        for r in app.url_map.iter_rules():
            if "<" not in r.rule:
                self.routes.setdefault(r.rule, set()).update((r.methods or set()) - {"HEAD", "OPTIONS"})
        ui = INDEX_HTML + APP_JS + BRK_HTML
        self.calls = set(re.findall(r'[`"\'](/(?:api|x)/[A-Za-z0-9_/]+)', ui))
        m = re.search(r'src="/static/vendor/([^"?]+)"\s+integrity="([^"]+)"', INDEX_HTML)
        self.chartlib, self.chartlib_sri = (m.group(1), m.group(2)) if m else ("", "")
        self.chartlib_hash = "sha384-" + base64.b64encode(hashlib.sha384(CHART_LIB_BYTES).digest()).decode()
        v = re.search(rb"Lightweight Charts\S* v([\d.]+)", CHART_LIB_BYTES[:400])
        self.chartlib_version = v.group(1).decode() if v else "?"
        self.chart_calls = "LightweightCharts.createChart" in APP_JS
        self.js_tags = re.findall(r'<script src="(/static/js/[^"?]+)', INDEX_HTML)
        # Python libraries
        self.libs: dict[str, tuple[str, str]] = {}
        for key in ("flask", "kiteconnect", "requests", "twisted"):
            try:
                self.libs[key] = (FP_OK, f"{key} {metadata.version(key)} loaded")
            except metadata.PackageNotFoundError:
                self.libs[key] = (FP_OK, f"{key} loaded")
        wv = sys.modules.get("webview")
        self.windows = len(getattr(wv, "windows", []) or [])
        if wv:
            self.libs["pywebview"] = (FP_OK, f"pywebview loaded, {self.windows} window(s) open")
        elif util.find_spec("webview"):
            self.libs["pywebview"] = (FP_OK, "pywebview installed (no window in this run)")
        else:
            self.libs["pywebview"] = (FP_FAIL, "pywebview missing — run packaging/build.ps1")
        edge = winapp.webview2_version()
        self.libs["webview2"] = ((FP_OK, f"Microsoft Edge WebView2 {edge} (draws this window)") if edge else
                                 (FP_FAIL, "Microsoft Edge WebView2 missing — the window can't open"))
        # Rust core: sources vs. the module actually loaded
        lib_rs = _fp_read(os.path.join(FP_RUST_SRC, "lib.rs"))
        self.rs_mods = re.findall(r"^mod (\w+);", lib_rs, re.M)
        self.rs_exports: dict[str, list[str]] = {}
        for mod, name in (re.findall(r"wrap_pyfunction!\((\w+)::(\w+)", lib_rs)
                          + re.findall(r"add_class::<(\w+)::(\w+)>", lib_rs)):
            self.rs_exports.setdefault(mod, []).append(name)
        files = ({f[:-3] for f in os.listdir(FP_RUST_SRC) if f.endswith(".rs")} - {"lib"}
                 if os.path.isdir(FP_RUST_SRC) else set())
        self.rs_files = [m for m in FP_RUST_ORDER if m in files] + sorted(files - set(FP_RUST_ORDER))
        self.kc_names = {n for n in dir(kitecore) if not n.startswith("_")}
        kc_dir = os.path.dirname(kitecore.__file__)
        so = [os.path.join(kc_dir, f) for f in os.listdir(kc_dir) if f.endswith(".pyd")]
        self.kc_built = max(map(os.path.getmtime, so)) if so else 0.0
        self.py_uses = {n for n in re.findall(r"\bkitecore\.(\w+)", self.src) if not n.startswith("_")}

    def session(self) -> tuple[str, str]:
        if self.status.get("logged_in"):
            left = (self.status.get("session_expires_at", 0) - time.time()) / 3600
            return FP_OK, f"logged in — {left:.1f} h left (8 h, or until 06:00 IST)"
        if not self.status.get("has_keys"):
            return FP_FAIL, "Kite API key / secret not saved — click API keys"
        return FP_FAIL, "not logged in — click Login"

    def host(self, h: str) -> tuple[bool, str]:
        return self.hosts[h]


# ---- the checks: each takes the facts and returns (status, detail) ----------
def _fp_exe(F):
    if FROZEN:
        return FP_OK, f"{sys.executable} is running"
    return FP_OK, f"running from the source with {sys.executable}"


def _fp_icon(F):
    return (FP_OK, FP_ICON) if os.path.isfile(FP_ICON) else (FP_FAIL, f"{FP_ICON} is missing")


def _fp_build(F):
    if not FROZEN:
        return FP_IDLE, "not a built app: running from the source"
    try:
        b = json.loads(_fp_read(FP_BUILD))
        return FP_OK, f"built {b['built']} with Python {b['python']} and {b['rust']}"
    except (ValueError, KeyError, TypeError):
        return FP_FAIL, "build.json is missing or damaged — build the app again (packaging/build.ps1)"


def _fp_python(F):
    where = "built into the app" if FROZEN else sys.executable
    return FP_OK, f"Python {sys.version.split()[0]}, {where}"


def _fp_app(F):
    return FP_OK, (f"app/kitedesktop.py + kitechart/ running (pid {os.getpid()}, "
                   f"{F.src.count(chr(10))} lines in {len(F.py_files)} files)")


def _fp_log(F):
    ok = os.access(FP_LOG if os.path.exists(FP_LOG) else store.DATA_DIR, os.W_OK)
    return (FP_OK, f"{FP_LOG} is writable") if ok else (FP_FAIL, f"cannot write {FP_LOG}")


def _fp_lib(key):
    return lambda F: F.libs[key]


def _fp_all_libs(F):
    bad = [k for k, (st, _) in F.libs.items() if st != FP_OK]
    return (FP_FAIL, "missing: " + ", ".join(bad)) if bad else (FP_OK, "every Python library loads")


def _fp_config(F):
    if F.cfg_err:
        return FP_FAIL, F.cfg_err
    if not os.access(store.CONFIG_PATH, os.W_OK):
        return FP_FAIL, "config.json is read-only — settings can't be saved"
    return FP_OK, (f"config.json valid JSON, writable ({F.cfg_sections} sections); "
                   f"login secrets in {store.secrets_where()}")


def _fp_session(F):
    return F.session()


def _fp_server(F):
    return FP_OK, f"serving on 127.0.0.1:{F.port} — this page came from it"


def _fp_ui_server(F):
    return FP_OK, f"{len(F.routes)} routes served; {F.windows} app window(s) open"


def _fp_routes_all(F):
    missing = sorted(F.calls - F.routes.keys())
    if missing:
        return FP_FAIL, "the page calls routes the server doesn't have: " + ", ".join(missing)
    return FP_OK, f"all {len(F.calls)} routes the page calls are served"


_FP_ROUTE_USERS = {"/callback": "Zerodha redirects here after a website login (one-time state checked)",
                   "/login/browser": "the API keys box's \"log in on Zerodha's website\" link",
                   "/x/floorplan": "loaded by the Floorplan tab",
                   "/x/brk": "the Zerodha Brokerage window",
                   "/static/style.css": "the page's stylesheet",
                   f"/static/vendor/{CHART_LIB}": "the chart library (local copy), loaded by the page"}

# The page's script files share one box on the plan (there are a dozen).
FP_JS_CHIP = "/static/js/"


def _fp_scripts(F):
    want = [f"{FP_JS_CHIP}{n}" for n in JS_FILES]
    unserved = [p for p in want if p not in F.routes]
    if unserved:
        return FP_FAIL, f"script files not served: {', '.join(unserved)}"
    if F.js_tags != want:
        unloaded = [p for p in want if p not in F.js_tags]
        return FP_FAIL, (f"index.html doesn't load {', '.join(unloaded)}" if unloaded else
                         "index.html loads the script files in a different order than web.JS_FILES")
    return FP_OK, f"{len(want)} script files, all served and loaded in order: {', '.join(want)}"


def _fp_route(path):
    def f(F):
        methods = "/".join(sorted(F.routes.get(path, ())))
        if path not in F.routes:
            return FP_FAIL, f"the page calls {path} but the server has no such route"
        if path in F.calls or path == "/":
            return FP_OK, f"{methods} {path} — called by the page, served"
        if path in _FP_ROUTE_USERS:
            return FP_OK, f"{methods} {path} — {_FP_ROUTE_USERS[path]}"
        return FP_IDLE, f"{methods} {path} — nothing calls it"
    return f


def _fp_route_exists(path):
    def f(F):
        return (FP_OK, f"route {path} served") if path in F.routes else (FP_FAIL, f"route {path} missing")
    return f


def _fp_sse(F):
    st, d = _fp_route_exists("/api/stream")(F)
    return (st, f"{d}; {F.ticks['listeners']} window(s) listening") if st == FP_OK else (st, d)


def _fp_host(h, what):
    def f(F):
        ok, msg = F.host(h)
        return (FP_OK if ok else FP_FAIL), f"{what}: {msg}"
    return f


def _fp_kite_api(F):
    ok, msg = F.host("api.kite.trade")
    if not ok:
        return FP_FAIL, f"Kite REST API: {msg}"
    st, d = F.session()
    if st != FP_OK:
        return FP_FAIL, f"network OK ({msg}) but {d}"
    return FP_OK, f"{msg}; {d} — quotes, candles, instruments, margins can flow"


def _fp_ticker(F):
    t = F.ticks
    if t["connected"]:
        return FP_OK, f"websocket connected — {t['instruments']} instruments streaming"
    ok, msg = F.host("ws.kite.trade")
    if not ok:
        return FP_FAIL, f"live ticks websocket: {msg}"
    st, d = F.session()
    if st != FP_OK:
        return FP_FAIL, f"network OK but {d} (live ticks need the session)"
    if not t["instruments"]:
        return FP_IDLE, "not started yet — no charts have subscribed"
    return FP_FAIL, f"not connected ({t['instruments']} instruments waiting; KiteTicker retries by itself)"


def _fp_chartlib(F):
    if not F.chartlib:
        return FP_FAIL, "the page has no <script> for the local lightweight-charts copy"
    if F.chartlib != CHART_LIB or f"/static/vendor/{CHART_LIB}" not in F.routes:
        return FP_FAIL, f"the page loads {F.chartlib}, but the server serves {CHART_LIB}"
    if F.chartlib_sri != F.chartlib_hash:
        return FP_FAIL, "app/static/vendor copy doesn't match the page's integrity hash — charts won't draw"
    if not F.chart_calls:
        return FP_FAIL, "script tag present but the page never calls LightweightCharts"
    return FP_OK, (f"lightweight-charts v{F.chartlib_version}, local copy (works offline), integrity "
                   "hash matches; the chart panels use LightweightCharts.createChart")


def _fp_kitecore(F):
    miss = sorted(F.py_uses - F.kc_names)
    if miss:
        return FP_FAIL, "Python calls kitecore functions the build doesn't have: " + ", ".join(miss)
    return FP_OK, f"kitecore {kitecore.__version__} loaded; all {len(F.py_uses)} functions Python uses exist"


RATES_STALE_DAYS = 183   # Zerodha's charges checked more than ~6 months ago: say so


def _fp_brk_rates(F):
    checked = kitecore.brokerage_report([]).get("rates_checked", "")
    try:
        age = (datetime.now(IST).date() - date.fromisoformat(checked)).days
    except ValueError:
        return FP_FAIL, f"brokerage.rs has no valid RATES_CHECKED date ({checked!r})"
    ago = "today" if age <= 0 else f"{age} day{'s' if age != 1 else ''} ago"
    if age > RATES_STALE_DAYS:
        return FP_FAIL, (f"Zerodha rates last checked {checked} ({ago}): compare "
                         "kitecore/src/brokerage.rs with zerodha.com/charges")
    return FP_OK, f"Zerodha rates checked {checked} ({ago})"


def _fp_rust_mod(mod):
    def f(F):
        src = os.path.join(FP_RUST_SRC, f"{mod}.rs")
        if not os.path.isfile(src):
            return FP_FAIL, f"{mod}.rs missing"
        if mod not in F.rs_mods:
            return FP_FAIL, f"{mod}.rs is not declared in lib.rs — it is never compiled"
        # (In the built app the sources are copies: their dates say nothing.)
        if not FROZEN and os.path.getmtime(src) > F.kc_built + 1:
            return FP_FAIL, f"{mod}.rs was edited after the last build — rebuild kitecore"
        ex = F.rs_exports.get(mod, [])
        miss = [e for e in ex if e not in F.kc_names]
        if miss:
            return FP_FAIL, "not in the loaded module: " + ", ".join(miss)
        if not ex:
            return FP_OK, f"{mod}.rs — internal helper used by the other modules"
        unused = [e for e in ex if e not in F.py_uses]
        if len(unused) == len(ex):
            return FP_IDLE, f"exports {', '.join(ex)} — built, but Python never calls them"
        return FP_OK, f"exports {', '.join(ex)} → used by Python" + (f" (unused: {', '.join(unused)})" if unused else "")
    return f


def _fp_inproc(what):
    return lambda F: (FP_OK, f"{what} (same process)")


# ---- the plan: rooms, boxes and hand-routed lines (SVG units) ---------------
FP_ROOMS = [
    ("Start-up", 30, 70, 340, 240),
    ("Python · built into the app", 30, 340, 340, 320),
    ("Storage · AppData\\Local\\Kite Chart", 30, 690, 340, 330),
    ("Front end · WebView window", 410, 70, 660, 200),
    ("REST API · the doors between front end and back end", 410, 295, 660, 185),
    ("Back end · app/kitechart/", 410, 505, 660, 250),
    ("Rust core · kitecore/", 410, 780, 660, 240),
    ("Outside world · internet", 1110, 70, 360, 950),
]
# id -> (x, y, w, h, title, subtitle, check or None)
FP_NODES = {
    "desktop": (50, 115, 145, 56, "Kite Chart.exe", "double-click", _fp_exe),
    "icon": (210, 115, 140, 56, "icon.ico", "app icon", _fp_icon),
    "launcher": (50, 225, 145, 60, "desktop.py", "one copy · window", None),
    "stamp": (210, 225, 140, 60, "Build info", "when / with what", _fp_build),
    "venv": (50, 380, 300, 44, "Python", "runs the app", _fp_python),
    **{f"lib_{k}": (50 + (i % 2) * 155, 450 + (i // 2) * 62, 145, 48, label, "python lib", _fp_lib(k))
       for i, (k, label) in enumerate([("flask", "flask"), ("kiteconnect", "kiteconnect"),
                                       ("requests", "requests"), ("twisted", "twisted (live ticks)"),
                                       ("pywebview", "pywebview"), ("webview2", "Edge WebView2")])},
    "config": (50, 740, 300, 58, "config.json", "settings · keys · charts", _fp_config),
    "session": (50, 830, 300, 58, "Kite login session", "8 h / until 06:00 IST", _fp_session),
    "log": (50, 920, 300, 52, "kitechart.log", "errors · warnings · logins", _fp_log),
    "mainwin": (430, 110, 190, 56, "Main window", "2×2 charts · tabs", None),
    "brkwin": (645, 110, 190, 56, "Brokerage window", "charges + net P&L", None),
    "chartlib": (860, 110, 190, 56, "Chart library", "lightweight-charts · local", _fp_chartlib),
    "popout": (430, 190, 150, 56, "Pop-out windows", "⧉ tabs / stocks", None),
    "sse": (645, 190, 150, 56, "Live stream", "SSE /api/stream", None),
    "flask": (430, 545, 190, 56, "Flask server", "127.0.0.1", _fp_server),
    "service": (645, 545, 190, 56, "KiteService", "quotes · candles · lists", None),
    "ticker": (860, 545, 190, 56, "TickerHub", "websocket → SSE", None),
    "store": (430, 640, 190, 50, "Config store", "load / update", None),
    "brk": (645, 640, 190, 50, "Brokerage report", "today's trades", _fp_brk_rates),
    "kitecore": (430, 820, 620, 44, "kitecore (compiled Rust module)", "", _fp_kitecore),
    "kiteapi": (1130, 300, 320, 56, "api.kite.trade", "Kite Connect REST", None),
    "kitews": (1130, 545, 320, 56, "ws.kite.trade", "live tick websocket", None),
    "zerodha": (1130, 700, 320, 56, "kite.zerodha.com", "login / 2FA", None),
    "nse": (1130, 830, 320, 56, "nsearchives.nseindia.com", "company-size ranks (daily file)",
            _fp_host("nsearchives.nseindia.com", "NSE market-cap list")),
}
# (from, to, label, check, waypoints) — routed along the corridors between rooms
FP_EDGES = [
    ("desktop", "launcher", "runs", _fp_exe, [(122, 171), (122, 225)]),
    ("desktop", "icon", "shows", _fp_icon, [(195, 143), (210, 143)]),
    ("launcher", "stamp", "built", _fp_build, [(195, 255), (210, 255)]),
    ("launcher", "venv", "uses", _fp_python, [(122, 285), (122, 358), (122, 380)]),
    ("launcher", "log", "app output >>", _fp_log, [(50, 270), (16, 270), (16, 946), (50, 946)]),
    ("venv", "lib_requests", "imports", _fp_all_libs, [(200, 424), (200, 448)]),
    ("venv", "flask", "starts app", _fp_app, [(350, 402), (398, 402), (398, 573), (430, 573)]),
    ("popout", "api", "", _fp_route_exists("/api/popout"), [(505, 246), (505, 295)]),
    ("mainwin", "api", "REST calls", _fp_routes_all, [(600, 166), (600, 295)]),
    ("sse", "api", "", _fp_sse, [(720, 246), (720, 295)]),
    ("brkwin", "api", "", _fp_route_exists("/x/brk/data"), [(815, 166), (815, 295)]),
    ("api", "flask", "served by", _fp_ui_server, [(525, 480), (525, 545)]),
    ("mainwin", "chartlib", "draws charts with", _fp_chartlib,
     [(525, 110), (525, 90), (955, 90), (955, 110)]),
    ("flask", "service", "", _fp_inproc("KiteService"), [(620, 573), (645, 573)]),
    ("flask", "ticker", "", lambda F: (FP_OK, f"TickerHub: {F.ticks['listeners']} listener(s), "
                                               f"{F.ticks['instruments']} instruments"),
     [(590, 545), (590, 530), (955, 530), (955, 545)]),
    ("flask", "store", "", _fp_inproc("load() / update()"), [(525, 601), (525, 640)]),
    ("store", "config", "reads / writes", _fp_config, [(430, 655), (388, 655), (388, 769), (350, 769)]),
    ("store", "session", "login token", _fp_session, [(430, 675), (378, 675), (378, 859), (350, 859)]),
    ("service", "kiteapi", "quotes · candles", _fp_kite_api,
     [(700, 545), (700, 518), (1090, 518), (1090, 328), (1130, 328)]),
    ("ticker", "kitews", "live ticks", _fp_ticker, [(1050, 573), (1130, 573)]),
    ("service", "zerodha", "login / 2FA", _fp_host("kite.zerodha.com", "Zerodha login"),
     [(790, 601), (790, 622), (1080, 622), (1080, 728), (1130, 728)]),
    ("service", "kitecore", "Rust calls", _fp_kitecore, [(645, 590), (632, 590), (632, 820)]),
    ("brk", "kitecore", "charges", _fp_rust_mod("brokerage"), [(740, 690), (740, 820)]),
]


def _fp_run(check, F) -> tuple[str, str]:
    try:
        return check(F)
    except Exception as e:  # a broken check shows as red, never breaks the page
        return FP_FAIL, f"check crashed: {e}"


def _fp_fit(text: str, room: float) -> str:
    """text, cut with "…" when it is longer than `room` characters (the whole
    text is in the box's tooltip and in the table)."""
    return text if len(text) <= int(room) else text[:int(room) - 1].rstrip(", ") + "…"


def _floorplan_html() -> str:
    from html import escape as esc
    F = _FloorplanFacts()
    nodes = dict(FP_NODES)
    x, y, w, h, t, _, c = nodes["flask"]
    nodes["flask"] = (x, y, w, h, t, f"127.0.0.1:{F.port}", c)
    for i, m in enumerate(F.rs_files[:8]):
        nodes[f"rs_{m}"] = (430 + (i % 4) * 157, 890 + (i // 4) * 62, 147, 50, f"{m}.rs",
                            ", ".join(F.rs_exports.get(m, [])) or "helper", _fp_rust_mod(m))
    paths = sorted({FP_JS_CHIP if p.startswith(FP_JS_CHIP) else p for p in F.routes.keys() | F.calls},
                   key=lambda p: (p.startswith("/x"), p))[:30]
    step = 28 if len(paths) <= 25 else 24          # a 6th row still fits inside the room
    chips = [(p, 430 + (i % 5) * 124, 330 + (i // 5) * step, 118, step - 6) for i, p in enumerate(paths)]

    node_res = {k: _fp_run(n[6], F) if n[6] else None for k, n in nodes.items()}
    chip_res = [_fp_run(_fp_scripts if c[0] == FP_JS_CHIP else _fp_route(c[0]), F) for c in chips]
    edge_res = [_fp_run(e[3], F) for e in FP_EDGES]
    name = lambda k: "REST API" if k == "api" else nodes[k][4]  # noqa: E731

    svg = ['<svg id="plan" viewBox="0 0 1500 1050" xmlns="http://www.w3.org/2000/svg">', FP_SVG_DEFS,
           '<rect width="1500" height="1050" fill="url(#G)"/>']
    for _, x, y, w, h in FP_ROOMS:
        svg.append(f'<g><rect x="{x}" y="{y}" width="{w}" height="{h}" class="wall"/>'
                   f'<rect x="{x+6}" y="{y+6}" width="{w-12}" height="{h-12}" class="wall2"/></g>')
    for idx, ((a, b, _, _, pts), (st, det)) in enumerate(zip(FP_EDGES, edge_res), 1):
        d = "M" + " L".join(f"{px},{py}" for px, py in pts)
        (x1, y1), (x2, y2) = max(zip(pts, pts[1:]), key=lambda s: abs(s[0][0] - s[1][0]) + abs(s[0][1] - s[1][1]))
        lx, ly = (x1 + x2) / 2, (y1 + y2) / 2       # badge on the longest stretch
        svg.append(f'<g class="edge {st}" data-k="e{idx}"><title>#{idx} {esc(name(a))} → {esc(name(b))}\n'
                   f'{_FP_WORD[st]}: {esc(det)}</title><path d="{d}" class="hit"/>'
                   f'<path d="{d}" class="line" marker-end="url(#a{st})"/>')
        svg.append(f'<g class="x" transform="translate({lx},{ly})"><circle r="9"/><path d="M-4,-4L4,4M4,-4L-4,4"/></g>'
                   if st == FP_FAIL else
                   f'<circle cx="{lx}" cy="{ly}" r="9" class="num"/><text x="{lx}" y="{ly+3.5}" class="numt">{idx}</text>')
        svg.append("</g>")
    ky = nodes["kitecore"][1] + nodes["kitecore"][3]
    for j, m in enumerate(F.rs_files[:8]):             # module -> kitecore stubs, hidden behind the boxes
        x, y = nodes[f"rs_{m}"][:2]
        sx = x + (40 if j < 4 else 105)
        res = node_res[f"rs_{m}"]                       # every Rust module has a check
        svg.append(f'<line x1="{sx}" y1="{y}" x2="{sx}" y2="{ky}" stroke="{_FP_COLOR[res[0] if res else FP_IDLE]}" stroke-width="2.5"/>')
    for k, (x, y, w, h, title, sub, _) in nodes.items():
        r = node_res[k]
        nst = r[0] if r else None                         # None: a plain box without a check
        tip = f"{title}\n{_FP_WORD[nst]}: {r[1]}" if r else f"{title}\n{sub}"
        svg.append(f'<g class="node {nst or "plain"}" data-k="n{k}"><title>{esc(tip)}</title>'
                   f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="{_FP_FILL[nst]}" '
                   f'stroke="{_FP_COLOR.get(nst, "#33475b")}"/>'
                   f'<text x="{x+12}" y="{y+h/2-(4 if sub else -4)}" class="nt">{esc(title)}</text>')
        if sub:
            svg.append(f'<text x="{x+12}" y="{y+h/2+13}" class="ns">{esc(_fp_fit(sub, (w - 22) / 6.0))}</text>')
        if nst:
            svg.append(f'<circle cx="{x+w-12}" cy="{y+12}" r="5" fill="{_FP_COLOR[nst]}"/>')
        svg.append("</g>")
    for (p, x, y, w, h), (st, det) in zip(chips, chip_res):
        svg.append(f'<g class="chip {st}" data-k="c{esc(p)}"><title>{esc(p)}\n{esc(det)}</title>'
                   f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="11" fill="{_FP_FILL[st]}" stroke="{_FP_COLOR[st]}"/>'
                   f'<text x="{x+w/2}" y="{y+h/2+4}" class="ct">{esc(_fp_fit(p, w / 6.7))}</text></g>')
    for title, x, y, _, _ in FP_ROOMS:                  # nameplates on the walls, on top
        t = title.upper()
        svg.append(f'<g class="plate"><rect x="{x+14}" y="{y-10}" width="{len(t) * 8.5 + 20}" height="20" rx="3"/>'
                   f'<text x="{x+23}" y="{y+4}">{esc(t)}</text></g>')
    svg.append(f'<text x="30" y="40" class="ttl">KITE CHART — PROJECT FLOORPLAN</text>'
               f'<text x="1470" y="40" class="dim" text-anchor="end">checked '
               f'{datetime.now(IST):%Y-%m-%d %H:%M:%S} IST · pid {os.getpid()} · :{F.port}</text></svg>')

    rows = [(st, f"#{i}", f"{name(a)} → {name(b)}", label, det, f"e{i}")
            for i, ((a, b, label, _, _), (st, det)) in enumerate(zip(FP_EDGES, edge_res), 1)]
    rows += [(r[0], "part", nodes[k][4], nodes[k][5], r[1], f"n{k}") for k, r in node_res.items() if r]
    rows += [(st, "route", c[0], "REST", det, f"c{c[0]}") for c, (st, det) in zip(chips, chip_res)]
    rows.sort(key=lambda r: (FP_FAIL, FP_IDLE, FP_OK).index(r[0]))
    count = {s: sum(r[0] == s for r in rows) for s in (FP_OK, FP_FAIL, FP_IDLE)}
    table = "\n".join(
        f'<tr class="{st}" data-k="{esc(k)}"><td><span class="pill {st}">{_FP_WORD[st]}</span></td>'
        f'<td class="mono">{esc(n)}</td><td>{esc(what)}</td><td class="muted">{esc(lab)}</td><td>{esc(det)}</td></tr>'
        for st, n, what, lab, det, k in rows)
    return (FLOORPLAN_HTML.replace("{{OK}}", str(count[FP_OK])).replace("{{FAIL}}", str(count[FP_FAIL]))
            .replace("{{IDLE}}", str(count[FP_IDLE])).replace("{{ROWS}}", str(len(rows)))
            .replace("{{TABLE}}", table).replace("{{SVG}}", "".join(svg)))


def _floorplan_error(msg: str) -> str:
    from html import escape
    return ('<!DOCTYPE html><html><body style="font:14px system-ui,sans-serif;padding:24px;color:#d64545">'
            f"<h3>Floorplan unavailable</h3><p>{escape(msg)}</p></body></html>")


@app.get("/x/floorplan")
def floorplan_page():
    with _floorplan_lock:                 # one check at a time
        try:
            page = _floorplan_html()
        except Exception as e:
            log.exception("floorplan")
            page = _floorplan_error(f"{type(e).__name__}: {e}")
    return _no_store(app.response_class(page, mimetype="text/html"))


FP_SVG_DEFS = """<defs>
<pattern id="g" width="20" height="20" patternUnits="userSpaceOnUse"><path d="M20 0H0V20" fill="none" stroke="#c9d6e3" stroke-width=".5"/></pattern>
<pattern id="G" width="100" height="100" patternUnits="userSpaceOnUse"><rect width="100" height="100" fill="url(#g)"/><path d="M100 0H0V100" fill="none" stroke="#b5c6d8" stroke-width="1"/></pattern>
<marker id="aok" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0L10,5L0,10z" fill="#1f9d55"/></marker>
<marker id="afail" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0L10,5L0,10z" fill="#d64545"/></marker>
<marker id="aidle" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0L10,5L0,10z" fill="#9aa3ad"/></marker>
</defs>"""

FLOORPLAN_HTML = _web_file("templates/floorplan.html")


