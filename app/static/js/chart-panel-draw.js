/* ---------------- ChartPanel: indicators and overlays ----------------
   SMA / VWAP lines and labels, open-price lines, the bar countdown,
   volume stats, the legend, and the canvas overlay (FVG, order blocks...).
   Methods of the ChartPanel class (chart-panel.js): ChartPanel._addMethods
   defines them on the class just like methods written inside it. */
"use strict";

// A series title is the value shown on the price axis. Changing it makes the
// chart do a full update, so it is re-set only when the shown text (2 decimals)
// differs; long SMAs keep the same text over many ticks.
const _seriesTitle = new WeakMap();
function setSeriesTitle(series, title) {
  if (_seriesTitle.get(series) === title) return;
  _seriesTitle.set(series, title);
  series.applyOptions({ title });
}

// Red lines this many % above and below today's opening price.
const OPEN_PCT_LINES = [20, 10, -10, -20];

ChartPanel._addMethods({
  _applyIndicators() {
    const ind = this.state.indicators;
    this._ind = { sma: [], vwap: null };   // value lookups for the legend
    // SMA (multiple periods). Reuse the line series while the period set is
    // unchanged — live refreshes then just swap in new data.
    const periods = ind.sma?.enabled ? (ind.sma.periods || [10, 20, 50, 100, 200]) : [];
    const smaKey = periods.join(",");
    if (smaKey !== this._smaKey) {
      this.smaSeries.forEach((s) => this.chart.removeSeries(s));
      this.smaSeries = [];
      this._smaKey = smaKey;
    }
    if (periods.length) {
      const colors = ["#42a5f5", "#ab47bc", "#ffee58", "#ff7043", "#26c6da"];
      periods.forEach((p, i) => {
        const color = colors[i % colors.length];
        const d = sma(this.candles, p);
        const s = this.smaSeries[i] || (this.smaSeries[i] = this.chart.addLineSeries({
          color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, title: "SMA" + p,
        }));
        s.setData(d);
        this._ind.sma.push({
          period: p, color, series: s, map: new Map(d.map((x) => [x.time, x.value])),
        });
      });
      this._updateSmaLabels();
    }
    // Volume
    this.volSeries.applyOptions({ visible: !!ind.volume?.enabled });
    // VWAP
    if (ind.vwap?.enabled) {
      const d = vwap(this.candles);
      const bands = d.filter((x) => x.sd > 0);
      this.vwapSeries.setData(d.map((x) => ({ time: x.time, value: x.value })));
      this.vwapUpperSeries.setData(bands.map((x) => ({ time: x.time, value: x.value + VWAP_BAND_MULT * x.sd })));
      this.vwapLowerSeries.setData(bands.map((x) => ({ time: x.time, value: x.value - VWAP_BAND_MULT * x.sd })));
      this._ind.vwap = new Map(d.map((x) => [x.time, x]));
      this._updateVwapLabels();
    } else {
      this.vwapSeries.setData([]);
      this.vwapUpperSeries.setData([]);
      this.vwapLowerSeries.setData([]);
    }
    this._updateLegend();
    this._renderVolStats();
  },

  // The session's opening price, and thin red lines at OPEN_PCT_LINES from it. The
  // price of each is on the price axis.
  _updateOpenLines() {
    const set = (line, price, title, color, lineStyle, lineWidth) => {
      if (!price) {
        if (line) this.candleSeries.removePriceLine(line);
        return null;
      }
      const opts = { price, color, lineWidth, lineStyle, axisLabelVisible: true, title };
      if (line) { line.applyOptions(opts); return line; }
      return this.candleSeries.createPriceLine(opts);
    };
    const c = this.circuits || {};
    // Set by the 09:00-09:08 pre-open auction, so today's shows up before 09:15
    // even though no candle has formed yet. Until then: the last session's.
    this.openLine = set(this.openLine, c.open, "OPEN", "#ffb300",
                        LightweightCharts.LineStyle.Dashed, 2);
    this.openPctLines = OPEN_PCT_LINES.map((pct, i) =>
      set(this.openPctLines[i], c.open ? c.open * (1 + pct / 100) : null,
          `${pct > 0 ? "+" : ""}${pct}%`, "#ff1744", LightweightCharts.LineStyle.Solid, 1));
  },

  // Countdown to the current bar's close, positioned below the live price.
  _updateTimer() {
    const el = this.timerEl;
    if (!el) return;
    const secs = INTERVAL_SECS[this.state.interval];
    if (!secs || !this.candles.length) { el.style.display = "none"; return; }
    const last = this.candles[this.candles.length - 1];
    // Bars are aligned to real interval boundaries; use the last bar's true
    // start (undo the IST display shift) as the anchor and roll forward.
    const anchor = last.time - IST_OFFSET;
    const now = nowSec();                        // backend IST clock
    if (!marketOpen(now)) {                      // session over: nothing is forming
      el.style.display = "block";
      el.textContent = "⏱ closed";
      el.classList.remove("ending");
      return;
    }
    const rem = secs - (((now - anchor) % secs) + secs) % secs;
    el.style.display = "block";                   // fixed to the chart's bottom-left
    el.textContent = "⏱ " + fmtCountdown(rem);
    el.classList.toggle("ending", rem <= 10);    // flash in the last 10s
  },

  // Bold total-volume + change% shown just above the volume histogram.
  _renderVolStats() {
    const st = dayStats(this.candles);
    let html = "";
    if (st) {
      const up = st.changePct >= 0;
      const col = up ? "#26a69a" : "#ef5350";
      html = `<span>Vol ${fmtVol(st.totalVol)}</span>` +
             `<span style="color:${col}">${up ? "+" : ""}${st.changePct.toFixed(2)}%</span>`;
    }
    if (html !== this._volStatsHtml) this.volStats.innerHTML = this._volStatsHtml = html;   // repaint only on change
  },

  /* ---- price badges on the SMA lines ----
     Lightweight Charts prints a series' `title` verbatim in the pane badge and only
     appends a value when lastValueVisible is on — which would also stamp five extra
     labels onto the price axis. So the value goes into the title instead, and the
     line's last point is nudged to match so the badge sits where the number says. */
  _updateSmaLabels() {
    if (!this.candles.length) return;
    const t = this.candles[this.candles.length - 1].time;
    for (const s of (this._ind?.sma || [])) {
      const v = smaLast(this.candles, s.period);
      if (v == null) { setSeriesTitle(s.series, "SMA" + s.period); continue; }
      s.map.set(t, v);
      s.series.update({ time: t, value: v });
      setSeriesTitle(s.series, `SMA${s.period} ${v.toFixed(2)}`);
    }
  },

  // Same badge trick for VWAP and its bands. VWAP is cumulative for the day,
  // so recompute it to fold a live tick into the last bar.
  _updateVwapLabels() {
    if (!this._ind?.vwap || !this.candles.length) return;
    const x = vwap(this.candles.slice(lastDayStart(this.candles))).at(-1);   // VWAP restarts each day
    this._ind.vwap.set(x.time, x);
    const lines = [
      [this.vwapSeries, "VWAP", x.value],
      [this.vwapUpperSeries, "VWAP UB", x.sd > 0 ? x.value + VWAP_BAND_MULT * x.sd : null],
      [this.vwapLowerSeries, "VWAP LB", x.sd > 0 ? x.value - VWAP_BAND_MULT * x.sd : null],
    ];
    for (const [series, name, v] of lines) {
      if (v == null) { setSeriesTitle(series, ""); continue; }
      series.update({ time: x.time, value: v });
      setSeriesTitle(series, `${name} ${v.toFixed(2)}`);
    }
  },

  /* ---- top-left legend: volume always shown, rest under the ▾ arrow ---- */
  _syncLegendOpen() {
    this.legendBody.classList.toggle("hidden", !this._legendOpen);
    this.legendToggle.textContent = this._legendOpen ? "▴" : "▾";
    if (this._legendOpen) this._updateLegend();   // a closed legend isn't kept current
  },

  _updateLegend(time) {
    // Runs on every tick and crosshair move: touch the DOM only where the text
    // changed, and skip the indicator rows while the legend is closed.
    const setVol = (text) => { if (text !== this._legendVolText) this.legendVol.textContent = this._legendVolText = text; };
    const setBody = (html) => { if (html !== this._legendHtml) this.legendBody.innerHTML = this._legendHtml = html; };
    if (!this.candles.length || !this._candleMap) { setVol("Vol —"); setBody(""); return; }
    let t = time;
    if (t == null || !this._candleMap.has(t)) t = this.candles[this.candles.length - 1].time;
    const c = this._candleMap.get(t);
    setVol("Vol " + fmtVol(c ? c.volume : null));   // always visible
    if (!this._legendOpen) return;                  // rows filled in when it opens
    const rows = [];
    for (const s of (this._ind?.sma || [])) {
      const v = s.map.get(t);
      rows.push(`<span style="color:${s.color}">SMA${s.period} ${v != null ? v.toFixed(2) : "—"}</span>`);
    }
    if (this._ind?.vwap) {
      const x = this._ind.vwap.get(t);
      const fmt = (v) => (v != null ? v.toFixed(2) : "—");
      const off = x?.sd > 0 ? VWAP_BAND_MULT * x.sd : null;
      rows.push(`<span style="color:#ffb74d">VWAP UB ${fmt(off != null ? x.value + off : null)}</span>`);
      rows.push(`<span style="color:#ff9800">VWAP ${fmt(x?.value)}</span>`);
      rows.push(`<span style="color:#ffb74d">VWAP LB ${fmt(off != null ? x.value - off : null)}</span>`);
    }
    setBody(rows.join(""));
  },

  /* ---- canvas overlay: volume profile, FVG, order blocks ---- */
  _sizeOverlay() {
    const dpr = window.devicePixelRatio || 1;
    const w = this.wrap.clientWidth, h = this.wrap.clientHeight;
    this.overlay.width = w * dpr; this.overlay.height = h * dpr;
    this.overlay.style.width = w + "px"; this.overlay.style.height = h + "px";
    this._ctx = this.overlay.getContext("2d");
    this._ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this._ow = w; this._oh = h;
  },

  _xForTime(t) {
    const x = this.chart.timeScale().timeToCoordinate(t);
    if (x !== null) return x;
    const vr = this.chart.timeScale().getVisibleRange();
    if (!vr) return null;
    if (t <= vr.from) return 0;          // off-screen left -> clamp
    return null;                          // off-screen right -> skip
  },

  // Overlay indicators (volume profile / FVG / order blocks) are computed once
  // per change of the candles, not on every scroll/zoom frame: RAM is cheap
  // here, CPU (the fan) is not.
  _memo(name, fn) {
    const c = this.candles, last = c[c.length - 1];
    const key = `${c.length}|${last.time}|${last.open}|${last.high}|${last.low}|${last.close}|${last.volume}|${c[0].time}`;
    if (this._memoKey !== key) { this._memoKey = key; this._memoVals = new Map(); }
    if (!this._memoVals.has(name)) this._memoVals.set(name, fn());
    return this._memoVals.get(name);
  },

  _drawOverlay() {
    if (!this._ctx || !this.candles.length) { this._ctx?.clearRect(0, 0, this._ow, this._oh); return; }
    const ctx = this._ctx, W = this._ow, H = this._oh;
    ctx.clearRect(0, 0, W, H);
    const ind = this.state.indicators;
    const yFor = (p) => this.candleSeries.priceToCoordinate(p);

    // Volume profile (right-anchored horizontal bars)
    if (ind.volume_profile?.enabled) {
      const bins = ind.volume_profile.bins || 24;
      const { rows, poc, maxV } = this._memo("vp" + bins, () => volumeProfile(this.candles, bins));
      const maxW = Math.min(140, W * 0.28);
      for (const r of rows) {
        const y1 = yFor(r.priceHigh), y2 = yFor(r.priceLow);
        if (y1 == null || y2 == null) continue;
        const bw = maxV ? (r.vol / maxV) * maxW : 0;
        ctx.fillStyle = "rgba(120,144,200,.28)";
        ctx.fillRect(W - bw, y1, bw, Math.max(1, y2 - y1) - 1);
      }
      if (poc != null) {
        const y = yFor(poc);
        if (y != null) {
          ctx.strokeStyle = "#f0b90b"; ctx.lineWidth = 1;
          ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(W, y); ctx.stroke();
        }
      }
    }

    const drawBox = (t, top, bottom, fill, stroke, label) => {
      const x1 = this._xForTime(t); if (x1 == null) return;
      const yT = yFor(top), yB = yFor(bottom);
      if (yT == null || yB == null) return;
      ctx.fillStyle = fill; ctx.fillRect(x1, yT, W - x1, yB - yT);
      ctx.strokeStyle = stroke; ctx.lineWidth = 1; ctx.strokeRect(x1, yT, W - x1, yB - yT);
      if (label) {
        ctx.fillStyle = stroke; ctx.font = "10px sans-serif";
        ctx.fillText(label, x1 + 3, yT + 10);
      }
    };

    if (ind.fvg?.enabled)
      for (const g of this._memo("fvg", () => findFVG(this.candles)))
        drawBox(g.time, g.top, g.bottom,
          g.type === "bull" ? "rgba(38,166,154,.14)" : "rgba(239,83,80,.14)",
          g.type === "bull" ? "rgba(38,166,154,.7)" : "rgba(239,83,80,.7)", "FVG");

    if (ind.orderblock?.enabled)
      for (const o of this._memo("ob", () => findOrderBlocks(this.candles)))
        drawBox(o.time, o.top, o.bottom,
          o.type === "bull" ? "rgba(66,165,245,.16)" : "rgba(255,152,0,.16)",
          o.type === "bull" ? "rgba(66,165,245,.85)" : "rgba(255,152,0,.85)", "OB");
  }
});
