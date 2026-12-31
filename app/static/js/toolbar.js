/* ---------------- filters UI ---------------- */
// "Filters": show / hide the top bar's tucked-away controls. Hidden at every start.
function bindFiltersButton() {
  const btn = document.getElementById("btnFilters");
  btn.addEventListener("click", () => {
    btn.textContent = document.body.classList.toggle("show-filters") ? "Filters ▴" : "Filters ▾";
  });
}
function bindFilters() {
  const min = document.getElementById("minPrice");
  const max = document.getElementById("maxPrice");
  const vol = document.getElementById("minVolume");
  const secs = document.getElementById("refreshSecs");
  const auto = document.getElementById("autoApply");
  const uni = document.getElementById("universe");
  const top100 = document.getElementById("showTop100");
  top100.checked = CONFIG.nse.show_top100;
  uni.value = CONFIG.nse.universe === "fno" ? "fno" : "all";
  min.value = CONFIG.nse.min_price;
  max.value = CONFIG.nse.max_price;
  vol.value = CONFIG.nse.min_volume;
  secs.value = CONFIG.nse.refresh_seconds;
  auto.checked = CONFIG.nse.auto_apply;

  const apply = async () => {
    CONFIG.nse.min_price = parseFloat(min.value) || 0;
    CONFIG.nse.max_price = parseFloat(max.value) || 100000;
    CONFIG.nse.min_volume = Math.max(0, parseInt(vol.value) || 0);
    CONFIG.nse.refresh_seconds = Math.max(5, parseInt(secs.value) || 30);
    CONFIG.nse.auto_apply = auto.checked;
    CONFIG.nse.universe = uni.value === "fno" ? "fno" : "all";
    CONFIG.nse.show_top100 = top100.checked;
    try { await saveConfigNow(); }          // persist BEFORE refetching the lists
    catch (e) { return toast("Save failed: " + e.message); }
    startPolling();
    tick();
    toast(`Applied: ${UNIVERSE_LABEL[CONFIG.nse.universe]}${top100.checked ? "" : " without the top 100"}, ₹${CONFIG.nse.min_price}–${CONFIG.nse.max_price}, vol≥${CONFIG.nse.min_volume}`);
  };
  document.getElementById("btnApply").addEventListener("click", apply);
  [min, max, vol, secs, uni, top100].forEach((el) =>
    el.addEventListener("change", () => { if (auto.checked) apply(); }));
  auto.addEventListener("change", apply);
}

/* ---------------- leverage filter ---------------- */
// Same rule as the backend's leverage filter (Rust lev_filter): off -> everything passes.
function levPasses(lev) {
  const n = CONFIG.nse;
  if (!n.lev_filter) return true;
  const want = +n.lev_value || 0;
  return n.lev_dir === "le" ? lev <= want + 1e-9 : lev >= want - 1e-9;
}
function bindLevFilter() {
  const on = document.getElementById("levOn");
  const dir = document.getElementById("levDir");
  const val = document.getElementById("levValue");
  const n = CONFIG.nse;
  const show = () => {
    on.checked = !!n.lev_filter;
    dir.textContent = n.lev_dir === "le" ? "≤" : "≥";
    val.value = (+n.lev_value || 0).toFixed(2);
  };
  show();

  // Re-cover/uncover every chart at once, then refetch the Kite lists so the
  // gainer/loser/active tabs pull in the next stocks that pass.
  const save = debounce(async () => {      // ▲▼ clicked fast: save once
    try { await saveConfigNow(); }
    catch (e) { return toast("Save failed: " + e.message); }
    tick();
  }, 400);
  const apply = () => {
    show();
    allPanels().forEach((p) => p.applyLevFilter());
    save();
  };
  const step = (d) => {
    n.lev_value = Math.max(1, Math.round(((+n.lev_value || 0) + d) * 100) / 100);
    apply();
  };
  on.addEventListener("change", () => { n.lev_filter = on.checked; apply(); });
  dir.addEventListener("click", () => { n.lev_dir = n.lev_dir === "le" ? "ge" : "le"; apply(); });
  document.getElementById("levUp").addEventListener("click", () => step(0.25));
  document.getElementById("levDown").addEventListener("click", () => step(-0.25));
  val.addEventListener("change", () => {
    const v = parseFloat(val.value);
    if (v > 0) n.lev_value = Math.round(v * 100) / 100;
    apply();
  });
}

/* ---------------- intraday amount -> qty per chart ---------------- */
function bindTradeAmount() {
  const box = document.getElementById("tradeAmt");
  const n = CONFIG.nse;
  const thrBox = document.getElementById("tradeThr");
  box.value = +n.trade_amount > 0 ? n.trade_amount : "";
  thrBox.value = +n.trade_threshold > 0 ? n.trade_threshold : "";
  const save = debounce(() => saveConfigNow().catch((e) => toast("Save failed: " + e.message)), 600);
  const changed = () => {
    allPanels().forEach((p) => p.updateQty());   // every chart's qty at once
    save();                                  // typing: save once it settles
  };
  box.addEventListener("input", () => {
    const v = parseFloat(box.value);
    n.trade_amount = v > 0 ? v : 0;
    changed();
  });
  thrBox.addEventListener("input", () => {
    const v = parseFloat(thrBox.value);
    n.trade_threshold = v > 0 ? Math.floor(v) : 0;
    changed();
  });
}

/* ---------------- new PC: restore the copied login ---------------- */
function bindRestoreModal() {
  const modal = document.getElementById("restoreModal");
  const pass = document.getElementById("restorePass");
  const go = document.getElementById("btnRestoreGo");
  const restore = async () => {
    if (!pass.value || go.disabled) return;
    go.disabled = true;
    try {
      await postJson("/api/keys/restore", { passphrase: pass.value });
      CONFIG.kite = (await api("/api/config")).kite;
      modal.classList.add("hidden");
      toast("Login details restored. Now click Login.");
      refreshAuth();
    } catch (e) { toast(e.message); }
    finally { go.disabled = false; pass.value = ""; }
  };
  go.addEventListener("click", restore);
  pass.addEventListener("keydown", (e) => { if (e.key === "Enter") restore(); });
  document.getElementById("btnRestoreSkip").addEventListener("click", () => modal.classList.add("hidden"));
}
async function offerRestore() {
  if (POPOUT) return;
  const s = await api("/api/status");
  if (!s.can_restore) return;
  document.getElementById("restoreModal").classList.remove("hidden");
  document.getElementById("restorePass").focus();
}

/* ---------------- keys modal ---------------- */
function bindKeysModal() {
  const modal = document.getElementById("keysModal");
  document.getElementById("redirectHint").textContent =
    `${location.origin}/callback`;
  document.getElementById("btnKeys").addEventListener("click", () => {
    // Pre-fill so it's obvious the credentials are already saved.
    document.getElementById("apiKey").value = CONFIG.kite?.api_key || "";
    const sec = document.getElementById("apiSecret");
    sec.value = "";
    sec.placeholder = CONFIG.kite?.has_secret ? "•••••• saved — leave blank to keep" : "";
    document.getElementById("userId").value = CONFIG.kite?.user_id || "";
    const pw = document.getElementById("userPassword");
    pw.value = "";
    pw.placeholder = CONFIG.kite?.has_password ? "•••••• saved — leave blank to keep" : "";
    const tp = document.getElementById("transferPass");
    tp.value = "";
    tp.placeholder = CONFIG.kite?.has_transfer ? "•••••• set — leave blank to keep" : "at least 8 characters";
    modal.classList.remove("hidden");
  });
  document.getElementById("btnKeysCancel").addEventListener("click", () => modal.classList.add("hidden"));
  document.getElementById("btnKeysSave").addEventListener("click", async () => {
    const api_key = document.getElementById("apiKey").value.trim();
    const api_secret = document.getElementById("apiSecret").value.trim();
    const user_id = document.getElementById("userId").value.trim();
    const password = document.getElementById("userPassword").value;
    const passphrase = document.getElementById("transferPass").value;
    if (!api_key) return toast("Enter the API key");
    try {
      // blank secret/password/user_id = keep existing
      await postJson("/api/keys", { api_key, api_secret, user_id, password, passphrase });
      CONFIG = await api("/api/config");     // refresh cached keys
      modal.classList.add("hidden");
      toast("Saved. Now click Login.");
      refreshAuth();
    } catch (e) { toast(e.message); }
  });
  document.getElementById("btnLogin").addEventListener("click", doLogin);
  document.getElementById("btnLogout").addEventListener("click", () => doLogout(false));

  // Login (2FA) modal wiring.
  document.getElementById("btnLoginCancel").addEventListener("click",
    () => document.getElementById("loginModal").classList.add("hidden"));
  document.getElementById("btnLoginKeys").addEventListener("click", () => {
    document.getElementById("loginModal").classList.add("hidden");
    document.getElementById("btnKeys").click();
  });
  document.getElementById("btnLoginGo").addEventListener("click", submitLogin);
  document.getElementById("twofa").addEventListener("keydown",
    (e) => { if (e.key === "Enter") submitLogin(); });
}

