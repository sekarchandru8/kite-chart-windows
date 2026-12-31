/* ---------------- indicator math ---------------- */
function sma(candles, period) {
  const out = [];
  let sum = 0;
  for (let i = 0; i < candles.length; i++) {
    sum += candles[i].close;
    if (i >= period) sum -= candles[i - period].close;
    if (i >= period - 1) out.push({ time: candles[i].time, value: sum / period });
  }
  return out;
}
/* SMA over just the last `period` closes — lets a live tick refresh the badge
   without recomputing the whole series. */
function smaLast(candles, period) {
  if (candles.length < period) return null;
  let sum = 0;
  for (let i = candles.length - period; i < candles.length; i++) sum += candles[i].close;
  return sum / period;
}
/* VWAP plus upper/lower bands at ±VWAP_BAND_MULT volume-weighted standard
   deviations of the typical price (TradingView's default band). `sd` is 0 when
   a day has a single bar (e.g. daily charts), where the bands are meaningless. */
const VWAP_BAND_MULT = 1;
function vwap(candles) {
  const out = [];
  let cumPV = 0, cumPV2 = 0, cumV = 0, day = null;
  for (const c of candles) {
    const d = Math.floor((c.time) / 86400);
    if (day === null) day = d;
    if (d !== day) { cumPV = 0; cumPV2 = 0; cumV = 0; day = d; }  // reset each day (intraday)
    const tp = (c.high + c.low + c.close) / 3;
    cumPV += tp * c.volume; cumPV2 += tp * tp * c.volume; cumV += c.volume;
    const value = cumV ? cumPV / cumV : c.close;
    const sd = cumV ? Math.sqrt(Math.max(0, cumPV2 / cumV - value * value)) : 0;
    out.push({ time: c.time, value, sd });
  }
  return out;
}
function volumeProfile(candles, bins) {
  if (!candles.length) return { rows: [], poc: null };
  let lo = Infinity, hi = -Infinity;
  for (const c of candles) { lo = Math.min(lo, c.low); hi = Math.max(hi, c.high); }
  if (hi <= lo) return { rows: [], poc: null };
  const step = (hi - lo) / bins;
  const vol = new Array(bins).fill(0);
  for (const c of candles) {
    const b0 = Math.max(0, Math.floor((c.low - lo) / step));
    const b1 = Math.min(bins - 1, Math.floor((c.high - lo) / step));
    const share = c.volume / (b1 - b0 + 1);
    for (let b = b0; b <= b1; b++) vol[b] += share;
  }
  let maxV = 0, poc = null;
  const rows = vol.map((v, i) => {
    if (v > maxV) { maxV = v; poc = lo + (i + 0.5) * step; }
    return { priceLow: lo + i * step, priceHigh: lo + (i + 1) * step, vol: v };
  });
  return { rows, poc, maxV };
}
function findFVG(candles, maxCount = 6) {
  const out = [];
  for (let i = 1; i < candles.length - 1; i++) {
    const a = candles[i - 1], c = candles[i + 1];
    if (a.high < c.low)        // bullish gap
      out.push({ type: "bull", time: a.time, top: c.low, bottom: a.high });
    else if (a.low > c.high)   // bearish gap
      out.push({ type: "bear", time: a.time, top: a.low, bottom: c.high });
  }
  return out.slice(-maxCount);
}
function findOrderBlocks(candles, maxCount = 6) {
  const out = [];
  for (let i = 1; i < candles.length; i++) {
    const p = candles[i - 1], c = candles[i];
    // bullish OB: down candle then a strong up candle closing above its high
    if (p.close < p.open && c.close > c.open && c.close > p.high)
      out.push({ type: "bull", time: p.time, top: Math.max(p.open, p.close), bottom: p.low });
    // bearish OB: up candle then a strong down candle closing below its low
    else if (p.close > p.open && c.close < c.open && c.close < p.low)
      out.push({ type: "bear", time: p.time, top: p.high, bottom: Math.min(p.open, p.close) });
  }
  return out.slice(-maxCount);
}
// Index of the latest session's first bar (bars are in ascending time).
// Scans back from the end, so live repaints cost one day's bars, not the
// whole history.
function lastDayStart(candles) {
  const lastDay = Math.floor(candles[candles.length - 1].time / 86400);
  let i = candles.length;
  while (i > 0 && Math.floor(candles[i - 1].time / 86400) === lastDay) i--;
  return i;
}
// Total volume of the latest session + % change vs the prior session's close.
function dayStats(candles) {
  if (!candles.length) return null;
  const i = lastDayStart(candles);
  let totalVol = 0;
  for (let j = i; j < candles.length; j++) totalVol += candles[j].volume;
  const prevClose = i > 0 ? candles[i - 1].close : null;   // last close before the latest day
  const lastClose = candles[candles.length - 1].close;
  const base = prevClose != null ? prevClose : candles[i].open;
  const changePct = base ? ((lastClose - base) / base) * 100 : 0;
  return { totalVol, changePct };
}

// 200K, 1M, 1.25M, 23.46M, 2.1B: up to two decimals, trailing zeros dropped.
// The threshold sits just under each unit so 999,999 reads 1M, not 1000K.
function fmtVol(v) {
  if (v == null) return "—";
  for (const [d, u] of [[1e9, "B"], [1e6, "M"], [1e3, "K"]])
    if (v >= d * 0.999995) return +(v / d).toFixed(2) + u;
  return String(Math.round(v));
}

