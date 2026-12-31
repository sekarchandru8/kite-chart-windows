/* ---------------- pages / tabs ---------------- */
// Default timeframe for every chart on pages 1-6 (stock tabs keep their fixed
// 1m/5m/15m/1D). Once a single chart is set differently it reads "15m (mixed)",
// so picking 15m again puts them all back on it.
function syncDefaultTf() {
  const sel = document.getElementById("defaultTf");
  const def = CONFIG.default_tf;
  const mixed = sel.querySelector("option[value='']");
  mixed.textContent = `${TF.find(([k]) => k === def)?.[1] ?? def} (mixed)`;
  sel.value = mainPanels().every((p) => p.state.interval === def) ? def : "";
}
function bindDefaultTf() {
  const sel = document.getElementById("defaultTf");
  sel.innerHTML = `<option value="" disabled hidden></option>` +
    TF.map(([k, l]) => `<option value="${k}">${l}</option>`).join("");
  sel.addEventListener("change", () => {
    if (!sel.value) return;
    CONFIG.default_tf = sel.value;
    // On-screen tab first, so its charts reload ahead of the hidden ones.
    const first = typeof activePage === "number" ? currentPanels() : [];
    for (const p of new Set([...first, ...mainPanels()]))
      if (p.state.interval !== sel.value) p.setTimeframe(sel.value);
    // Hidden tabs: just note the new timeframe; their charts load it when shown.
    if (!POPOUT) for (const n of PAGES) if (tabHidden(n))
      for (const st of PAGE_STATES[n]())
        if (st.interval !== sel.value) { st.interval = sel.value; st.frozen = false; st.visible_range = null; }
    persist();
    syncDefaultTf();
  });
  syncDefaultTf();
}
function switchPage(page) {
  activePage = page;
  const stock = typeof page === "string";
  if (!stock) mainPage = page;
  for (const n of PAGES) {
    document.getElementById("tab" + n).classList.toggle("active", page === n);
    document.getElementById("grid" + n).classList.toggle("hidden", page !== n);
  }
  for (const [sym, t] of stockTabs) {
    t.tab?.classList.toggle("active", page === sym);
    t.grid.classList.toggle("hidden", page !== sym);
  }
  document.getElementById("tabPlan").classList.toggle("active", page === PLAN_PAGE);
  document.getElementById("gridPlan").classList.toggle("hidden", page !== PLAN_PAGE);
  if (page === PLAN_PAGE) loadFloorplan();
  // List filters and the leverage filter don't apply to a stock tab or the watchlist.
  document.getElementById("page1-controls").classList.toggle("hidden", page === 2 || page === 5 || stock);
  document.getElementById("levFilter").classList.toggle("hidden", page === 5 || stock);
  document.getElementById("page2-controls").classList.toggle("hidden", page !== 2);
  if (page === 5) watchQuoteTick();
  persist();
  // A grid that was hidden may have created its charts at zero size — nudge them.
  requestAnimationFrame(() => currentPanels().forEach((p) => { p._flushLive(); p._sizeOverlay(); p._drawOverlay(); p._updateTimer(); }));
}
function bindNav() {
  for (const n of PAGES) document.getElementById("tab" + n).addEventListener("click", () => switchPage(n));
  document.getElementById("tabPlan").addEventListener("click", () => switchPage(PLAN_PAGE));
  document.getElementById("btnPlanCheck").addEventListener("click", loadFloorplan);
  document.querySelectorAll("#tabbar .popout").forEach((el) =>
    el.addEventListener("click", (e) => {
      e.stopPropagation();   // don't also switch the main window's tab
      popOut(+el.dataset.page);
    }));
  document.getElementById("btnBrk").addEventListener("click", openBrokerage);
  document.getElementById("btnRefreshPage").addEventListener("click", () =>
    currentPanels().forEach((p) => p.state.symbol && p.refresh()));
}
// Floorplan tab: the checks run fresh each time the tab is opened or ↻ Re-check
// is pressed (a few seconds); the charts on the other tabs keep updating meanwhile.
// Its key is a string, like a stock tab's, so it has no charts and is never saved
// as the last tab.
const PLAN_PAGE = "@floorplan";
function loadFloorplan() {
  const frame = document.getElementById("planFrame");
  const btn = document.getElementById("btnPlanCheck");
  const state = document.getElementById("planState");
  if (btn.disabled) return;                 // a check is already running
  btn.disabled = true;
  state.textContent = "Checking every connection…";
  frame.onload = () => {
    btn.disabled = false;
    const doc = frame.contentDocument;
    const n = (sel) => doc?.querySelector(sel)?.textContent || "?";
    state.textContent = `Checked ${istClock()} IST · ${n(".stat.ok b")} working · ${n(".stat.fail b")} broken`;
  };
  fetchRead("/x/floorplan", { cache: "no-store" }, (r) => r.text())
    .then(([, html]) => { frame.srcdoc = html; })
    .catch((e) => { btn.disabled = false; state.textContent = "Check failed: " + e.message; });
}
// Open one page in its own native window; the main window keeps showing it too.
// Ask the backend for a native window; not under pywebview (e.g. a plain
// browser) it answers ok=false, and a browser window opens instead.
async function openNative(path, body, url, name, features) {
  const r = await postJson(path, body).catch(() => ({}));
  if (!r.ok) window.open(url, name, features);
}
async function popOut(page) {
  const title = document.querySelector(`#tab${page} .tab-name`).textContent;
  await openNative("/api/popout", { page, title }, `/?popout=${page}`, `popout${page}`, "width=1200,height=800");
}
// A page hidden from the tab bar has no charts at all: nothing is fetched,
// streamed, ticked or kept in memory for it. Its saved stocks / timeframes /
// indicators stay in CONFIG (each chart's state is a reference into it), so
// showing the tab again rebuilds the charts exactly as they were.
const PAGE_STATES = {
  1: () => CONFIG.charts, 2: () => CONFIG.manual_charts,
  3: () => CONFIG.active_up_charts, 4: () => CONFIG.active_down_charts,
  5: () => [CONFIG.watchlist_chart], 6: () => CONFIG.losers_charts,
};
function buildPage(n) {
  if (P[n].length) return [];
  const grid = document.getElementById(n === 5 ? "watchChart" : "grid" + n);
  const made = PAGE_STATES[n]().map((st) => new ChartPanel(st, grid, n === 5 ? { unfiltered: true } : undefined));
  P[n] = made;
  return made;
}
function dropPage(n) {
  P[n].forEach((p) => p.destroy());
  P[n] = [];
}
// Hide / show pages 1-6 from the tab bar ("Tabs ▾" menu). At least one stays.
function applyHiddenTabs() {
  const left = PAGES.filter((n) => !tabHidden(n)).length;
  for (const n of PAGES)
    document.getElementById("tab" + n).classList.toggle("hidden", tabHidden(n));
  document.querySelectorAll("#tabMenu input[data-page]").forEach((cb) => {
    cb.checked = !tabHidden(+cb.dataset.page);
    cb.disabled = cb.checked && left === 1;     // can't hide the last one
  });
  document.getElementById("tabPlan").classList.toggle("hidden", !!CONFIG.plan_hidden);
  document.getElementById("planShow").checked = !CONFIG.plan_hidden;
}
// Floorplan tab: hide / show from "Tabs ▾". It has no charts, so it doesn't
// count toward the "at least one tab stays" rule.
function setPlanHidden(hide) {
  CONFIG.plan_hidden = hide;
  if (hide) {
    if (activePage === PLAN_PAGE) switchPage(mainPage);   // move off it first
    document.getElementById("planFrame").srcdoc = "";   // drop the page
  }
  applyHiddenTabs();
  persist();
}
function setTabHidden(page, hide) {
  const set = new Set(CONFIG.hidden_tabs);
  if (hide) set.add(page); else set.delete(page);
  if (set.size >= PAGES.length) return applyHiddenTabs();
  CONFIG.hidden_tabs = [...set].sort();
  if (hide && activePage === page)              // move off the tab being hidden
    switchPage(TAB_ORDER.find((n) => !tabHidden(n)));
  else if (hide && mainPage === page)           // ...and don't save it as the last tab
    mainPage = TAB_ORDER.find((n) => !tabHidden(n));
  applyHiddenTabs();
  persist();
  if (hide) {
    dropPage(page);                             // no charts, no data in or out
    syncSubscriptions();                        // stop streaming its stocks
  } else {
    const made = buildPage(page);
    if (page === 5) renderWatchlist();
    tick();                                     // bring it up to date now
    leverageTick(made);
  }
  syncDefaultTf();
}
// Tabs ▾: its button toggles the menu, a click outside closes it.
function bindTabMenu() {
  const menu = document.getElementById("tabMenu");
  document.getElementById("btnTabMenu").addEventListener("click", (e) => {
    e.stopPropagation();
    menu.classList.toggle("hidden");
  });
  menu.addEventListener("click", (e) => e.stopPropagation());
  document.addEventListener("click", () => menu.classList.add("hidden"));
  menu.querySelectorAll("input[data-page]").forEach((cb) =>
    cb.addEventListener("change", () => setTabHidden(+cb.dataset.page, !cb.checked)));
  document.getElementById("planShow").addEventListener("change", (e) => setPlanHidden(!e.target.checked));
  applyHiddenTabs();
}
// One stock on 1m / 5m / 15m / 1D in a tab of its own, with indicators copied
// from the chart it was opened from. Already open: just switch to it.
// A popped-out page has no tab bar, so there the stock gets a window of its own
// and the page's charts stay where they are.
function openStockTab(symbol, name, indicators) {
  if (POPOUT_PAGE) return popOutStock(symbol, name, indicators);
  if (stockTabs.has(symbol)) return switchPage(symbol);
  const grid = document.createElement("div");
  grid.className = "grid hidden";
  document.getElementById("grids").appendChild(grid);
  const panels = STOCK_TFS.map((interval) => {
    const p = new ChartPanel({
      symbol: "", interval, indicators: JSON.parse(JSON.stringify(indicators)),
      visible_range: null, frozen: false, legend_open: false,
    }, grid, { stock: true });
    // Set after building: the symbol may come from the URL, so keep it out of innerHTML.
    p.state.symbol = symbol;
    p.showSymbol(name);
    return p;
  });
  let tab = null;
  if (!POPOUT_STOCK) {
    tab = document.createElement("button");
    tab.className = "tab";
    tab.title = `${symbol}: 1m · 5m · 15m · 1D`;
    tab.innerHTML = `<span class="tab-name"></span>` +
      `<span class="popout" title="Move to a separate window">⧉</span>` +
      `<span class="tab-close" title="Close this tab">✕</span>`;
    tab.querySelector(".tab-name").textContent = symbol;
    tab.addEventListener("click", () => switchPage(symbol));
    tab.querySelector(".popout").addEventListener("click", (e) => {
      e.stopPropagation(); popOutStock(symbol, name, panels[0].state.indicators);
    });
    tab.querySelector(".tab-close").addEventListener("click", (e) => {
      e.stopPropagation(); closeStockTab(symbol);
    });
    document.getElementById("tabbar").insertBefore(tab, document.getElementById("tabMenuWrap"));
  }
  stockTabs.set(symbol, { panels, grid, tab });
  switchPage(symbol);
  // Not logged in yet (e.g. a popout still booting): the next tick loads them.
  if (loggedIn) {
    panels.forEach((p) => p.reload(true));
    leverageTick(panels);
    rankTick(panels);
    syncSubscriptions();
  }
}
function closeStockTab(symbol) {
  const t = stockTabs.get(symbol);
  if (!t) return;
  stockTabs.delete(symbol);
  t.panels.forEach((p) => p.destroy());
  t.grid.remove();
  t.tab?.remove();
  if (activePage === symbol) switchPage(mainPage);
  syncSubscriptions();
}
// Open a stock in its own window, with the same indicators switched on; its tab
// here, if it has one, closes.
async function popOutStock(symbol, name, indicators) {
  const ind = IND.map(([k]) => k).filter((k) => indicators[k]?.enabled).join(",");
  await openNative("/api/popout", { stock: symbol, name, ind },
                   "/?" + new URLSearchParams({ stock: symbol, name: name || "", ind }),
                   `stock-${symbol}`, "width=1200,height=800");
  closeStockTab(symbol);
}
// A stock window's indicators: `base` (a chart's settings) with only the ones
// listed in the window's ?ind= switched on. No ?ind=: `base` as it is.
function popoutIndicators(base, ind) {
  if (ind === null) return base;
  const on = ind.split(",");
  return Object.fromEntries(IND.map(([k]) => [k, { ...base[k], enabled: on.includes(k) }]));
}
// Today's P&L after Zerodha charges, in its own window.
async function openBrokerage() {
  await openNative("/x/brk/open", {}, "/x/brk", "brk", "width=1000,height=640");
}
// Symbol autocomplete under a text box: type, then arrow keys + Enter or a
// click. onPick(symbol, name) gets the choice; returns pick() for a button.
function attachSuggest(inp, box, onPick) {
  let items = [];        // current suggestion list
  let active = -1;       // keyboard-highlighted row

  const hide = () => { box.classList.add("hidden"); box.innerHTML = ""; items = []; active = -1; };

  const loadInto = (sym, name) => {
    if (!sym) return;
    onPick(sym, name || "");
    inp.value = "";
    hide();
  };

  const render = () => {
    if (!items.length) { hide(); return; }
    box.innerHTML = items.map((r, i) =>
      `<div class="suggest-item ${i === active ? "active" : ""}" data-i="${i}">` +
      `<span class="s-sym">${r.symbol}</span>` +
      `<span class="s-name">${r.name || ""}</span></div>`).join("");
    box.classList.remove("hidden");
    box.querySelectorAll(".suggest-item").forEach((el) => {
      // mousedown (not click) so it fires before the input's blur hides the box.
      el.addEventListener("mousedown", (e) => {
        e.preventDefault();
        const r = items[parseInt(el.dataset.i)];
        loadInto(r.symbol, r.name);
      });
    });
  };

  const fetchSuggest = debounce(async () => {
    const q = inp.value.trim();
    if (!q) { hide(); return; }
    try {
      const j = await api(`/api/search?q=${encodeURIComponent(q)}`);
      items = j.results || [];
      active = -1;
      render();
    } catch { hide(); }
  }, 160);

  const pick = () => {
    if (active >= 0 && items[active]) loadInto(items[active].symbol, items[active].name);
    else { const sym = inp.value.trim().toUpperCase(); if (sym) loadInto(sym); }
  };

  inp.addEventListener("input", fetchSuggest);
  inp.addEventListener("focus", () => { if (inp.value.trim()) fetchSuggest(); });
  inp.addEventListener("blur", () => setTimeout(hide, 150));
  inp.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && items.length) {
      e.preventDefault(); active = (active + 1) % items.length; render();
    } else if (e.key === "ArrowUp" && items.length) {
      e.preventDefault(); active = (active - 1 + items.length) % items.length; render();
    } else if (e.key === "Enter") {
      e.preventDefault(); pick();
    } else if (e.key === "Escape") {
      hide();
    }
  });
  return pick;
}
function bindSearch() {
  const tgt = document.getElementById("searchTarget");
  const pick = attachSuggest(document.getElementById("searchSym"),
                             document.getElementById("searchSuggest"), (sym) => {
    const i = parseInt(tgt.value) || 0;
    P[2][i].setSymbol(sym);
    tgt.value = String((i + 1) % 4);   // advance to next chart for convenience
  });
  document.getElementById("btnSearch").addEventListener("click", pick);
}

