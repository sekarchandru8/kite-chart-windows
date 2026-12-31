/* ---------------- ChartPanel: live prices ----------------
   Live ticks nudging the forming candle (redrawn at most every
   LIVE_RENDER_MS), the 30 s live refresh, and the frozen-price check.
   Methods of the ChartPanel class (chart-panel.js): ChartPanel._addMethods
   defines them on the class just like methods written inside it. */
"use strict";

ChartPanel._addMethods({
  /* ---- frozen-price check ----
     A stock whose last traded price hasn't moved for LTP_FREEZE_SECS during the
     session (circuit-locked, halted, no trades) stays on screen with a label
     ("Lower circuit" when it sits at that limit), cleared by its first price
     change. Outside 09:15-15:30 nothing counts as frozen. */
  _resetLtpClock() {
    this._lastLtp = undefined;
    this._kiteLtp = undefined;   // last price Kite itself sent (tick or poll), never a candle's close
    this._ltpChangedAt = null;   // epoch the price last moved; null = unknown
    this._checkFrozen();
    this.updateQty();
  },

  // After a full load, work out from the bars when the price last moved, so a
  // stock that was already stuck is labelled at once, not 15 min from now.
  _seedLtpClock() {
    const last = this.candles[this.candles.length - 1];
    if (!last) return;
    const p = last.close;
    const secs = INTERVAL_SECS[this.state.interval];
    let at = nowSec();                     // day/week/month bars: can't tell
    if (secs) {
      at = 0;                              // flat across all history
      for (let i = this.candles.length - 1; i >= 0; i--) {
        const c = this.candles[i];
        if (c.high !== p || c.low !== p) {   // price moved inside this bar
          at = Math.min(nowSec(), c.time - IST_OFFSET + secs);
          break;
        }
      }
    }
    this._lastLtp = p;
    this._ltpChangedAt = at;
    noteMarketMove(at);
    this._checkFrozen();
    this.updateQty();
  },

  _noteLtp(price) {
    if (price === this._lastLtp) return;
    this._lastLtp = price;
    this._ltpChangedAt = nowSec();
    noteMarketMove(this._ltpChangedAt);
    this._checkFrozen();
    this.updateQty();
  },

  _checkFrozen() {
    let label = "";
    const now = nowSec();
    if (!this.unfiltered && this.state.symbol && this._ltpChangedAt != null && marketOpen(now)) {
      const sessionStart = now - (istSecOfDay(now) - MKT_OPEN_SEC);
      // No chart has moved since 09:15 -> exchange holiday or a late start:
      // nothing is "frozen", the market just isn't trading.
      const since = Math.max(this._ltpChangedAt, sessionStart);
      if (lastMarketMove >= sessionStart && now - since >= LTP_FREEZE_SECS) {
        const c = this.circuits || {};
        const at = (limit) => limit > 0 && Math.abs(this._lastLtp - limit) < 0.005;
        const why = at(c.lower) ? "Lower circuit: no" : at(c.upper) ? "Upper circuit: no" : "No";
        label = `${why} price move since ${istClock(since).slice(0, 5)}`;
      }
    }
    if (this.lockEl.textContent !== label) this.lockEl.textContent = label;
  },

  // Fast live tick: nudge the forming (last) candle to the latest traded price
  // and add the volume traded since the previous tick.
  applyLtp(price, dayVolume) {
    if (!this.candles.length || price == null) return;
    this._tickAt = nowSec();   // live data newer than any Kite reply fetched before this
    const moved = price !== this._kiteLtp;
    this._kiteLtp = price;
    this._noteLtp(price);   // before the session gate: a move clears the label at once
    if (moved) this.updateQty();   // also when a candle's close already had this price
    const secs = INTERVAL_SECS[this.state.interval];   // intraday only
    let last = this.candles[this.candles.length - 1];
    const nowEpoch = Math.floor(nowSec());               // backend IST clock
    const lastStart = last.time - IST_OFFSET;            // true bar-start epoch

    // Session gate. Once 15:30 IST passes the chart holds the closing candle: no
    // new bars, and no rewriting a bar that has already closed. Same before 09:15
    // and at weekends. The second check covers exchange holidays: a tick can only
    // touch a bar belonging to the session we're actually in, so a stale last bar
    // from the previous trading day is left alone.
    if (!marketOpen(nowEpoch)) return;
    if (secs && istDay(lastStart) !== istDay(nowEpoch)) return;

    // Once the wall clock crosses the last bar's interval boundary, open a fresh
    // forming bar (like TradingView) instead of dumping this tick into a bar that
    // has already closed — which is what made a candle's timestamp and close price
    // diverge. Roll forward from the real bar's start so 30/60-min phase is kept
    // (those don't align to UTC-midnight boundaries). liveUpdate reconciles later.
    if (secs) {
      if (nowEpoch >= lastStart + secs) {
        const steps = Math.floor((nowEpoch - lastStart) / secs);
        const start = lastStart + steps * secs;
        if (!marketOpen(start)) return;   // boundary landed outside the session
        const bar = {
          time: start + IST_OFFSET,
          open: price, high: price, low: price, close: price,
          volume: this._takeVolume(dayVolume),
        };
        this.candles.push(bar);
        this._candleMap.set(bar.time, bar);
        this._queueLive(bar);
        return;
      }
    }

    last.close = price;
    if (price > last.high) last.high = price;
    if (price < last.low) last.low = price;
    last.volume += this._takeVolume(dayVolume);
    this._queueLive(last);
  },

  // Ticks only change the bars in memory; the chart, badges and legend are
  // redrawn at most every LIVE_RENDER_MS, and only while this panel is on
  // screen. A panel on a background page catches up when its page is opened.
  _queueLive(bar) {
    if (this._liveFrom == null || bar.time < this._liveFrom) this._liveFrom = bar.time;
    if (this._liveTimer || !currentPanels().includes(this)) return;
    this._liveTimer = setTimeout(() => { this._liveTimer = null; this._flushLive(); }, LIVE_RENDER_MS);
  },

  _flushLive() {
    if (this._liveFrom == null || this._dead) return;
    const from = this._liveFrom;
    this._liveFrom = null;
    let i = this.candles.length;
    while (i > 0 && this.candles[i - 1].time >= from) i--;
    for (const c of this.candles.slice(i)) {   // oldest first: update() needs ascending time
      this._updateBar(c);
    }
    this._updateSmaLabels();
    this._updateVwapLabels();
    this._updateLegend();
    this._renderVolStats();
    this._keepPriceInView();
    this._updateTimer();   // live price moved -> reposition the countdown
  },

  // 1 while this chart is on screen: the server fetches it ahead of charts on
  // background pages.
  _urgent() { return currentPanels().includes(this) ? 1 : 0; },

  // Live refresh that NEVER moves the viewport: only the newest bar(s) change.
  async liveUpdate() {
    if (this._dead || !this.state.symbol) return;
    if (!loggedIn || candleBackingOff()) return;   // dead session / Kite refusing: don't hammer it
    if (!this.candles.length) return this.reload(false);   // nothing loaded yet
    const sym = this.state.symbol, tf = this.state.interval;
    let data, j;
    try {
      // Only the bars from the newest one Kite already gave us (tick-built bars
      // after it get Kite's final values), merged onto what we have.
      const since = this._kiteLast != null ? `&since=${this._kiteLast}` : "";
      j = await api(this._candlesUrl(`&recent=1${since}`));
      data = j.candles;
      this.circuits = j.circuits;
      noteCandleOk();
    } catch (e) { noteCandleFail(e); return; }
    if (this._dead) return;
    // Stock or timeframe changed while waiting: this reply is for the old one.
    if (this.state.symbol !== sym || this.state.interval !== tf) return;
    const fetchedAt = j.fetched_at || 0;
    this._updateOpenLines();
    if (!data.length) return;
    markFlow();   // fresh candles received from Kite
    this._flushLive();   // chart must hold every queued tick before the merge below
    const shifted = data.map((c) => ({ ...c, time: c.time + IST_OFFSET }));
    this._kiteLast = data[data.length - 1].time;
    const lastOld = this.candles[this.candles.length - 1].time;
    if (shifted[0].time > lastOld) return this.reload(false);   // gap (e.g. PC slept): full reload
    // Bars before our last one can only be corrected with setData — e.g. a bar
    // built from ticks that has since closed, whose final OHLC/volume Kite now has.
    const pastChanged = shifted.some((c) => {
      if (c.time >= lastOld) return false;
      const o = this._candleMap.get(c.time);
      return !o || o.open !== c.open || o.high !== c.high || o.low !== c.low
        || o.close !== c.close || o.volume !== c.volume;
    });
    const first = shifted[0].time;
    const before = this.candles;
    this.candles = this.candles.filter((c) => c.time < first).concat(shifted);
    // Live ticks that arrived after Kite's reply was fetched are newer than
    // it: keep them. The forming candle keeps its tick close/high/low, and a
    // candle the ticks already opened (Kite hasn't got it yet) stays.
    if (this._tickAt != null && this._tickAt > fetchedAt) {
      const last = this.candles[this.candles.length - 1];
      const mine = this._candleMap.get(last.time);
      if (mine) {
        last.high = Math.max(last.high, mine.high);
        last.low = Math.min(last.low, mine.low);
        last.close = mine.close;
        last.volume = Math.max(last.volume, mine.volume);
      }
      for (const c of before) if (c.time > last.time) this.candles.push(c);
    }
    this._candleMap = new Map(this.candles.map((c) => [c.time, c]));
    if (pastChanged) {
      const ts = this.chart.timeScale();
      const lr = ts.getVisibleLogicalRange();   // same bar count -> same view
      this._applying = true;
      this._suppressUntil = Date.now() + 700;
      this._setSeriesData();
      if (lr) ts.setVisibleLogicalRange(lr);
      this._applying = false;
    } else {
      for (const c of shifted) {
        if (c.time < lastOld) continue;          // update() requires time >= last bar
        this._updateBar(c);
      }
    }
    this._noteLtp(this.candles[this.candles.length - 1].close);
    this._resetDayVol();       // Kite's bars are authoritative: re-base tick volume
    this._applyIndicators();   // recompute lines (does not move the time scale)
    this._keepPriceInView();
    this._drawOverlay();
    this._updateTimer();
  }
});
