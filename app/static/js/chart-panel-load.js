/* ---------------- ChartPanel: loading candles ----------------
   Full (re)load from Kite, where the view sits (live edge / frozen), day
   volume, and pushing bars into the candle + volume series.
   Methods of the ChartPanel class (chart-panel.js): ChartPanel._addMethods
   defines them on the class just like methods written inside it. */
"use strict";

ChartPanel._addMethods({
  async reload(goLive) {
    if (this._dead || !this.state.symbol) return;
    let data;
    try {
      const j = await api(this._candlesUrl());
      data = j.candles;
      this.circuits = j.circuits;
      noteCandleOk();
    } catch (e) {
      const sessionGone = noteCandleFail(e);
      if (!this._dead && !sessionGone) toast(`${this.state.symbol}: ${e.message}`);
      return;
    }
    if (this._dead) return;      // its stock tab was closed meanwhile
    markFlow();   // candles received from Kite
    this._updateOpenLines();

    this.candles = data.map((c) => ({ ...c, time: c.time + IST_OFFSET }));
    this._candleMap = new Map(this.candles.map((c) => [c.time, c]));
    this._kiteLast = data.length ? data[data.length - 1].time : null;   // newest bar Kite confirmed (epoch)
    this._setSeriesData();
    this._applyIndicators();
    this._seedLtpClock();

    // A chart on a hidden tab has zero size, so scroll/price fitting would
    // land wrong; do it when the tab is shown instead (see the ResizeObserver).
    this._resetDayVol();
    if (this.wrap.clientWidth) this._placeView(goLive);
    else this._placeOnShow = goLive;
    this._initialised = true;
    this._drawOverlay();
    this._updateTimer();
  },

  // Put the viewport where it belongs after a load: the saved zoom/scroll for a
  // frozen chart, otherwise the live edge; then fit the price range once.
  _placeView(goLive) {
    this._placeOnShow = null;
    this._applying = true;
    this._suppressUntil = Date.now() + 700;   // ignore the resulting range events
    if (!goLive && this.state.frozen && this.state.visible_range) {
      // A saved range the chart can't show (no bars there any more) throws:
      // show the live edge instead of leaving the view wherever it was.
      try { this.chart.timeScale().setVisibleRange(this.state.visible_range); } catch { this._goLive(); }
    } else {
      this._goLive();
    }
    this._applying = false;
    this._fitPriceOnce();
  },

  // Auto-fit the vertical price range once, then hand control back to the user.
  // We briefly flip the price scale to autoScale so it fits the new data, then
  // switch it back to manual so the chart stays freely draggable up and down.
  _fitPriceOnce() {
    const ps = this.chart.priceScale("right");
    ps.applyOptions({ autoScale: true });
    requestAnimationFrame(() => ps.applyOptions({ autoScale: false }));
  },

  // Blank space (in bars) that puts the newest candle ~70% across the pane
  // (middle-right). Worked out from the pane's pixel width, so it stays right
  // after resizes, layout changes and zoom-level changes.
  _liveOffset() {
    const ts = this.chart.timeScale();
    const w = ts.width() || this.wrap.clientWidth;
    if (!w) return null;
    return Math.max(2, Math.round((w / ts.options().barSpacing) * 0.30));
  },

  // Scroll to the live edge with the newest candle in the middle-right.
  _goLive() {
    const ts = this.chart.timeScale();
    const off = this._liveOffset();
    if (off != null) ts.applyOptions({ rightOffset: off });
    ts.scrollToRealTime();
  },

  // After the user zoomed or moved the chart: frozen only when they scrolled
  // back so far that the newest candle is off screen. With it still in view the
  // chart stays live (or is live again) and keeps following the price.
  _noteView() {
    if (this._dead) return;
    const ts = this.chart.timeScale();
    const lr = ts.getVisibleLogicalRange(), vr = ts.getVisibleRange();
    if (!lr || !vr || !this.candles.length) return;
    const newest = this.candles.length - 1;
    const frozen = newest < lr.from || newest > lr.to;
    this.state.frozen = frozen;
    this.state.visible_range = frozen ? { from: vr.from, to: vr.to } : null;
    this.el.classList.toggle("frozen", frozen);
    persist();
  },

  // The price axis is manual, so a running price can leave the pane at the top
  // or bottom and the chart looks stuck: re-fit it then (live charts only).
  _keepPriceInView() {
    if (this._applying || !this._initialised || this.state.frozen || !this.candles.length) return;
    const h = this.wrap.clientHeight;
    if (!h || Date.now() - this._userAt < 1500) return;
    const y = this.candleSeries.priceToCoordinate(this.candles[this.candles.length - 1].close);
    if (y != null && (y < 0 || y > h - this.chart.timeScale().height())) this._fitPriceOnce();
  },

  // While the chart is live (not frozen, user not touching it), pull the newest
  // candle back to the middle-right if a resize or new bar has moved it.
  _keepLive() {
    if (this._applying || !this._initialised || this.state.frozen || !this.candles.length) return;
    if (Date.now() - this._userAt < 1500) return;
    const off = this._liveOffset();
    if (off == null) return;
    const ts = this.chart.timeScale();
    if (Math.abs(ts.scrollPosition() - off) < 1 && ts.options().rightOffset === off) return;
    this._applying = true;
    this._suppressUntil = Date.now() + 700;
    ts.applyOptions({ rightOffset: off });
    ts.scrollToRealTime();
    this._applying = false;
  },

  // How much of today's traded volume the loaded candles already contain, so a
  // tick's cumulative day volume can be turned into "volume since last tick".
  // Week/month bars mix in earlier days, so they start counting from the
  // first tick instead (null = take the next tick as the baseline).
  _resetDayVol() {
    const secs = INTERVAL_SECS[this.state.interval];
    const today = istDay(Math.floor(nowSec()));
    const isToday = (c) => istDay(c.time - IST_OFFSET) === today;
    if (secs) {
      this._dayVol = this.candles.reduce((sum, c) => sum + (isToday(c) ? c.volume : 0), 0);
    } else if (this.state.interval === "day") {
      const last = this.candles[this.candles.length - 1];
      this._dayVol = last && isToday(last) ? last.volume : 0;
    } else {
      this._dayVol = null;
    }
  },

  // Volume traded since the previous tick (0 if unknown), advancing the baseline.
  _takeVolume(dayVolume) {
    if (dayVolume == null) return 0;              // LTP fallback poll: price only
    if (this._dayVol == null || dayVolume < this._dayVol) {
      this._dayVol = dayVolume;                   // first tick, or bars ran ahead
      return 0;
    }
    const delta = dayVolume - this._dayVol;
    this._dayVol = dayVolume;
    return delta;
  },

  _candlesUrl(extra = "") {
    return `/api/candles?symbol=${encodeURIComponent(this.state.symbol)}&interval=${this.state.interval}${extra}&urgent=${this._urgent()}`;
  },

  _setSeriesData() {
    this._liveFrom = null;   // full redraw covers any queued live ticks
    this.candleSeries.setData(this.candles.map(ChartPanel.ohlc));
    this.volSeries.setData(this.candles.map(ChartPanel.volPoint));
  },

  // Redraw one bar (oldest first: update() needs ascending time).
  _updateBar(c) {
    this.candleSeries.update(ChartPanel.ohlc(c));
    this.volSeries.update(ChartPanel.volPoint(c));
  }
});
