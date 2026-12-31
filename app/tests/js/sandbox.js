// A stand-in browser for the page's scripts: loads app/static/js/*.js (in
// index.html's order) into a fresh Node VM with a minimal fake DOM and a clock
// the test controls. No network, no real chart library.
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const APP = path.resolve(__dirname, "..", "..");
const JS_DIR = path.join(APP, "static", "js");

// The script files in the order index.html loads them.
function pageScripts() {
  const html = fs.readFileSync(path.join(APP, "templates", "index.html"), "utf8");
  return [...html.matchAll(/<script src="\/static\/js\/([^"?]+)"/g)].map((m) => m[1]);
}

function fakeElement() {
  const classes = new Set();
  return {
    textContent: "", innerHTML: "", title: "", value: "", style: {}, dataset: {},
    offsetWidth: 0, clientWidth: 0, clientHeight: 0,
    classList: {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle: (c, force) => {
        const on = force === undefined ? !classes.has(c) : !!force;
        on ? classes.add(c) : classes.delete(c);
        return on;
      },
    },
    addEventListener() {}, removeEventListener() {}, appendChild() {}, append() {}, remove() {},
    querySelector: () => fakeElement(), querySelectorAll: () => [],
    getContext: () => null, getBoundingClientRect: () => ({ width: 0, height: 0 }),
  };
}

// A line / candle series that records what the chart was told.
function fakeSeries(name = "") {
  return {
    name, data: null, last: null, title: undefined, updates: 0, optionCalls: 0,
    setData(d) { this.data = d; },
    update(p) { this.last = p; this.updates++; },
    applyOptions(o) { this.optionCalls++; if ("title" in o) this.title = o.title; },
    createPriceLine: (o) => ({ options: o, applyOptions() {} }),
    removePriceLine() {},
  };
}

// Load the page's scripts. `nowMs` is the fake wall clock (ms since epoch).
function loadPage(search = "") {
  const clock = { nowMs: Date.UTC(2026, 11, 22, 4, 30) };   // Tue 10:00 IST
  const RealDate = Date;
  class FakeDate extends RealDate {
    constructor(...a) { a.length ? super(...a) : super(clock.nowMs); }
    static now() { return clock.nowMs; }
  }
  const byId = new Map();
  const document = {
    getElementById: (id) => byId.get(id) || byId.set(id, fakeElement()).get(id),
    querySelector: () => fakeElement(), querySelectorAll: () => [],
    createElement: () => fakeElement(), addEventListener() {},
    body: fakeElement(), documentElement: fakeElement(), hidden: false,
  };
  const ctx = {
    console, document, Date: FakeDate, URLSearchParams, Intl, Math, JSON,
    location: { search, origin: "http://127.0.0.1:5000" }, navigator: {},
    localStorage: { getItem: () => null, setItem() {} },
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    requestAnimationFrame: () => 0, addEventListener() {},
    fetch: () => Promise.reject(new Error("no network in tests")),
    ResizeObserver: class { observe() {} disconnect() {} },
    LightweightCharts: { LineStyle: {}, CrosshairMode: {}, PriceScaleMode: {} },
  };
  ctx.window = ctx;
  vm.createContext(ctx);
  for (const name of pageScripts()) {
    const code = fs.readFileSync(path.join(JS_DIR, name), "utf8");
    const script = new vm.Script(code, { filename: name });
    if (name === "boot.js") continue;   // compiled (syntax checked) but not run: it starts the page
    script.runInContext(ctx);
  }
  const run = (code) => vm.runInContext(code, ctx);
  return {
    ctx, run, clock,
    // Set the clock to an epoch in seconds (and the page's server-clock skew to 0).
    setNow(epoch) { clock.nowMs = epoch * 1000; run("clockSkew = 0"); },
    ChartPanel: run("ChartPanel"),
  };
}

// Epoch seconds of an IST wall-clock time.
function ist(y, mo, d, h, mi = 0, s = 0) {
  return Date.UTC(y, mo - 1, d, h, mi, s) / 1000 - 5.5 * 3600;
}

// A ChartPanel without its constructor (which builds the DOM and the real
// chart): just the state and elements the method under test uses.
function makePanel(page, { interval = "5minute", candles = [], ...extra } = {}) {
  const p = Object.create(page.ChartPanel.prototype);
  Object.assign(p, {
    state: { symbol: "SBIN", interval, indicators: {} },
    el: fakeElement(), legendVol: fakeElement(), legendBody: fakeElement(),
    legendToggle: fakeElement(), qtyEl: fakeElement(), lockEl: fakeElement(), symEl: fakeElement(), rankEl: fakeElement(), volStats: fakeElement(),
    timerEl: fakeElement(), unfiltered: false, lev: undefined, _legendOpen: false,
    candles, _candleMap: new Map(candles.map((c) => [c.time, c])),
  }, extra);
  return p;
}

module.exports = { loadPage, makePanel, fakeSeries, ist, pageScripts, JS_DIR };
