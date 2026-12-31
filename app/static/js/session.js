/* ---------------- persistence ---------------- */
// What this window last saved, per chart, so a save only sends the charts it
// actually changed. With a tab popped out two windows hold copies of the same
// charts, and resending untouched ones would undo the other window's edits.
const CHART_LISTS = ["charts", "manual_charts", "active_up_charts", "active_down_charts", "losers_charts"];
let savedJson = {};
// Settings sent whole whenever they change (chart lists go chart by chart).
const SETTINGS = ["nse", "default_tf", "hidden_tabs", "plan_hidden", "watchlist", "watchlist_chart"];
function markSaved() {
  savedJson = {};
  for (const k of SETTINGS) savedJson[k] = JSON.stringify(CONFIG[k]);
  for (const k of CHART_LISTS) savedJson[k] = CONFIG[k].map((st) => JSON.stringify(st));
}
async function saveConfigNow() {
  const body = {}, sent = {};
  for (const k of SETTINGS) {
    const now = JSON.stringify(CONFIG[k]);
    if (now !== savedJson[k]) { body[k] = CONFIG[k]; sent[k] = now; }
  }
  for (const k of CHART_LISTS) {
    const now = CONFIG[k].map((st) => JSON.stringify(st));
    const prev = savedJson[k] || [];
    if (now.some((j, i) => j !== prev[i])) {
      body[k] = CONFIG[k].map((st, i) => (now[i] !== prev[i] ? st : {}));   // {} = leave as is
      sent[k] = now;
    }
  }
  if (!POPOUT) body.active_page = mainPage;   // a popout never moves the main tab
  if (!Object.keys(body).length) return;
  await postJson("/api/config", body);
  Object.assign(savedJson, sent);
}
// A failed save is retried by the next change (what is unsaved is resent); the
// user is told once per distinct reason, not on every keystroke.
let saveFailShown = "";
const persist = debounce(() => saveConfigNow().then(() => { saveFailShown = ""; }).catch((e) => {
  if (e.message !== saveFailShown) toast("Settings not saved: " + e.message, 5000);
  saveFailShown = e.message;
}), 400);

/* ---------------- auth ---------------- */
async function refreshAuth() {
  const s = await api("/api/status");
  const wasLoggedIn = loggedIn;
  loggedIn = !!s.logged_in;
  if (loggedIn && !wasLoggedIn) {
    noteCandleOk();        // fresh session: drop any back-off from the old one
    lastSubKey = "";       // force a re-subscribe on (re)login
    leverageTick();        // don't leave the leverage chips blank for 5 min
  }
  sessionExpiresAt = s.session_expires_at || 0;
  sessionEnds = s.session_ends || "";
  if (loggedIn) autoLoggingOut = false;   // fresh session -> re-arm auto-logoff
  if (!loggedIn) setConn("off", NOT_CONNECTED);
  else if (document.getElementById("connbar").classList.contains("off"))
    setConn("stale", "Kite: connected");
  const badge = document.getElementById("authStatus");
  const loginBtn = document.getElementById("btnLogin");
  const logoutBtn = document.getElementById("btnLogout");
  logoutBtn.classList.toggle("hidden", !s.logged_in);
  loginBtn.classList.toggle("hidden", !!s.logged_in);
  if (!s.has_keys) {
    badge.textContent = "no keys"; badge.className = "pill pill-off";
    loginBtn.disabled = true;
  } else if (!s.logged_in) {
    badge.textContent = "logged out"; badge.className = "pill pill-off";
    loginBtn.disabled = false;
  } else {
    badge.textContent = "live"; badge.className = "pill pill-on";
    loginBtn.disabled = false;
  }
  updateSessionTimer();
  return s;
}

// Open the code box and, at once, send the saved User ID + password: that is
// what makes Zerodha pop the app code up on the Kite mobile app.
let loginStart = null;     // the /api/login/start call for the open code box
function doLogin() {
  if (document.getElementById("btnLogin").disabled) { toast("Save your API keys first."); return; }
  const modal = document.getElementById("loginModal");
  const inp = document.getElementById("twofa");
  const hint = document.getElementById("loginHint");
  inp.value = "";
  hint.textContent = "Sending your saved User ID & password to Zerodha…";
  modal.classList.remove("hidden");
  inp.focus();
  loginStart = postJson("/api/login/start", {}).then((j) => {
    hint.textContent = j.twofa_type === "totp"
      ? "Enter the current 6-digit code from your authenticator app."
      : "Zerodha has sent the app code to your Kite mobile app — enter it here.";
  }).catch((e) => {
    hint.textContent = e.message + " — you can still type a code and press Log in.";
  });
}

async function submitLogin() {
  const inp = document.getElementById("twofa");
  const code = inp.value.trim();
  if (!code) { toast("Enter your 2FA code"); inp.focus(); return; }
  const btn = document.getElementById("btnLoginGo");
  btn.disabled = true; btn.textContent = "Logging in…";
  try {
    if (loginStart) await loginStart;    // let the started login finish first
    await postJson("/api/login", { twofa: code });
    document.getElementById("loginModal").classList.add("hidden");
    await refreshAuth();
    toast("Logged in — " + sessionEndText(), 4000);
    tick();
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false; btn.textContent = "Log in";
  }
}

// "session until 14:30 IST", or "until 06:00 IST, when Zerodha logs everyone out".
function sessionEndText() {
  if (!sessionExpiresAt) return "session active";
  const d = new Date((sessionExpiresAt + IST_OFFSET) * 1000);
  const hhmm = String(d.getUTCHours()).padStart(2, "0") + ":" + String(d.getUTCMinutes()).padStart(2, "0");
  return sessionEnds === "zerodha" ? `until ${hhmm} IST, when Zerodha ends every login` : `session until ${hhmm} IST (8 h)`;
}

async function doLogout(auto) {
  const ended = sessionEnds;
  try {
    await postJson("/api/logout", {});
  } catch (e) {
    // The auto-logoff carries on: the server drops an ended session by itself
    // (and Zerodha its token). A manual logout that didn't reach it has NOT.
    if (!auto) return toast("Logout failed (" + e.message + ") — still logged in, try again", 5000);
  }
  loggedIn = false; sessionExpiresAt = 0;
  setConn("off", NOT_CONNECTED);
  try { await refreshAuth(); } catch { /* server unreachable: shown as not connected already */ }
  toast(auto ? (ended === "zerodha" ? "Zerodha ends every login at 06:00 IST — logged off automatically"
                                     : "Session ended (8 h) — logged off automatically")
              : "Logged out", auto ? 6000 : 1800);
}

/* ---- 8-hour session countdown + auto-logoff ---- */
function updateSessionTimer() {
  const el = document.getElementById("sessionTimer");
  if (!el) return;
  if (!loggedIn || !sessionExpiresAt) { el.classList.add("hidden"); return; }
  const rem = sessionExpiresAt - Date.now() / 1000;
  if (rem <= 0) {
    el.classList.add("hidden");
    if (!autoLoggingOut) { autoLoggingOut = true; doLogout(true); }  // fire once
    return;
  }
  el.classList.remove("hidden");
  el.textContent = "⏳ " + fmtCountdown(rem, true);
  el.title = "time left before auto-logoff: " + sessionEndText();
  el.classList.toggle("ending", rem <= 300);   // last 5 min -> red + blink
}
function startSessionTimer() {
  clearInterval(sessionTick);
  sessionTick = setInterval(updateSessionTimer, 1000);
}

