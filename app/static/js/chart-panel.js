/* ---------------- ChartPanel ---------------- */
// Room the widest line label ("VWAP UB 12345.67") takes left of the price axis.
const LINE_LABELS_PX = 122;

class ChartPanel {
  constructor(state, gridEl, { stock = false, unfiltered = stock } = {}) {
    this.state = state;          // reference into one of CONFIG's chart lists
    this.gridEl = gridEl;        // the page grid to render into
    // On a stock tab: own (unsaved) state.
    this.stock = stock;
    // Stock tabs and the watchlist: never hidden by the leverage filter, nor
    // labelled by the frozen-price check.
    this.unfiltered = unfiltered;
    this.candles = [];
    this._applying = false;      // guard: programmatic range changes
    this._suppressUntil = 0;     // ignore range events until this timestamp
    this._userAt = 0;            // last mouse/touch input on the chart
    this._initialised = false;
    this.smaSeries = [];
    this.circuits = null;        // { upper, lower, open } from /api/candles
    this._placeOnShow = null;    // goLive flag for a load that happened while hidden
    this.openLine = null;        // amber dashed price-line: today's opening price
    this.openPctLines = [];      // thin red price-lines: OPEN_PCT_LINES from the open
    this._build();
    this._createChart();
  }

  _build() {
    const el = document.createElement("div");
    el.className = "panel";
    el.innerHTML = `
      <div class="panel-head">
        <span class="sym" title="double-click to copy symbol"></span>
        <span class="lev-badge" title="Intraday (MIS) leverage — refreshed every 5 min"></span>
        <span class="new-badge">● NEW</span>
        <span class="frozen-badge">● frozen</span>
        <span class="lock-badge"></span>
        <select class="tf-select">
          ${TF.map(([k, l]) => `<option value="${k}" ${k === this.state.interval ? "selected" : ""}>${l}</option>`).join("")}
        </select>
        <div class="ind-toggles">
          ${IND.map(([k, l]) => `<button class="btn sm ind ${this.state.indicators[k]?.enabled ? "active" : ""}" data-ind="${k}">${l}</button>`).join("")}
        </div>
        <div class="spacer"></div>
        ${this.stock ? "" : `<button class="btn sm open-stock" title="Open this stock in its own tab (1m / 5m / 15m / 1D)">⊞</button>`}
        <button class="btn sm zin" title="zoom in">＋</button>
        <button class="btn sm zout" title="zoom out">－</button>
        <button class="btn sm refresh" title="refresh → live candle">⟳</button>
      </div>
      <div class="chart-wrap">
        <div class="legend">
          <div class="legend-row1">
            <span class="legend-vol">Vol —</span>
            <button class="legend-toggle" title="show/hide indicator values">▾</button>
          </div>
          <div class="legend-body"></div>
        </div>
        <div class="vol-stats"></div>
        <div class="candle-timer"></div>
        <div class="qty-badge"></div>
        <canvas class="overlay"></canvas>
      </div>`;
    this.gridEl.appendChild(el);
    this.el = el;
    this.wrap = el.querySelector(".chart-wrap");
    this.overlay = el.querySelector(".overlay");
    this.symEl = el.querySelector(".sym");
    this.rankEl = document.createElement("span");
    this.rankEl.className = "rank";
    this.showSymbol();
    this.levEl = el.querySelector(".lev-badge");
    this.lockEl = el.querySelector(".lock-badge");
    this.lev = undefined;        // MIS leverage: number, null = none, undefined = not fetched yet
    this.qtyEl = el.querySelector(".qty-badge");
    this.legendVol = el.querySelector(".legend-vol");
    this.legendBody = el.querySelector(".legend-body");
    this.legendToggle = el.querySelector(".legend-toggle");
    this.volStats = el.querySelector(".vol-stats");
    this.timerEl = el.querySelector(".candle-timer");
    this._legendOpen = !!this.state.legend_open;
    this._syncLegendOpen();
    this.legendToggle.addEventListener("click", () => {
      this._legendOpen = !this._legendOpen;
      this.state.legend_open = this._legendOpen;
      this._syncLegendOpen(); persist();
    });
    el.classList.toggle("frozen", !!this.state.frozen);

    this.tfSel = el.querySelector(".tf-select");
    this.tfSel.addEventListener("change", (e) => {
      this.setTimeframe(e.target.value);
      persist(); syncDefaultTf();
    });
    el.querySelector(".open-stock")?.addEventListener("click", () => {
      if (!this.state.symbol) return;
      openStockTab(this.state.symbol, this.symEl.querySelector("small")?.textContent || "",
                   this.state.indicators);
    });
    el.querySelectorAll(".ind").forEach((b) =>
      b.addEventListener("click", () => this._toggleInd(b.dataset.ind, b)));
    el.querySelector(".refresh").addEventListener("click", () => this.refresh());
    el.querySelector(".zin").addEventListener("click", () => this._zoom(0.7));
    el.querySelector(".zout").addEventListener("click", () => this._zoom(1.4));
    this.symEl.addEventListener("dblclick", () => this.state.symbol && copyText(this.state.symbol));
    this.wrap.addEventListener("dblclick", () => this.state.symbol && copyText(this.state.symbol));
  }

  _createChart() {
    const c = LightweightCharts.createChart(this.wrap, {
      layout: { background: { color: "#131722" }, textColor: "#d1d4dc" },
      grid: { vertLines: { color: "#1e2530" }, horzLines: { color: "#1e2530" } },
      timeScale: { timeVisible: true, secondsVisible: false, borderColor: "#2a3242" },
      // autoScale:false => the price axis is manual, so the chart can be dragged
      // UP and DOWN freely (autoScale locks vertical movement). _fitPriceOnce()
      // re-fits the range on each (re)load; double-click the axis to auto-fit.
      rightPriceScale: { borderColor: "#2a3242", autoScale: false },
      handleScale: {
        axisPressedMouseMove: { time: true, price: true },
        axisDoubleClickReset: { time: true, price: true },
        mouseWheel: true,
        pinch: true,
      },
      handleScroll: {
        mouseWheel: true,
        pressedMouseMove: true,     // drag the chart body to pan (both axes)
        horzTouchDrag: true,
        vertTouchDrag: true,
      },
      crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
      autoSize: true,
    });
    this.chart = c;
    this.candleSeries = c.addCandlestickSeries({
      upColor: "#26a69a", downColor: "#ef5350",
      borderUpColor: "#26a69a", borderDownColor: "#ef5350",
      wickUpColor: "#26a69a", wickDownColor: "#ef5350",
    });
    this.volSeries = c.addHistogramSeries({
      priceScaleId: "vol", priceFormat: { type: "volume" }, lastValueVisible: false,
    });
    c.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    this.vwapSeries = c.addLineSeries({
      color: "#ff9800", lineWidth: 1, priceLineVisible: false, lastValueVisible: false,
    });
    const band = {
      color: "#ffb74d", lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted,
      priceLineVisible: false, lastValueVisible: false,
    };
    this.vwapUpperSeries = c.addLineSeries(band);
    this.vwapLowerSeries = c.addLineSeries(band);

    // Persist zoom/scroll when the *user* moves the chart (_noteView: frozen or live).
    // New live bars and resizes shift the range too, so only count a change
    // that follows real drag/wheel/touch input on the chart.
    const markUser = (e) => { if (e.type !== "pointermove" || e.buttons) this._userAt = Date.now(); };
    ["pointerdown", "pointermove", "wheel", "touchstart", "touchmove"].forEach((t) =>
      this.wrap.addEventListener(t, markUser, { passive: true, capture: true }));
    const onRange = debounce(() => {
      if (this._applying || !this._initialised || Date.now() < this._suppressUntil) return;
      if (Date.now() - this._userAt > 1500) return;
      this._noteView();
    }, 350);
    c.timeScale().subscribeVisibleLogicalRangeChange(onRange);

    // Overlay redraw hooks.
    const redraw = () => { this._drawOverlay(); this._updateTimer(); };
    c.timeScale().subscribeVisibleLogicalRangeChange(redraw);
    // Keep the live candle middle-right (next frame, after the chart settles).
    const keep = () => { if (!this._keepRaf) this._keepRaf = requestAnimationFrame(() => { this._keepRaf = 0; this._keepLive(); }); };
    c.timeScale().subscribeVisibleLogicalRangeChange(keep);
    this._ro = new ResizeObserver(() => {
      this._sizeOverlay(); redraw(); keep();
      // Loaded while its tab was hidden: place the view now that it has a size
      // (next frame, once the chart itself has picked up the new size).
      if (this._placeOnShow != null && this.wrap.clientWidth) {
        requestAnimationFrame(() => { if (this._placeOnShow != null) this._placeView(this._placeOnShow); });
      }
    });
    this._ro.observe(this.wrap);
    this._sizeOverlay();

    // Legend values follow the crosshair (fall back to the last candle).
    c.subscribeCrosshairMove((param) => this._updateLegend(param && param.time));
  }

  _toggleInd(key, btn) {
    const ind = this.state.indicators[key] || (this.state.indicators[key] = {});
    ind.enabled = !ind.enabled;
    btn.classList.toggle("active", ind.enabled);
    persist();
    this._applyIndicators();
    this._drawOverlay();
  }

  _zoom(factor) {
    const ts = this.chart.timeScale();
    const lr = ts.getVisibleLogicalRange();
    if (!lr) return;
    const mid = (lr.from + lr.to) / 2;
    const half = ((lr.to - lr.from) / 2) * factor;
    this._applying = true;
    ts.setVisibleLogicalRange({ from: mid - half, to: mid + half });
    this._applying = false;
    // A live chart stays live (_keepLive re-centres it). A frozen one may show the
    // newest candle now: look once the chart has applied the new range.
    if (this.state.frozen) setTimeout(() => this._noteView(), 100);
    this._drawOverlay();
  }

  // Switch this chart's timeframe (saved with the chart) and reload it live.
  setTimeframe(interval) {
    this.state.interval = interval;
    this.tfSel.value = interval;
    this.state.frozen = false; this.state.visible_range = null;
    this.el.classList.remove("frozen");
    this._kiteLast = null;              // bars of another timeframe
    this.reload(true);
  }

  setSymbol(symbol, name) {
    if (symbol === this.state.symbol) return;
    this.state.symbol = symbol;
    this.state.frozen = false;          // new stock -> jump to live candle
    this.state.visible_range = null;
    this.el.classList.remove("frozen");
    this.showSymbol(name);
    this.setLeverage();                 // old stock's leverage no longer applies
    this._resetLtpClock();              // ...nor its price-freeze clock
    leverageTick([this]);               // fetch the new one now, not in 5 min
    rankTick([this]);
    this._flashNew();                   // glow + "NEW" badge so a swap is obvious
    persist();
    syncSubscriptions();                // re-point the live stream at once
    this._kiteLast = null;              // bars of another stock
    return this.reload(true);
  }

  // The chart's heading: symbol, rank (blank until setRank) and company name.
  showSymbol(name) {
    this.symEl.textContent = this.state.symbol || "—";
    this.setRank(null);                 // the old stock's rank no longer applies
    this.symEl.append(this.rankEl);
    if (name) {
      const small = document.createElement("small");
      small.textContent = small.title = name;
      this.symEl.append(" ", small);
    }
  }

  // "-12/2470" after the symbol: 12th biggest of 2470 companies. Only shown:
  // copying uses state.symbol. r: [rank, total], or null = not ranked.
  setRank(r) {
    this.rankEl.textContent = r ? `-${r[0]}/${r[1]}` : "";
    this.rankEl.title = r ? `Company size: ${r[0]} of ${r[1]} NSE companies (EQ stocks) by market cap`
      + " (1 = biggest)\nDouble-click copies the symbol only" : "";
  }

  // MIS leverage chip beside the symbol: "5.00x", "3.83x", or hidden.
  // lev: a number; null = Zerodha gave none; omitted = not fetched yet.
  setLeverage(lev) {
    this.lev = lev > 0 ? lev : lev === undefined ? undefined : null;
    this.levEl.textContent = this.lev ? `${this.lev.toFixed(2)}x` : "";
    this.updateQty();
    this.applyLevFilter();
  }

  // Qty chip: how many shares the toolbar Amount buys or shorts intraday.
  // Uses this stock's own MIS leverage (the chip beside the symbol) and its
  // live price — never the leverage filter's threshold value.
  updateQty() {
    const amt = +CONFIG.nse.trade_amount || 0;
    // Once the market closes, Kite's last price and the last candle's close can
    // differ, and both keep arriving: stay on Kite's, or the qty flips.
    const price = marketOpen(nowSec()) ? this._lastLtp : this._kiteLtp ?? this._lastLtp;
    const lev = this.lev;
    // Runs on every price change: touch the badge only where something changed.
    const q = this.qtyEl, set = (k, v) => { if (q[k] !== v) q[k] = v; };
    if (!(amt > 0 && price > 0 && lev > 0 && this.state.symbol)) {
      set("textContent", ""); set("title", "");
      return;
    }
    const thr = Math.max(0, +CONFIG.nse.trade_threshold || 0);
    const full = Math.floor((amt / price) * lev + 1e-9);
    const qty = Math.max(0, full - thr);
    set("textContent", String(qty));   // style.css puts "Qty" above it
    // Sit left of the price axis, whatever its width, and of the line labels
    // beside it ("+20%", "VWAP UB ..."), which it would cover.
    try {
      const w = this.chart?.priceScale("right").width(), right = `${w + LINE_LABELS_PX}px`;
      if (w > 0 && q.style.right !== right) q.style.right = right;
    } catch { /* chart already removed (tab closed): nothing to line up with */ }
    set("title", `Buy / short qty: (₹${INR0.format(amt)} ÷ ₹${fmtPrice(price)}) × ${lev.toFixed(2)}x`
      + ` = ${full}` + (thr ? ` − threshold ${thr}` : "")
      + ` = ${qty} shares (exposure ₹${fmtPrice(qty * price)})`);
  }

  // A stock is only shown once its leverage is known (and, with the filter on,
  // passes). One with no leverage at all — filter on or off — or that fails the
  // filter is taken out of the chart. List tabs: dropped outright, and the next
  // refresh fills the slot with the next ranked stock that qualifies. Static
  // tab: the slot goes empty but your pick is remembered, so it comes back if
  // its leverage appears or the filter is loosened. While leverage is still
  // loading the chart is kept hidden, but not dropped.
  applyLevFilter() {
    if (this.unfiltered) return;
    const pending = this.lev === undefined;
    const out = !!this.state.symbol
      && (pending || this.lev === null || !levPasses(this.lev));
    if (out && !pending && !this.gridEl.id.endsWith("2")) {
      this.clearSymbol();
      tick();
      return;
    }
    this.el.classList.toggle("lev-out", out);
  }

  // Re-fetch from Kite and jump back to the live candle (unfreezes the view).
  refresh() {
    this.state.frozen = false; this.el.classList.remove("frozen");
    persist(); this.reload(true);
  }

  // Empty this slot: the chart stays on screen but goes blank.
  clearSymbol() {
    this.state.symbol = "";
    this.state.frozen = false;
    this.state.visible_range = null;
    this.el.classList.remove("frozen");
    this.showSymbol();
    this.candles = [];
    this._candleMap = new Map();
    this._kiteLast = null;
    this.circuits = null;
    this._updateOpenLines();
    this.setLeverage();
    this._resetLtpClock();
    this._liveFrom = null;
    this.candleSeries.setData([]);
    this.volSeries.setData([]);
    this._applyIndicators();            // clears SMA/VWAP (recompute on empty data)
    this._drawOverlay();
    this._updateTimer();
    persist();
  }

  // Tear down a chart for good (closed stock tab, or a page hidden from the tab bar).
  destroy() {
    this._dead = true;
    clearTimeout(this._newTimer);
    this._ro.disconnect();
    this.chart.remove();
    this.el.remove();
  }

  // Briefly highlight this panel as freshly swapped to a different stock.
  _flashNew() {
    this.el.classList.remove("new-stock");
    void this.el.offsetWidth;           // restart the animation on rapid re-swaps
    this.el.classList.add("new-stock");
    clearTimeout(this._newTimer);
    this._newTimer = setTimeout(() => this.el.classList.remove("new-stock"), 6000);
  }

  // One bar as the candle series and the volume histogram want it.
  static ohlc({ time, open, high, low, close }) { return { time, open, high, low, close }; }

  static volPoint(c) {
    return { time: c.time, value: c.volume,
             color: c.close >= c.open ? "rgba(38,166,154,.5)" : "rgba(239,83,80,.5)" };
  }

  // The rest of ChartPanel's methods live in chart-panel-load.js / -live.js /
  // -draw.js. This puts them on the class exactly as if they were written
  // here (non-enumerable, strict mode), and refuses a name defined twice.
  static _addMethods(methods) {
    for (const name of Object.getOwnPropertyNames(methods)) {
      if (name in ChartPanel.prototype) throw new Error(`ChartPanel.${name} is defined twice`);
      Object.defineProperty(ChartPanel.prototype, name,
        { value: methods[name], writable: true, enumerable: false, configurable: true });
    }
  }
}
