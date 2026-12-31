// ⊞ in a popped-out page (tabs.js): the stock opens in a new window, and the
// page's own charts stay on screen.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { loadPage } = require("./sandbox");

const IND = `{ sma: { enabled: true, periods: [10] }, vwap: { enabled: true }, volume: { enabled: false } }`;

test("⊞ in a popped-out page opens a new window and leaves the page alone", async () => {
  const p = loadPage("?popout=6");
  const sent = [];
  p.ctx.fetch = async (url, opts) => {
    sent.push([url, JSON.parse(opts.body)]);
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  };
  p.run("activePage = 6");
  await p.run(`openStockTab("SBIN", "State Bank", ${IND})`);
  assert.deepEqual(sent, [["/api/popout", { stock: "SBIN", name: "State Bank", ind: "sma,vwap" }]]);
  assert.equal(p.run("activePage"), 6);
  assert.equal(p.run("stockTabs.size"), 0);
});

test("a stock window switches on the indicators it was opened with", () => {
  const p = loadPage("?stock=SBIN");
  const got = JSON.parse(p.run(`JSON.stringify(popoutIndicators(${IND}, "volume"))`));
  assert.deepEqual(got.sma, { enabled: false, periods: [10] });
  assert.equal(got.volume.enabled, true);
  assert.equal(got.vwap.enabled, false);
});
