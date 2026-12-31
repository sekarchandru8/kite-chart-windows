"""Config store: config.json (settings, Kite login) in this user's own data
folder; the login secrets in Windows Credential Manager."""

from __future__ import annotations

import json
import math
import logging
import os
import sys
import threading
import time
from datetime import timedelta, timezone



# =============================================================================
# Config store
# =============================================================================
# NSE trades in IST. Compute times in IST regardless of the PC's own timezone,
# otherwise a machine on (say) US time asks Kite for the wrong day.
IST = timezone(timedelta(hours=5, minutes=30))

# How far back to fetch per interval, and which native interval to source from.
# (Kite caps the range per request; these stay within limits, except month:
# its day bars take two requests of up to 2000 days, see historical_series.)
INTERVAL_PLAN = {
    "minute":   ("minute",   timedelta(days=5)),
    "3minute":  ("3minute",  timedelta(days=15)),
    "5minute":  ("5minute",  timedelta(days=30)),
    "10minute": ("10minute", timedelta(days=45)),
    "15minute": ("15minute", timedelta(days=60)),
    "30minute": ("30minute", timedelta(days=90)),
    "60minute": ("60minute", timedelta(days=180)),
    "day":      ("day",      timedelta(days=800)),
    "week":     ("day",      timedelta(days=1990)),   # resampled to W; under 2000: one request
    "month":    ("day",      timedelta(days=3990)),   # resampled to M
}

# Project layout:  app/ (kitedesktop.py, kitechart/ = this package, templates/, static/),
# kitecore/ (Rust), packaging/. In the built app, APP_DIR is its _internal folder,
# with templates/, static/ and a copy of the sources (source/, for the Floorplan).
# Settings, login and log live in %LOCALAPPDATA%\Kite Chart (created on first run):
# only this Windows user can open it, and unlike the Desktop it is never synced
# to OneDrive. KITE_DATA_DIR picks another folder (used by the tests).
FROZEN = bool(getattr(sys, "frozen", False))                            # the built .exe, not the source
APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # app/
APP_ROOT = os.path.dirname(sys.executable if FROZEN else APP_DIR)       # the app's / project folder
SOURCE_ROOT = os.path.join(APP_DIR, "source") if FROZEN else APP_ROOT   # app/ + kitecore/ sources
DATA_DIR = os.environ.get("KITE_DATA_DIR") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local"), "Kite Chart")
os.makedirs(DATA_DIR, exist_ok=True)
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
WEB_DIR = APP_DIR   # app/: templates/ + static/


def _web_file(rel: str) -> str:
    """A frontend file (app/templates/*.html, app/static/*) as text. Read once at
    startup, so edits show after restarting the app."""
    with open(os.path.join(WEB_DIR, rel), encoding="utf-8", newline="") as f:
        return f.read()

_store_lock = threading.Lock()


# Default state for a single chart panel.
def _default_chart(symbol: str = "") -> dict:
    return {
        "symbol": symbol,
        "interval": "5minute",          # kite interval key
        "indicators": {
            "sma": {"enabled": True, "periods": [10, 20, 50, 100, 200]},
            "volume": {"enabled": True},
            "volume_profile": {"enabled": False, "bins": 24},
            "vwap": {"enabled": True},
            "fvg": {"enabled": False},
            "orderblock": {"enabled": False},
        },
        # Visible logical range saved so the chart returns to where the user left it.
        "visible_range": None,          # {"from": <logical>, "to": <logical>}
        "frozen": False,                # True => don't auto-scroll to live candle
        "legend_open": False,           # top-left indicator-value dropdown expanded?
    }


DEFAULTS = {
    "kite": {
        "api_key": "",
        "api_secret": "",
        "user_id": "",                  # Zerodha login ID (e.g. AB1234) — remembered
        "password": "",                 # Zerodha login password — remembered
        "access_token": "",
        "transfer_key": "",             # key of data/login-transfer.json (see transfer.py)
        "access_token_time": 0,         # epoch seconds when the token was issued
    },
    "server": {"port": 5000},
    "nse": {
        "min_price": 0,
        "max_price": 100000,
        "min_volume": 1000000,
        "refresh_seconds": 30,
        "auto_apply": True,
        # Which stocks the Kite lists rank: "all" = every NSE equity in Kite's
        # instrument list, "fno" = only F&O stocks (Kite's NFO instruments).
        "universe": "all",
        # Top 100 box: False leaves the 100 biggest companies (market_cap.py) out
        # of the Kite lists, so the next stocks take their places.
        "show_top100": True,
        # Leverage filter, applied to every tab: only stocks whose MIS leverage
        # is >= ("ge") or <= ("le") lev_value are shown while lev_filter is on.
        "lev_filter": False,
        "lev_dir": "ge",
        "lev_value": 4.0,
        # Intraday capital (₹) typed in the toolbar's Amount box. Each chart
        # shows floor(amount × that stock's MIS leverage ÷ price) as the qty
        # you can buy or short. 0 = box empty, no qty shown.
        "trade_amount": 0,
        # Shares knocked off that qty as a safety buffer (Threshold box).
        "trade_threshold": 0,
    },
    # Page 1: 4 charts (2x2) auto-filled from Kite's top-4 gainers.
    "charts": [_default_chart(), _default_chart(), _default_chart(), _default_chart()],
    # Page 6: 4 charts (2x2) auto-filled from Kite's top-4 losers.
    "losers_charts": [_default_chart(), _default_chart(), _default_chart(), _default_chart()],
    # Page 2: 4 charts (2x2) with user-searched symbols (no gainers/filters).
    "manual_charts": [_default_chart(), _default_chart(), _default_chart(), _default_chart()],
    # Pages 3/4: Kite most-active equities (by volume and value) — the four
    # biggest %change gainers on page 3, the four biggest losers on page 4.
    "active_up_charts": [_default_chart(), _default_chart(), _default_chart(), _default_chart()],
    "active_down_charts": [_default_chart(), _default_chart(), _default_chart(), _default_chart()],
    "active_page": 1,
    # Timeframe the top bar's "Default TF" last put every chart on pages 1-4 on.
    "default_tf": "5minute",
    # Pages 1-6 hidden from the tab bar (never all of them).
    "hidden_tabs": [],
    # Floorplan tab (first in the tab bar) hidden via "Tabs ▾".
    "plan_hidden": False,
    # Page 5: one chart plus a saved list of stocks ({symbol, name}) beside it.
    "watchlist": [],
    "watchlist_chart": _default_chart(),
}
_DEFAULTS_JSON = json.dumps(DEFAULTS)   # load() deep-copies DEFAULTS from this
PAGES = (1, 2, 3, 4, 5, 6)
CHART_KEYS = ("charts", "manual_charts", "active_up_charts", "active_down_charts", "losers_charts")


def finite(o):
    """o with NaN / Infinity floats made None. They aren't JSON: Python's json
    would write them as bare NaN and the page's parser rejects the whole reply."""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: finite(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [finite(v) for v in o]
    return o


def json_bytes(obj) -> bytes:
    """Compact JSON, NaN / Infinity as null. The check runs only when needed."""
    try:
        return json.dumps(obj, separators=(",", ":"), allow_nan=False).encode()
    except ValueError:
        return json.dumps(finite(obj), separators=(",", ":"), allow_nan=False).encode()


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively fill missing keys in *override* from *base* (base = defaults)."""
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            out[k] = _deep_merge(base[k], v)
        else:
            out[k] = v
    return out


def _read() -> dict:
    """config.json merged over DEFAULTS and normalised. Caller holds _store_lock."""
    try:
        with open(CONFIG_PATH, "rb") as f:
            raw = f.read()
        data = json.loads(raw)
    except (ValueError, OSError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    merged = _deep_merge(json.loads(_DEFAULTS_JSON), data)   # fresh copy: never alias DEFAULTS
    merged.pop("locked_charts", None)   # leftover from the old "locked" page 3
    merged["kite"].pop("access_token_date", None)   # old, unused: validity uses access_token_time
    if merged.get("active_page") not in PAGES:
        merged["active_page"] = 1
    if merged.get("default_tf") not in INTERVAL_PLAN:
        merged["default_tf"] = "5minute"
    merged["hidden_tabs"] = _clean_hidden(merged.get("hidden_tabs"))
    merged["plan_hidden"] = merged.get("plan_hidden") is True
    merged["watchlist"] = _clean_watchlist(merged.get("watchlist"))
    if merged["nse"].get("universe") not in ("all", "fno"):
        merged["nse"]["universe"] = "all"
    # Guarantee exactly 4 chart slots per page.
    for key in CHART_KEYS:
        lst = merged.get(key) or []
        while len(lst) < 4:
            lst.append(_default_chart())
        merged[key] = lst[:4]
    _overlay_secrets(merged)
    return merged


def _clean_hidden(v) -> list[int]:
    """Valid hidden-tab list: pages 1-6, no repeats, at least one left showing."""
    out = sorted({n for n in v if n in PAGES}) if isinstance(v, list) else []
    return out if len(out) < len(PAGES) else []


def _clean_watchlist(v) -> list[dict]:
    """Watchlist as [{symbol, name}], no repeats, sane lengths."""
    out, seen = [], set()
    for w in v if isinstance(v, list) else []:
        sym = str((w or {}).get("symbol") or "").strip()[:40] if isinstance(w, dict) else ""
        if sym and sym not in seen:
            seen.add(sym)
            out.append({"symbol": sym, "name": str(w.get("name") or "")[:120]})
    return out[:500]


# ---- login secrets: Windows Credential Manager -------------------------------
# The API secret, the Zerodha password and the access token are kept in the
# system keyring (Windows Credential Manager, through the `keyring` library),
# not in config.json: there they are encrypted on disk with your Windows
# sign-in, and stay on this PC. config.json keeps "" in their place. Secrets
# found in config.json move into the keyring on the next start
# (only once the keyring has them is the file blanked). With no usable keyring
# they stay in config.json (this user only), and the log says so.
SECRET_FIELDS = ("api_secret", "password", "access_token", "transfer_key")
KEYRING_SERVICE = "Kite Chart"   # one entry per field, username = field
KEYRING_TIMEOUT = 30.0    # Credential Manager answers at once; don't hang if it can't

log = logging.getLogger("kitechart")


class _SystemKeyring:
    """Windows Credential Manager, through the `keyring` library. Named here
    outright: keyring's own search for a backend reads package metadata, which
    a built .exe may lack."""

    def __init__(self):
        import keyring                       # ImportError: library not installed
        from keyring.backends.Windows import WinVaultKeyring
        backend = WinVaultKeyring()
        backend.persist = "local machine"    # not copied to other PCs of a company domain
        keyring.set_keyring(backend)
        self._kr = keyring

    def get(self, field: str) -> str:
        return self._kr.get_password(KEYRING_SERVICE, field) or ""

    def set(self, field: str, value: str) -> None:
        if value:
            self._kr.set_password(KEYRING_SERVICE, field, value)
            if self._kr.get_password(KEYRING_SERVICE, field) != value:
                raise RuntimeError(f"the keyring did not keep {field}")
        else:
            try:
                self._kr.delete_password(KEYRING_SERVICE, field)
            except self._kr.errors.PasswordDeleteError:
                pass                         # nothing stored: nothing to delete


_VAULT_FACTORY = _SystemKeyring   # tests put an in-memory stand-in here
_vault = None                     # the open keyring; None = secrets live in config.json
_vault_state = "unopened"         # "unopened" -> "open" or "off" (for the rest of the run)
_secrets: dict[str, str] = {}     # what the keyring holds (read once, then kept in step)
_rewrite_needed = False           # config.json still holds secrets the keyring now has


def _vault_off(why: str) -> None:
    global _vault, _vault_state
    _vault, _vault_state = None, "off"
    log.warning("login secrets are kept in config.json (this user only): %s", why)


def _open_vault():
    """The keyring, opened and read on first use (at most KEYRING_TIMEOUT s);
    None if there is none. Caller holds _store_lock."""
    global _vault, _vault_state, _secrets
    if _vault_state != "unopened":
        return _vault
    box: dict = {}

    def work():
        try:
            v = _VAULT_FACTORY()
            box["secrets"] = {f: v.get(f) for f in SECRET_FIELDS}
            box["vault"] = v
        except Exception as e:  # ImportError, no backend, locked, refused, D-Bus...
            box["error"] = e

    t = threading.Thread(target=work, name="keyring-open", daemon=True)
    t.start()
    t.join(KEYRING_TIMEOUT)
    if "vault" in box:
        _vault, _vault_state, _secrets = box["vault"], "open", box["secrets"]
    elif t.is_alive():
        _vault_off(f"the keyring did not answer within {KEYRING_TIMEOUT:.0f} s")
    else:
        e = box["error"]
        _vault_off(f"no usable keyring ({type(e).__name__}: {e})")
    return _vault


def secrets_where() -> str:
    """Where the login secrets are kept, for the Floorplan."""
    return "Windows Credential Manager" if _vault_state == "open" else "config.json (no keyring)"


def _overlay_secrets(cfg: dict) -> None:
    """Fill cfg["kite"]'s secrets from the keyring, first moving any that
    config.json holds into it. Caller holds _store_lock."""
    global _rewrite_needed
    vault = _open_vault()
    if vault is None:
        return                                   # config.json's values stand
    k = cfg["kite"]
    for f in SECRET_FIELDS:
        in_file = k.get(f) or ""
        if in_file:                              # saved there by a run without a keyring
            if in_file != _secrets.get(f, ""):
                try:
                    vault.set(f, in_file)
                except Exception as e:
                    _vault_off(f"could not save {f} in the keyring ({type(e).__name__}: {e})")
                    return
                _secrets[f] = in_file
                log.info("moved %s from config.json into Windows Credential Manager", f)
            _rewrite_needed = True
        k[f] = _secrets.get(f, "")


def _secrets_to_vault(data: dict, vault) -> dict:
    """Save changed secrets in the keyring; return what config.json gets
    (the same, secrets blanked). Never loses one: if the keyring refuses,
    they all go to config.json. Caller holds _store_lock."""
    global _rewrite_needed
    k = data["kite"]
    for f in SECRET_FIELDS:
        v = k.get(f) or ""
        if v != _secrets.get(f, ""):
            try:
                vault.set(f, v)
            except Exception as e:
                _vault_off(f"could not save {f} in the keyring ({type(e).__name__}: {e})")
                return data
            _secrets[f] = v
    _rewrite_needed = False
    return {**data, "kite": {**k, **{f: "" for f in SECRET_FIELDS}}}


def load() -> dict:
    with _store_lock:
        if not os.path.exists(CONFIG_PATH):
            _write_file(DEFAULTS)                # not _write: a missing file mustn't wipe the keyring
        data = _read()
        if _rewrite_needed:
            _write(data)                         # blank the secrets just moved into the keyring
        return data


def _write(data: dict) -> None:
    vault = _open_vault()
    if vault is not None:
        data = _secrets_to_vault(data, vault)
    _write_file(data)


def _write_file(data: dict) -> None:
    write_private(CONFIG_PATH, json.dumps(finite(data), indent=2, ensure_ascii=False).encode())


def write_private(path: str, content: bytes) -> None:
    """Replace a file in one step (never a half-written one). Who may read it
    comes from its folder: %LOCALAPPDATA% belongs to this Windows user only.
    Windows refuses to replace a file that is open at that moment (an antivirus
    scan, the Floorplan reading it), so try again for up to about 2 s."""
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(content)
    for attempt in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 39:
                raise
            time.sleep(0.05)


def update(mutator) -> dict:
    """Load, apply ``mutator(cfg)`` in place, save, return the new config."""
    with _store_lock:
        data = _read()
        mutator(data)
        _write(data)
        return data




def _port() -> int:
    return load().get("server", {}).get("port", 5000)
