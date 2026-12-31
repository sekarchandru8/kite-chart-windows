/* Kite 2x2 dashboard — front-end controller.
   Four ChartPanels in a 2x2 grid, driven by Kite's own top gainers / losers /
   most-active lists (Zerodha quote data), rendered with
   TradingView Lightweight Charts. Indicators (SMA/VWAP/Volume native; Volume
   Profile / FVG / Order Blocks on a synced canvas overlay). All view state
   (timeframe, indicators, zoom/visible-range, frozen) is persisted to config.json. */

const IST_OFFSET = 5.5 * 3600; // shift UTC->IST so axis labels read IST

/* ---------------- market session clock ----------------
   Cash market runs 09:15–15:30 IST, Mon–Fri. Everything here takes a *true* epoch
   (seconds, TZ-independent) so it behaves the same whatever the PC's timezone is;
   IST_OFFSET only exists to make the axis labels read IST. */
const MKT_OPEN_SEC = 9 * 3600 + 15 * 60;    // 09:15
const MKT_CLOSE_SEC = 15 * 3600 + 30 * 60;  // 15:30

// A chart whose price hasn't moved this long in the session gets a label saying so.
const LTP_FREEZE_SECS = 15 * 60;
// Live ticks repaint a chart at most this often (Kite sends ~1 tick/s per stock).
const LIVE_RENDER_MS = 250;
// Latest epoch any charted stock's price moved — tells a trading day from a
// holiday, when every price sits still and nothing should be labelled.
let lastMarketMove = 0;
function noteMarketMove(epoch) { if (epoch > lastMarketMove) lastMarketMove = epoch; }

/* Clock sync: every timing decision below runs off nowSec(), which is the backend's
   IST clock, not the device's. A PC/phone set to the wrong zone — or one that has
   simply drifted — therefore can't shift candles or the session boundaries. */
let clockSkew = 0;                       // serverEpoch - deviceEpoch, in seconds
function nowSec() { return Date.now() / 1000 + clockSkew; }
async function syncClock() {
  try {
    const t0 = Date.now() / 1000;
    const j = await api("/api/time");
    const t1 = Date.now() / 1000;
    // Blame half the round trip on the response leg.
    if (j && j.epoch) clockSkew = j.epoch - (t0 + (t1 - t0) / 2);
  } catch { /* unreachable backend: keep the skew we already had */ }
}
// IST wall clock from a true epoch: shift, then read the UTC fields — no reliance
// on the device's timezone database.
function istClock(epoch) {
  return new Date(((epoch == null ? nowSec() : epoch) + IST_OFFSET) * 1000)
    .toISOString().slice(11, 19);
}

function istDay(epoch) { return Math.floor((epoch + IST_OFFSET) / 86400); }
function istSecOfDay(epoch) {
  const s = (epoch + IST_OFFSET) % 86400;
  return (s + 86400) % 86400;
}
// True only inside a weekday session. Exchange holidays aren't known here — the
// same-session check in applyLtp keeps those from sprouting candles anyway.
function marketOpen(epoch) {
  const dow = (istDay(epoch) + 4) % 7;              // epoch day 0 = Thu 1970-01-01
  if (dow === 0 || dow === 6) return false;         // Sun / Sat
  const s = istSecOfDay(epoch);
  return s >= MKT_OPEN_SEC && s < MKT_CLOSE_SEC;
}

const TF = [
  ["minute", "1m"], ["3minute", "3m"], ["5minute", "5m"], ["10minute", "10m"],
  ["15minute", "15m"], ["30minute", "30m"], ["60minute", "1h"],
  ["day", "1D"], ["week", "1W"], ["month", "1M"],
];

const IND = [
  ["sma", "SMA"], ["volume", "VOL"], ["volume_profile", "VP"],
  ["vwap", "VWAP"], ["fvg", "FVG"], ["orderblock", "OB"],
];

// Bar length in seconds — used for the "candle closes in" countdown (intraday only).
const INTERVAL_SECS = {
  minute: 60, "3minute": 180, "5minute": 300, "10minute": 600,
  "15minute": 900, "30minute": 1800, "60minute": 3600,
};
function fmtCountdown(s, alwaysHours = false) {
  s = Math.max(0, Math.floor(s));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = s % 60;
  const p = (n) => String(n).padStart(2, "0");
  return h || alwaysHours ? `${h}:${p(m)}:${p(ss)}` : `${m}:${p(ss)}`;
}

let CONFIG = null;
// Charts per page. All lists below come from Zerodha Kite's own quote data:
//   1: Kite top gainers          6: Kite top losers
//   3: Kite most active, top 4 gainers   4: Kite most active, top 4 losers
//   2: manual search ("Static")  5: watchlist, a single chart
const P = { 1: [], 2: [], 3: [], 4: [], 5: [], 6: [] };
let activePage = 1;     // 1-6, or a stock tab's symbol
let mainPage = 1;       // last of pages 1-6 shown (the one saved as active_page)
const PAGES = [1, 2, 3, 4, 5, 6];
const TAB_ORDER = [1, 6, 3, 4, 2, 5];   // as laid out in the tab bar
const LIST_PAGES = { 1: "top_gainers", 6: "top_losers", 3: "active_gainers", 4: "active_losers" };
// Stock tabs opened with a chart's ⊞ button: symbol -> { panels, grid, tab }.
// Never saved, so they are gone after closing one or restarting.
const stockTabs = new Map();
const STOCK_TFS = ["minute", "5minute", "15minute", "day"];
// A popped-out window is opened at /?popout=N and shows only page N, or at
// /?stock=SYMBOL and shows only that stock's tab.
const URL_PARAMS = new URLSearchParams(location.search);
const POPOUT_PAGE = [1, 2, 3, 4, 6].find((n) => n === +URL_PARAMS.get("popout")) || 0;
const POPOUT_STOCK = POPOUT_PAGE ? "" : (URL_PARAMS.get("stock") || "").trim();
const POPOUT = !!(POPOUT_PAGE || POPOUT_STOCK);
// Identifies this window's live-tick subscriptions to the backend.
// (The app names the windows it opens itself, in ?w=, to see that they loaded.)
const CLIENT_ID = POPOUT
  ? URL_PARAMS.get("w") || `popout${POPOUT_PAGE || "-stock"}-${Math.random().toString(36).slice(2, 8)}` : "main";
let pollTimer = null;
let ltpTimer = null;
let circuitTimer = null;      // 1-minute upper/lower circuit refresh
let leverageTimer = null;     // 5-minute MIS leverage refresh
let streamES = null;          // EventSource for live websocket ticks
let streamLive = false;       // true while the SSE stream is delivering ticks
let lastSubKey = "";          // last symbol-set sent to /api/subscribe (dedupe)
let loggedIn = false;
const NOT_CONNECTED = "Kite: not connected — click Login";
let sessionExpiresAt = 0;     // epoch seconds; drives the countdown + auto-logoff
let sessionEnds = "";         // why it ends then: "8h", or "zerodha" (its 06:00 IST logout)
let sessionTick = null;       // 1s interval updating the countdown
let autoLoggingOut = false;   // guard so the auto-logoff fires only once

// A page's panels: numbered pages from P, a stock tab's own, none for the
// Floorplan tab (a string key like a stock tab's, but not in stockTabs).
const panelsOf = (page) => typeof page === "string" ? stockTabs.get(page)?.panels || [] : P[page];
const currentPanels = () => panelsOf(activePage);
const mainPanels = () => PAGES.flatMap((n) => P[n]);
const stockPanels = () => [...stockTabs.values()].flatMap((t) => t.panels);
const allPanels = () => [...mainPanels(), ...stockPanels()];
// A tab hidden from the tab bar isn't refreshed or streamed until it's shown
// again. A popout always shows its own page, hidden in the main window or not.
const tabHidden = (n) => !POPOUT && CONFIG.hidden_tabs.includes(n);
const shownPanels = () => [
  ...PAGES.filter((n) => !tabHidden(n)).flatMap((n) => P[n]),
  ...stockPanels(),
];

/* ---------------- helpers ---------------- */
// Indian digit grouping (1,23,456.78). Built once: toLocaleString with a locale
// builds a fresh formatter on every call, and the qty label runs on every tick.
const INR2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const INR0 = new Intl.NumberFormat("en-IN");
const postJson = (path, body) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});
// A dropped connection (TypeError; an antivirus or ad blocker looking inside
// local traffic does that now and then) is tried again when only reading.
const READ_TRIES = 4;
async function fetchRead(path, opts, read) {
  const tries = opts?.method && opts.method !== "GET" ? 1 : READ_TRIES;
  for (let n = 1; ; n++) {
    try {
      const r = await fetch(path, opts);
      return [r, await read(r)];
    } catch (e) {
      if (n >= tries || e?.name !== "TypeError") throw e;
    }
  }
}
async function api(path, opts) {
  const [r, j] = await fetchRead(path, opts, (r) => r.json().catch((e) => {
    if (e?.name === "TypeError") throw e;   // cut off half-way, not merely "no JSON"
    return {};
  }));
  if (!r.ok) {
    const e = new Error(j.error || r.statusText);
    e.status = r.status; e.code = j.code || "";
    throw e;
  }
  return j;
}

/* ---- chart-refresh failures: stop on a dead session, back off otherwise ---- */
// Without this a dead Kite session (or Kite refusing requests) meant every chart
// re-asking every 30 s indefinitely — ~1,300 failed calls in 45 min on 5 Nov.
let candleFailStreak = 0;
let candleBackoffUntil = 0;     // Date.now() ms; background refreshes wait until then
const CANDLE_BACKOFF_MAX = 5 * 60 * 1000;
function candleBackingOff() { return Date.now() < candleBackoffUntil; }
function noteCandleOk() { candleFailStreak = 0; candleBackoffUntil = 0; }
function noteCandleFail(e) {
  if (e && e.code === "session_expired") { onSessionLost(); return true; }
  candleFailStreak++;
  // 30 s, 1 m, 2 m, 4 m, then 5 m between tries while Kite keeps refusing.
  const wait = Math.min(CANDLE_BACKOFF_MAX, 30000 * 2 ** Math.min(candleFailStreak - 1, 4));
  candleBackoffUntil = Date.now() + wait;
  if (candleFailStreak === 3)
    toast(`Kite keeps refusing chart data (${e.message}) — retrying less often`, 5000);
  return false;
}
async function onSessionLost() {
  if (!loggedIn) return;          // already handled (many charts fail at once)
  loggedIn = false; sessionExpiresAt = 0;
  noteCandleOk();
  setConn("off", NOT_CONNECTED);
  try { await refreshAuth(); } catch { /* server unreachable: the toast below still says why */ }
  toast("Kite session expired — please log in again", 5000);
}
function toast(msg, ms = 1800) {
  const t = document.getElementById("toast");
  t.textContent = msg;
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}
async function copyText(s) {
  try { await navigator.clipboard.writeText(s); toast("Copied: " + s); }
  catch { toast("Copy failed"); }
}
const debounce = (fn, ms) => {
  let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
};

/* ---- connection / data-flow bar ---- */
let flowTimer = null;
function setConn(state, label) {
  const bar = document.getElementById("connbar");
  if (!bar) return;
  if (bar.classList.contains(state) && label === setConn._label) return;   // every tick calls this
  setConn._label = label;
  bar.classList.remove("live", "stale", "off");
  bar.classList.add(state);
  if (label != null) document.getElementById("connlabel").textContent = label;
}
// Call on every successful Kite data fetch — animates the bar, then decays to idle.
function markFlow() {
  setConn("live", "Kite: connected · data flowing");
  clearTimeout(flowTimer);
  flowTimer = setTimeout(() => {
    if (loggedIn) setConn("stale", "Kite: connected · idle");
    else setConn("off", NOT_CONNECTED);
  }, 6000);
}

