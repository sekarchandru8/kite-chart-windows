// Indicator maths, number formatting and the market clock (indicators.js, core.js).
// Expected values are worked out by hand from the formulas.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { loadPage, ist } = require("./sandbox");

const page = loadPage();
const f = (name) => page.run(name);
const bar = (time, o, h, l, c, v = 100) => ({ time, open: o, high: h, low: l, close: c, volume: v });
const near = (a, b, msg) => assert.ok(Math.abs(a - b) < 1e-9, `${msg ?? ""} ${a} != ${b}`);
const plain = (x) => JSON.parse(JSON.stringify(x));   // objects from the VM -> this realm

test("sma: average of the last `period` closes, starting at the period-th bar", () => {
  const cs = [1, 2, 3, 4, 5].map((c, i) => bar(i, c, c, c, c));
  assert.deepEqual(plain(f("sma")(cs, 3)), [{ time: 2, value: 2 }, { time: 3, value: 3 }, { time: 4, value: 4 }]);
  assert.deepEqual(plain(f("sma")(cs, 6)), []);
});

test("smaLast matches the last value of sma, and is null with too few bars", () => {
  const cs = [10, 11, 13, 12, 15, 14, 18].map((c, i) => bar(i, c, c, c, c));
  for (const n of [1, 3, 5, 7]) near(f("smaLast")(cs, n), f("sma")(cs, n).at(-1).value, `period ${n}`);
  assert.equal(f("smaLast")(cs, 8), null);
});

test("vwap: volume-weighted typical price with its standard deviation, reset each day", () => {
  // typical prices 10 (vol 1) and 20 (vol 3): vwap 17.5, sd sqrt(325 - 306.25) = 4.33
  const cs = [bar(0, 10, 10, 10, 10, 1), bar(60, 20, 20, 20, 20, 3), bar(86400, 30, 30, 30, 30, 5)];
  const v = f("vwap")(cs);
  near(v[0].value, 10); near(v[0].sd, 0);
  near(v[1].value, 17.5); near(v[1].sd, Math.sqrt(18.75));
  near(v[2].value, 30, "new day starts over"); near(v[2].sd, 0);
});

test("volumeProfile spreads each bar's volume over its price range; POC is the busiest bin", () => {
  const cs = [bar(0, 0, 10, 0, 5, 100), bar(1, 4, 4, 0, 1, 300)];
  const vp = f("volumeProfile")(cs, 2);           // bins [0,5) and [5,10]: 50+300, 50
  assert.deepEqual(plain(vp.rows.map((r) => r.vol)), [350, 50]);
  near(vp.poc, 2.5);
  assert.deepEqual(plain(f("volumeProfile")([], 5)), { rows: [], poc: null });
});

test("findFVG: a gap between bar i-1 and bar i+1", () => {
  // bar 0 high 10 < bar 2 low 12: bullish gap; bar 2 low 12 > bar 4 high 11: bearish gap
  const cs = [bar(0, 9, 10, 8, 10), bar(1, 11, 13, 11, 13), bar(2, 13, 14, 12, 14),
              bar(3, 13, 14, 12.5, 13), bar(4, 11, 11, 10, 10), bar(5, 12, 13, 11, 12)];
  assert.deepEqual(plain(f("findFVG")(cs)), [
    { type: "bull", time: 0, top: 12, bottom: 10 },
    { type: "bear", time: 2, top: 12, bottom: 11 },
  ]);
  assert.equal(f("findFVG")(cs, 1).length, 1);
});

test("findOrderBlocks: last opposite candle before a strong move", () => {
  const cs = [bar(0, 10, 10.5, 9, 9.5), bar(1, 9.6, 12, 9.5, 11.5),    // down, then up closing above 10.5
              bar(2, 11, 12, 10.8, 11.8), bar(3, 11.7, 11.7, 10, 10.2)]; // up, then down closing below 10.8
  assert.deepEqual(plain(f("findOrderBlocks")(cs)), [
    { type: "bull", time: 0, top: 10, bottom: 9 },
    { type: "bear", time: 2, top: 12, bottom: 11 },
  ]);
});

test("lastDayStart / dayStats: the latest session's volume and change vs the previous close", () => {
  const D = 86400;
  const cs = [bar(0, 100, 100, 100, 100, 5), bar(D, 101, 101, 101, 102, 7), bar(D + 60, 102, 103, 102, 110, 3)];
  assert.equal(f("lastDayStart")(cs), 1);
  const st = f("dayStats")(cs);
  assert.equal(st.totalVol, 10);
  near(st.changePct, 10);                                  // 100 -> 110
  near(f("dayStats")([bar(0, 50, 50, 50, 55)]).changePct, 10, "first day: vs its open");
  assert.equal(f("dayStats")([]), null);
});

test("fmtVol: K / M / B with up to two decimals", () => {
  const cases = [[null, "—"], [950, "950"], [200000, "200K"], [999999, "1M"], [1000000, "1M"],
                 [1250000, "1.25M"], [23456789, "23.46M"], [2.1e9, "2.1B"]];
  for (const [v, want] of cases) assert.equal(f("fmtVol")(v), want, String(v));
});

test("fmtCountdown: m:ss, or h:mm:ss past an hour", () => {
  assert.equal(f("fmtCountdown")(65), "1:05");
  assert.equal(f("fmtCountdown")(3725), "1:02:05");
  assert.equal(f("fmtCountdown")(5, true), "0:00:05");
  assert.equal(f("fmtCountdown")(-3), "0:00");
});

test("marketOpen: 09:15 to 15:30 IST, Monday to Friday", () => {
  const open = f("marketOpen");
  assert.equal(open(ist(2026, 12, 22, 9, 14, 59)), false);
  assert.equal(open(ist(2026, 12, 22, 9, 15)), true);
  assert.equal(open(ist(2026, 12, 22, 15, 29, 59)), true);
  assert.equal(open(ist(2026, 12, 22, 15, 30)), false);
  assert.equal(open(ist(2026, 12, 26, 11, 0)), false, "Saturday");
  assert.equal(open(ist(2026, 12, 27, 11, 0)), false, "Sunday");
  assert.equal(f("istClock")(ist(2026, 12, 22, 9, 15, 7)), "09:15:07");
});
