/* ---------------- polling / sync ---------------- */
// Every page refreshes on each cycle, not just the visible one, so switching
// tabs shows charts that are already current (like TradingView). The visible
// page goes first; hidden pages follow one chart at a time so they don't
// crowd its requests (the backend also paces Kite's historical calls).
let tickBusy = false, tickAgain = false;
async function tick() {
  if (tickBusy) { tickAgain = true; return; }   // overlap: run once more after
  tickBusy = true;
  try {
    do {
      tickAgain = false;
      await refreshAllPages();
    } while (tickAgain);
  } finally {
    tickBusy = false;
  }
}
// Status-bar label for the Kite sweep: universe, session date, breadth.
const UNIVERSE_LABEL = { all: "All NSE", fno: "F&O stocks" };
function showMarketInfo(j) {
  const el = document.getElementById("listsrc");
  if (!el) return;
  if (!j) { el.textContent = ""; return; }
  const b = j.breadth || {};
  const n = (v) => INR0.format(+v || 0);
  const today = istDate();
  const sess = j.session && j.session !== today ? ` · session ${j.session}` : "";
  el.innerHTML = `· Lists: Kite · ${UNIVERSE_LABEL[j.universe] || "All NSE"} · ${n(b.total)} stocks${sess}` +
    ` · <span class="adv">▲${n(b.advances)}</span> <span class="dec">▼${n(b.declines)}</span>`;
  el.title = `Zerodha Kite quote sweep of ${n(b.total)} stocks` +
    (j.session ? ` (trading session ${j.session})` : "") +
    `\nAdvances ${n(b.advances)} · Declines ${n(b.declines)} · Unchanged ${n(b.unchanged)}`;
}
function istDate() {
  const d = new Date(Date.now() + 5.5 * 3600 * 1000);
  return d.toISOString().slice(0, 10);
}
let listFailShown = "";   // last list error toasted (so it isn't repeated every cycle)
async function refreshAllPages() {
  const s = await refreshAuth();
  document.getElementById("tick").textContent = "updated " + istClock() + " IST";

  const pages = POPOUT_STOCK ? [POPOUT_STOCK] : POPOUT_PAGE ? [POPOUT_PAGE]
                             : [...PAGES.filter((n) => !tabHidden(n)), ...stockTabs.keys()];
  const order = [activePage, ...pages.filter((n) => n !== activePage)];

  // Kite's own lists for every list page on show (pages 1/6/3/4), from one
  // backend sweep. Failures only warn when a list page is on screen; a page
  // just keeps its last stocks.
  const want = pages.filter((n) => LIST_PAGES[n]).map((n) => LIST_PAGES[n]);
  let lists = null;
  if (want.length && s.logged_in) {
    try {
      lists = await api(`/api/lists?want=${want.join(",")}`);
      listFailShown = "";
      showMarketInfo(lists);
    } catch (e) {
      if (e.code === "session_expired") onSessionLost();
      else if (LIST_PAGES[activePage] && listFailShown !== e.message) {
        listFailShown = e.message;
        toast("Kite lists: " + e.message, 5000);
      }
    }
  } else if (!s.logged_in) {
    showMarketInfo(null);
  }

  // Each page -> a list of jobs (load a new stock / refresh the latest candles).
  // List pages: a slot the leverage-checked list can't fill goes blank rather
  // than keeping an old stock that may no longer qualify. Every other page
  // (and a list page whose lists didn't come) keeps its stocks current.
  const jobsFor = (page) => typeof page === "number" && LIST_PAGES[page] && lists
    ? fillPanels(P[page], lists[LIST_PAGES[page]] || [], s.logged_in, true)
    : s.logged_in ? panelsOf(page).filter((p) => p.state.symbol).map((p) => () => p.liveUpdate()) : [];
  const pending = new Map(order.map((n) => [n, jobsFor(n)]));
  rankTick();            // not awaited: the charts don't wait for it
  syncSubscriptions();   // keep the live websocket pointed at every page's symbols
  // Visible page first, all at once. Then the rest one chart at a time, always
  // taking the page now on screen next — switching tabs mid-refresh moves that
  // page to the front instead of waiting behind the others.
  while (pending.size) {
    const page = pending.has(activePage) ? activePage : pending.keys().next().value;
    const list = pending.get(page);
    if (page === activePage) {
      pending.delete(page);
      await Promise.all(list.map((j) => j()));
      continue;
    }
    const j = list.shift();
    if (!list.length) pending.delete(page);
    if (j) await j();
  }
}
// Point a page's 4 charts at a Kite-ranked list (gainers / losers / most active).
// clearEmpty: blank slots the list doesn't fill (instead of keeping old stocks).
// Returns the chart loads/refreshes still to run, as functions, so the caller
// decides the order.
function fillPanels(panels, rows, loggedIn, clearEmpty = false) {
  const jobs = [];
  for (let i = 0; i < 4; i++) {
    const g = rows[i];
    const p = panels[i];
    if (!g && clearEmpty) {
      if (p.state.symbol) p.clearSymbol();
    } else if (g && g.symbol && g.symbol !== p.state.symbol) {
      if (loggedIn) jobs.push(() => p.setSymbol(g.symbol, g.name));
      else { p.state.symbol = g.symbol; p.showSymbol(g.name); p.setLeverage(); }
    } else if (loggedIn && p.state.symbol) {
      jobs.push(() => p.liveUpdate());
    }
  }
  // Safety net: never let one stock occupy two charts. If a stale saved
  // config or a short/failed fetch leaves a duplicate on screen, blank the
  // later panel so the next refresh can refill it cleanly.
  const shown = new Set();
  for (const p of panels) {
    const sym = p.state.symbol;
    if (!sym) continue;
    if (shown.has(sym)) {
      p.state.symbol = "";
      p.showSymbol();
      p.setLeverage();
    } else {
      shown.add(sym);
    }
  }
  return jobs;
}
function startPolling() {
  clearInterval(pollTimer);
  const secs = Math.max(5, CONFIG.nse.refresh_seconds || 30);
  pollTimer = setInterval(tick, secs * 1000);
}

// Fallback price poll (every 3s). Only runs when the live websocket stream is
// down — while SSE is delivering ticks, this stays out of the way.
// The panels' distinct symbols.
const symbolsOf = (ps) => [...new Set(ps.map((p) => p.state.symbol).filter(Boolean))];
// One batched GET of `path` (/api/ltp, /api/circuits...) for the panels'
// symbols -> the reply's map (keyed like the route's last segment), or null
// when there is nothing to ask or the call failed.
async function fetchBySymbols(path, ps) {
  const syms = symbolsOf(ps);
  if (!syms.length) return null;
  try {
    return (await api(`${path}?symbols=${encodeURIComponent(syms.join(","))}`))[path.split("/").pop()] || {};
  } catch { return null; }
}
async function ltpTick() {
  if (!loggedIn || streamLive) return;
  const ps = shownPanels();
  const map = await fetchBySymbols("/api/ltp", ps);
  if (!map) return;
  if (Object.keys(map).length) markFlow();   // Kite data is flowing
  for (const p of ps) {
    const price = map[p.state.symbol];
    if (price != null) p.applyLtp(price);
  }
}
// Opening price and circuit limits for every charted stock (all pages), refreshed from Zerodha
// every minute in one batched call, so a new open or revised limit is never missed.
async function circuitTick() {
  if (!loggedIn) return;
  const ps = shownPanels();
  const map = await fetchBySymbols("/api/circuits", ps);
  if (!map) return;
  for (const p of ps) {
    const c = map[p.state.symbol];
    if (c) { p.circuits = c; p._updateOpenLines(); }
  }
}
function startCircuits() {
  clearInterval(circuitTimer);
  circuitTimer = setInterval(circuitTick, 60 * 1000);
}
// MIS leverage for every charted stock (or just `ps`), one batched call.
// Runs every 5 minutes; a newly swapped-in stock also asks straight away.
async function leverageTick(ps = shownPanels()) {
  if (!loggedIn) return;
  const map = await fetchBySymbols("/api/leverage", ps);
  if (!map) return;
  for (const p of ps) {
    // Every asked symbol comes back; null means Zerodha gave no leverage.
    if (p.state.symbol in map) p.setLeverage(map[p.state.symbol]);
  }
}
// Company-size rank (after the symbol), from NSE's market-cap list.
// Runs on every refresh cycle; a newly swapped-in stock also asks straight away.
async function rankTick(ps = shownPanels()) {
  if (!loggedIn) return;
  const map = await fetchBySymbols("/api/ranks", ps);
  if (!map) return;
  for (const p of ps)
    if (p.state.symbol in map) p.setRank(map[p.state.symbol]);   // null: no rank
}
function startLeverage() {
  clearInterval(leverageTimer);
  leverageTick();
  leverageTimer = setInterval(leverageTick, 5 * 60 * 1000);
}
function startLtp() {
  clearInterval(ltpTimer);
  ltpTimer = setInterval(ltpTick, 3000);   // safety net behind the live stream
}

// Route live ticks to every panel showing that symbol, on every page, so a
// hidden page is already current when its tab is opened.
function applyTicks(ticks) {
  const bySymbol = new Map();
  for (const p of allPanels()) {
    const sym = p.state.symbol;
    if (sym) bySymbol.set(sym, [...(bySymbol.get(sym) || []), p]);
  }
  for (const t of ticks)
    for (const p of bySymbol.get(t.symbol) || []) p.applyLtp(t.price, t.volume);
}

// Tell the backend which symbols to stream (union of every panel with a symbol,
// so switching pages is instant and the background page stays warm). Deduped so
// we don't spam the endpoint when nothing changed.
async function syncSubscriptions() {
  if (!loggedIn) return;
  const syms = symbolsOf(shownPanels()).sort();
  const key = syms.join(",");
  if (key === lastSubKey) return;
  lastSubKey = key;
  try {
    await postJson("/api/subscribe", { symbols: syms, client: CLIENT_ID });
  } catch { lastSubKey = ""; }   // let the next call retry
}

// Open the Server-Sent Events stream that carries live websocket ticks.
function startStream() {
  streamES?.close();   // EventSource.close() never throws
  streamES = new EventSource(`/api/stream?client=${CLIENT_ID}`);
  streamES.onopen = () => { streamLive = true; };
  streamES.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    const ticks = msg.ticks || [];
    if (ticks.length) markFlow();          // live data is flowing
    applyTicks(ticks);
  };
  streamES.onerror = () => {
    // Connection dropped — fall back to the 3s poll until it re-opens. The
    // browser auto-reconnects EventSource; onopen flips streamLive back on.
    streamLive = false;
  };
}

// Tick every second so the "candle closes in" countdown stays live.
let timerTick = null;
let frozenTick = null;   // 10s frozen-price check
function startTimers() {
  clearInterval(timerTick);
  timerTick = setInterval(() => currentPanels().forEach((p) => p._updateTimer()), 1000);
  // Frozen-price check for every chart: a stuck price has no tick to trigger it.
  clearInterval(frozenTick);
  frozenTick = setInterval(() => allPanels().forEach((p) => p._checkFrozen()), 10 * 1000);
}

