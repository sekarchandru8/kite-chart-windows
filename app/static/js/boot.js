/* ---------------- live RAM meter ---------------- */
// App total = Python backend + every WebView2 helper process; the bar is system-wide use.
function fmtMb(mb) { return mb >= 1024 ? (mb / 1024).toFixed(2) + " GB" : Math.round(mb) + " MB"; }
async function memTick() {
  if (document.hidden) return;          // minimised: nobody is looking at the meter
  let j;
  try { j = await (await fetch("/api/mem", { cache: "no-store" })).json(); } catch { return; }
  if (!j || j.app_mb == null) return;
  document.getElementById("memApp").textContent = fmtMb(j.app_mb);
  const pct = j.sys_total_mb ? (100 * j.sys_used_mb / j.sys_total_mb) : 0;
  const fill = document.getElementById("memBarFill");
  fill.style.width = pct.toFixed(1) + "%";
  fill.classList.toggle("warn", pct >= 75 && pct < 90);
  fill.classList.toggle("high", pct >= 90);
  document.getElementById("memSys").textContent = "sys " + Math.round(pct) + "%";
  document.getElementById("memMeter").title =
    "App RAM: " + fmtMb(j.app_mb) + "\n" +
    j.procs.map((p) => `  ${p.name} [${p.pid}]: ${fmtMb(p.mb)}`).join("\n") +
    `\n\nSystem: ${fmtMb(j.sys_used_mb)} / ${fmtMb(j.sys_total_mb)} used`;
}
function startMemMeter() {
  memTick();
  setInterval(memTick, 5000);
}

/* ---------------- boot ---------------- */
async function boot() {
  startMemMeter();                      // independent of login / config
  await syncClock();                    // before anything reads the clock
  setInterval(syncClock, 5 * 60 * 1000);
  CONFIG = await api("/api/config");
  markSaved();
  const saved = PAGES.includes(CONFIG.active_page) && !tabHidden(CONFIG.active_page)
    ? CONFIG.active_page : TAB_ORDER.find((n) => !tabHidden(n));
  activePage = mainPage = POPOUT_PAGE || saved;
  if (POPOUT) document.body.classList.add("popout-mode");
  if (POPOUT_PAGE)
    document.title = "Kite — " + document.querySelector(`#tab${POPOUT_PAGE} .tab-name`).textContent;
  if (POPOUT_STOCK) document.title = "Kite — " + POPOUT_STOCK;
  // A popout builds only its page; a stock popout builds none of pages 1-6.
  // A hidden tab builds no charts at all (see buildPage).
  const shows = (n) => !POPOUT_STOCK && (!POPOUT_PAGE || POPOUT_PAGE === n) && !tabHidden(n);
  for (const n of PAGES) if (shows(n)) buildPage(n);
  bindFiltersButton();
  bindFilters();
  bindLevFilter();
  bindTradeAmount();
  bindKeysModal();
  bindRestoreModal();
  bindNav();
  bindTabMenu();
  bindSearch();
  bindWatchlist();
  bindDefaultTf();
  switchPage(activePage);   // sets visibility
  // Stock popout: the indicators of the chart it was opened from.
  if (POPOUT_STOCK) openStockTab(POPOUT_STOCK, URL_PARAMS.get("name") || "",
                                 popoutIndicators(CONFIG.charts[0].indicators, URL_PARAMS.get("ind")));
  tick();                   // first load of every page (active page first)
  startPolling();
  startStream();            // live websocket ticks (SSE); ltp poll is the fallback
  startLtp();
  startCircuits();
  startLeverage();
  startTimers();
  startSessionTimer();
  offerRestore();
}
boot();
