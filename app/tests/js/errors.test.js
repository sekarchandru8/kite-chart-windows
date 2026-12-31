// What the page does when a request to the app's server fails (session.js,
// chart-panel-load.js): say so, and never pretend something worked.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { loadPage, makePanel } = require("./sandbox");

const reply = (status, body) => async () => ({ ok: status < 400, status, statusText: "x", json: async () => body });
const settle = () => new Promise((r) => setImmediate(r));

function page() {
  const p = loadPage();
  p.run(`CONFIG = { nse: {}, default_tf: "5minute", hidden_tabs: [], plan_hidden: false, watchlist: [],
                    watchlist_chart: {}, charts: [], manual_charts: [], active_up_charts: [],
                    active_down_charts: [], losers_charts: [] }; markSaved();`);
  p.toast = () => p.run(`document.getElementById("toast").textContent`);
  return p;
}

test("a manual logout that didn't reach the server says so and stays logged in", async () => {
  const p = page();
  p.run("loggedIn = true; sessionExpiresAt = 1e10");
  await p.run("doLogout(false)");                       // fetch fails: no server
  assert.equal(p.run("loggedIn"), true);
  assert.match(p.toast(), /^Logout failed \(no network in tests\) — still logged in/);

  p.ctx.fetch = reply(200, { logged_in: false });        // now it works
  await p.run("doLogout(false)");
  assert.equal(p.run("loggedIn"), false);
  assert.equal(p.toast(), "Logged out");
});

test("the 8 h auto-logoff carries on even when the server can't be reached", async () => {
  const p = page();
  p.run("loggedIn = true; sessionExpiresAt = 1e10");
  await p.run("doLogout(true)");                        // logout AND the status check fail
  assert.equal(p.run("loggedIn"), false);
  assert.match(p.toast(), /logged off automatically/);
});

test("a failed settings save is shown once per reason, and again after a success", async () => {
  const p = page();
  p.ctx.setTimeout = (fn) => { fn(); return 0; };       // run the 400 ms debounce at once
  p.ctx.fetch = reply(500, { error: "disk full" });
  p.run("persist()"); await settle();
  assert.equal(p.toast(), "Settings not saved: disk full");
  p.run(`document.getElementById("toast").textContent = ""`);
  p.run("persist()"); await settle();                   // same reason: not repeated
  assert.equal(p.toast(), "");
  p.ctx.fetch = reply(200, { ok: true });
  p.run("persist()"); await settle();
  p.ctx.fetch = reply(500, { error: "disk full" });
  p.run("CONFIG.default_tf = 'day'; persist()"); await settle();
  assert.equal(p.toast(), "Settings not saved: disk full", "told again after a save worked");
});

test("a frozen chart whose saved view can't be shown goes to the live edge", () => {
  const p = page();
  const calls = [];
  const chart = {
    timeScale: () => ({ setVisibleRange() { throw new Error("Value is null"); } }),
    priceScale: () => ({ applyOptions() {} }),
  };
  const panel = makePanel(p, { chart, wrap: { clientWidth: 500 } });
  Object.assign(panel.state, { frozen: true, visible_range: { from: 1, to: 2 } });
  panel._goLive = () => calls.push("live");
  panel._fitPriceOnce = () => {};
  panel._placeView(false);
  assert.deepEqual(calls, ["live"]);
  assert.equal(panel._applying, false);
});

// A chart of 100 candles showing logical bars from..to, with the price at pixel y.
function viewPanel(p, view) {
  const chart = {
    timeScale: () => ({
      getVisibleLogicalRange: () => ({ from: view.from, to: view.to }),
      setVisibleLogicalRange(r) { Object.assign(view, r); },
      getVisibleRange: () => ({ from: 1, to: 2 }), height: () => 30,
    }),
  };
  const panel = makePanel(p, {
    chart, candles: Array.from({ length: 100 }, (_, i) => ({ time: i, close: 100 })),
    wrap: { clientWidth: 500, clientHeight: 400 }, _initialised: true, _userAt: 0,
    candleSeries: { priceToCoordinate: () => view.y },
  });
  panel._drawOverlay = () => {};
  panel.fits = 0;
  panel._fitPriceOnce = () => { panel.fits++; };
  return panel;
}

test("zooming keeps a chart live; only scrolling the newest candle off screen freezes it", () => {
  const p = page();
  const view = { from: 40, to: 125 };
  const panel = viewPanel(p, view);
  panel._zoom(1.4);
  assert.ok(!panel.state.frozen);
  panel._noteView();                              // the same by mouse wheel
  assert.equal(panel.state.frozen, false);
  assert.equal(panel.state.visible_range, null);
  Object.assign(view, { from: 10, to: 60 });      // scrolled back into history
  panel._noteView();
  assert.equal(panel.state.frozen, true);
  assert.equal(panel.el.classList.contains("frozen"), true);
  assert.equal(panel.state.visible_range.to, 2);
  Object.assign(view, { from: 50, to: 110 });     // and forward again
  panel._noteView();
  assert.equal(panel.state.frozen, false);
  assert.equal(panel.el.classList.contains("frozen"), false);
});

test("a live chart re-fits when the price leaves the pane; a frozen or in-use one doesn't", () => {
  const p = page();
  const view = { from: 40, to: 125, y: 200 };
  const panel = viewPanel(p, view);
  panel._keepPriceInView(); assert.equal(panel.fits, 0);
  view.y = 390; panel._keepPriceInView(); assert.equal(panel.fits, 1);   // under the time axis
  view.y = -5; panel._keepPriceInView(); assert.equal(panel.fits, 2);
  panel._userAt = p.clock.nowMs; panel._keepPriceInView(); assert.equal(panel.fits, 2);
  panel._userAt = 0; panel.state.frozen = true; panel._keepPriceInView(); assert.equal(panel.fits, 2);
});

test("the session messages say when and why the login ends", async () => {
  const p = page();
  const at = (h, m) => Date.UTC(2026, 11, 21, h, m) / 1000 - 5.5 * 3600;   // h:m IST as epoch seconds
  p.run(`sessionExpiresAt = ${at(14, 30)}; sessionEnds = "8h"`);
  assert.equal(p.run("sessionEndText()"), "session until 14:30 IST (8 h)");
  p.run(`sessionExpiresAt = ${at(6, 0)}; sessionEnds = "zerodha"`);
  assert.equal(p.run("sessionEndText()"), "until 06:00 IST, when Zerodha ends every login");

  p.ctx.fetch = reply(200, { logged_in: false });
  p.run("loggedIn = true");
  await p.run("doLogout(true)");                       // the countdown reached Zerodha's 06:00
  assert.equal(p.toast(), "Zerodha ends every login at 06:00 IST — logged off automatically");
  p.run(`loggedIn = true; sessionExpiresAt = ${at(14, 30)}; sessionEnds = "8h"`);
  await p.run("doLogout(true)");
  assert.equal(p.toast(), "Session ended (8 h) — logged off automatically");
});

test("a dropped connection is tried again when reading, never when sending", async () => {
  const p = page();
  let calls = 0;
  const dropped = () => Object.assign(new Error("Failed to fetch"), { name: "TypeError" });
  p.ctx.fetch = async () => {
    calls++;
    if (calls === 1) throw dropped();                                   // no reply at all
    if (calls === 2) return { ok: true, status: 200, json: async () => { throw dropped(); } };   // cut off
    return { ok: true, status: 200, json: async () => ({ x: 1 }) };
  };
  assert.equal((await p.run('api("/api/config")')).x, 1);
  assert.equal(calls, 3);
  p.ctx.fetch = async () => { calls++; throw dropped(); };
  calls = 0;
  await assert.rejects(p.run('api("/api/config")'));
  assert.equal(calls, 4, "gives up in the end");
  calls = 0;
  await assert.rejects(p.run('postJson("/api/logout", {})'));
  assert.equal(calls, 1);
});
