/* ---------------- watchlist (page 5) ---------------- */
// Stocks saved for later, listed beside the single chart. Adding one only
// saves it (and charts it if the chart is empty); clicking one charts it.
// Latest quote per watchlist symbol ({ltp, open, volume}) and its row, so a
// refresh updates the numbers in place instead of rebuilding the list.
let watchQuotes = {}, watchRows = {};
const fmtPrice = (v) => INR2.format(v);
// Last price, change in ₹ and % from today's open, and day volume.
function fillWatchRow(row, q) {
  const set = (cls, text, dir) => {
    const el = row.querySelector(cls);
    el.textContent = text;
    el.classList.toggle("up", dir > 0);
    el.classList.toggle("down", dir < 0);
  };
  const chg = q && q.ltp != null && q.open ? q.ltp - q.open : null;
  const sign = (v) => (v > 0 ? "+" : v < 0 ? "−" : "");
  set(".w-ltp", q?.ltp != null ? fmtPrice(q.ltp) : "—", 0);
  set(".w-chg", chg != null ? sign(chg) + fmtPrice(Math.abs(chg)) : "—", chg);
  set(".w-pct", chg != null ? sign(chg) + Math.abs(chg / q.open * 100).toFixed(2) + "%" : "—", chg);
  set(".w-vol", fmtVol(q?.volume), 0);
  row.classList.toggle("up", chg > 0);
  row.classList.toggle("down", chg < 0);
}
// Refreshed every second while the watchlist is on screen: one batched quote
// call (Zerodha allows 1/s). A slow reply skips the next beat instead of
// letting calls pile up.
let watchBusy = false;
async function watchQuoteTick() {
  if (watchBusy || !loggedIn || activePage !== 5 || !CONFIG.watchlist.length) return;
  watchBusy = true;
  let map;
  try {
    const syms = CONFIG.watchlist.map((w) => w.symbol).join(",");
    map = (await api(`/api/quotes?symbols=${encodeURIComponent(syms)}`)).quotes || {};
  } catch { return; } finally { watchBusy = false; }
  markFlow();
  Object.assign(watchQuotes, map);
  for (const [sym, q] of Object.entries(map)) if (watchRows[sym]) fillWatchRow(watchRows[sym], q);
}
function renderWatchlist() {
  const cur = P[5][0]?.state.symbol;
  watchRows = {};
  document.getElementById("watchList").replaceChildren(...CONFIG.watchlist.map(({ symbol, name }) => {
    const row = document.createElement("div");
    row.className = "watch-item" + (symbol === cur ? " active" : "");
    row.innerHTML = `<span class="s-sym"></span><span class="w-ltp"></span>` +
      `<span class="w-chg"></span><span class="w-pct"></span><span class="w-vol"></span>` +
      `<span class="watch-del" title="Remove from watchlist">✕</span>`;
    row.querySelector(".s-sym").textContent = symbol;
    row.title = name ? `${symbol} · ${name}` : symbol;   // company name on hover
    fillWatchRow(row, watchQuotes[symbol]);
    watchRows[symbol] = row;
    row.addEventListener("click", () => {
      P[5][0]?.setSymbol(symbol, name);
      renderWatchlist();
    });
    row.querySelector(".watch-del").addEventListener("click", (e) => {
      e.stopPropagation();
      CONFIG.watchlist = CONFIG.watchlist.filter((w) => w.symbol !== symbol);
      renderWatchlist();
      persist();
    });
    return row;
  }));
  document.getElementById("watchEmpty").classList.toggle("hidden", CONFIG.watchlist.length > 0);
}
function addToWatchlist(symbol, name) {
  symbol = symbol.trim().toUpperCase();
  if (!symbol) return;
  if (CONFIG.watchlist.some((w) => w.symbol === symbol)) toast(symbol + " is already in the watchlist");
  else CONFIG.watchlist.push({ symbol, name });
  if (P[5][0] && !P[5][0].state.symbol) P[5][0].setSymbol(symbol, name);
  renderWatchlist();
  persist();
  watchQuoteTick();      // its numbers now, not on the next beat
}
function bindWatchlist() {
  attachSuggest(document.getElementById("watchSym"),
                document.getElementById("watchSuggest"), addToWatchlist);
  renderWatchlist();
  setInterval(watchQuoteTick, 1000);
}

