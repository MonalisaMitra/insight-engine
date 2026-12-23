/* Browser sign-in for connectors ("Sign in with Tableau / Salesforce") and connection-string paste.
   Used by the wizard in app.js. Tokens never reach this page: it only receives a random reference to the saved sign-in. */
const SIGNIN = { waiting: null, timer: null };
const providerOf = (ty) => (ty.oauth === "tableau" ? "Tableau" : "Salesforce");
const browserMode = (ty) => (ty.fields.find((f) => f.key === "auth_mode") || {}).options.find((o) => o.startsWith("Sign in with"));
const usesBrowser = (ty) => (W.config.auth_mode ?? browserMode(ty)) === browserMode(ty);
const sfDomain = () => (W.sfEnv === "custom" ? (W.sfCustom || "").trim() : W.sfEnv || "login");

function methodSwitch(ty) {
  const on = usesBrowser(ty);
  return `<div class="seg2 methods"><button type="button" data-way="browser" class="${on ? "active" : ""}">Sign in</button>
    <button type="button" data-way="keys" class="${on ? "" : "active"}">${ty.oauth === "tableau" ? "Use an access token" : "Use keys or a token"}</button></div>`;
}
function bindMethodSwitch(ty, box) {
  $$("[data-way]", box).forEach((b) => (b.onclick = () => {
    stopSignIn();
    W.copyFrom = null; W.credMode = "new";
    W.config.auth_mode = b.dataset.way === "browser" ? browserMode(ty) : (ty.oauth === "tableau" ? "Personal access token" : "OAuth client credentials");
    setStatus("");
    renderForm();
  }));
}

/* Draws the sign-in panel. Returns false when the person chose the key/token form instead. */
async function renderSignIn(ty, box) {
  if (!usesBrowser(ty)) return false;
  W.config.auth_mode = browserMode(ty);
  const who = providerOf(ty), sf = ty.oauth === "salesforce";
  const signedIn = !!W.config.oauth_ref || !!W.copyFrom;
  const mine = signedIn ? [] : (await api("/api/connections?type=" + ty.id).catch(() => ({ connections: [] }))).connections
    .filter((c) => c.id !== W.editId && c.config_public.auth_mode === browserMode(ty));
  if (W.type !== ty.id || !box.isConnected) return true;
  $("#wizNext").classList.toggle("hidden", !signedIn && !(W.editId && !W.reauth));
  let st = { ready: true };
  if (sf) {
    if (!W.sfEnv) W.sfEnv = "login";
    const d = sfDomain();
    st = d ? await api("/api/oauth/salesforce?domain=" + encodeURIComponent(d)).catch((e) => ({ ready: false, error: e.message })) : { ready: false, blank: true };
    if (W.type !== ty.id || !box.isConnected || d !== sfDomain()) return true;
  }
  const needsSetup = sf && W.sfOwn && st.can_setup && !st.own && !st.error && !st.blank || sf && !st.ready && !st.blank && !st.error;
  box.innerHTML = `${methodSwitch(ty)}
    <label class="field">Connection name<input id="connName" value="${esc(W.name)}"></label>
    <div class="signin">
      ${signedIn ? `<div class="signed"><span class="tick">✓</span><div><b>Signed in with ${who}</b><div class="muted small">${esc(W.account || "Ready to choose your data")}</div></div></div>
        <button type="button" class="linkbtn" id="signAgain">Use a different account</button>`
      : `${sf ? `<div class="field-label">Where do you sign in?</div>
          <div class="env-pick" role="radiogroup" aria-label="Salesforce environment">${[["login", "Production"], ["test", "Sandbox"], ["custom", "Company address"]].map(([k, l]) =>
            `<button type="button" role="radio" aria-checked="${W.sfEnv === k}" data-env="${k}" class="${W.sfEnv === k ? "active" : ""}">${l}</button>`).join("")}</div>
          ${W.sfEnv === "custom" ? `<label class="field">Paste your Salesforce address<input id="sfCustom" value="${esc(W.sfCustom || "")}" placeholder="https://acme.my.salesforce.com" autocomplete="off"></label>
            ${st.error ? `<div class="hint err">${esc(st.error)}</div>` : ""}` : ""}` : ""}
        ${needsSetup ? setupHtml(st) : `<button type="button" class="btn primary signin-btn" id="signInBtn" ${st.ready ? "" : "disabled"}>${ty.logo ? `<span class="signin-logo"><img src="${ty.logo}" alt=""></span>` : ""}${W.editId ? "Sign in again" : `Sign in with ${who}`}</button>
        ${mine.length ? `<label class="field">Or use a sign-in you already saved<select id="savedSign"><option value="">Choose…</option>${mine.map((c) => `<option value="${c.id}">${esc(c.name)}</option>`).join("")}</select></label>` : ""}
        <p class="muted small signin-note">${sf ? "A Salesforce window opens. Sign in as usual and choose Allow. You only see the records your user can see."
          : "A Tableau window opens. Sign in as usual and approve access. No token to create, and you only see what your user can see. If you use several sites, pick the right one in that window."}</p>
        ${sf && st.ready && !st.own && st.can_setup ? `<button type="button" class="linkbtn" id="sfOwn">Doesn't work for your company? Set up your own Salesforce app</button>` : ""}`}`}
    </div>
    ${ty.oauth === "tableau" && !signedIn ? `<div class="hint">For Tableau Cloud. On your own Tableau Server, choose “Use an access token”.</div>` : ""}
    ${!SESSION.enabled ? `<div class="hint">${(SESSION.space || {}).kind === "workspace" ? `Everyone in “${esc(SESSION.space.name)}” will see the data you connect here.` : "Only you can see what you connect here, from this browser. To use it on another device, switch on accounts under <a href=\"#\" data-goto=\"admin\">Admin</a>."}</div>` : ""}`;
  bindMethodSwitch(ty, box);
  $("#connName").oninput = (e) => { W.name = e.target.value; W.nameTouched = true; };
  if ($("#savedSign")) $("#savedSign").onchange = (e) => {
    if (!e.target.value) return;
    W.copyFrom = e.target.value; W.credMode = "copy"; W.account = `From “${mine.find((c) => c.id === W.copyFrom).name}”`;
    renderForm();
  };
  $$("[data-env]", box).forEach((b) => (b.onclick = () => { stopSignIn(); W.sfEnv = b.dataset.env; setStatus(""); renderForm(); }));
  if ($("#sfCustom")) $("#sfCustom").onchange = (e) => { W.sfCustom = e.target.value; renderForm(); };
  if ($("#signInBtn")) $("#signInBtn").onclick = () => startSignIn(ty);
  if ($("#signAgain")) $("#signAgain").onclick = () => { delete W.config.oauth_ref; W.copyFrom = null; W.credMode = "new"; W.account = ""; W.reauth = true; renderForm(); };
  if ($("#sfOwn")) $("#sfOwn").onclick = () => { W.sfOwn = true; renderForm(); };
  if (needsSetup) bindSetup(ty, box, st);
  return true;
}

/* ---------------- Salesforce one-time setup */
function setupHtml(st) {
  if (!st.can_setup) return `<div class="setup"><b>One step for your admin</b><p class="small">Salesforce sign-in needs a one-time setup. Ask your Data Insights admin to open this page and finish it. After that, everyone just signs in.</p></div>`;
  return `<div class="setup"><b>One-time setup, about 5 minutes</b>
    <p class="muted small">Salesforce asks every org to approve an app before people can sign in with it. Do this once and everyone after you just signs in.</p>
    <ol class="steps">
      <li>In Salesforce open <b>Setup</b>, search <b>External Client App Manager</b>, and choose <b>New External Client App</b>. Name it Data Insights.</li>
      <li>Tick <b>Enable OAuth</b> and paste this Callback URL:
        <span class="copy-row"><code id="cbUrl">${esc(st.callback_url)}</code><button type="button" class="btn sm" id="copyCb">Copy</button></span></li>
      <li>Add two scopes: <b>Manage user data via APIs (api)</b> and <b>Perform requests at any time (refresh_token)</b>.${W.type === "salesforce" ? "" : " For Data Cloud also add <b>cdp_query_api</b>."} Create the app.</li>
      <li>Open its <b>Settings</b>, then <b>OAuth Settings</b>, <b>Consumer Key and Secret</b>, and paste both here:</li>
    </ol>
    <label class="field">Consumer Key<input id="sfKey" autocomplete="off" spellcheck="false"></label>
    <label class="field">Consumer Secret<input id="sfSecret" type="password" autocomplete="new-password"></label>
    <button type="button" class="btn primary full" id="saveApp">Save and sign in with Salesforce</button></div>`;
}
function bindSetup(ty, box) {
  if ($("#copyCb")) $("#copyCb").onclick = async () => {
    try { await navigator.clipboard.writeText($("#cbUrl").textContent); toast("Callback URL copied."); }
    catch { getSelection().selectAllChildren($("#cbUrl")); toast("Press Ctrl or Cmd + C to copy."); }
  };
  if ($("#saveApp")) $("#saveApp").onclick = async () => {
    const win = openBlank();                           // must open during the click, or the browser blocks it
    try {
      await post("/api/oauth/salesforce/app", { domain: sfDomain(), client_id: $("#sfKey").value, client_secret: $("#sfSecret").value });
    } catch (e) { win && win.close(); setStatus(esc(e.message), "err"); return; }
    W.sfOwn = false;
    startSignIn(ty, win);
  };
}

/* ---------------- sign-in window */
function openBlank() {
  const w = 560, h = 720;
  return window.open("", "ie-signin", `width=${w},height=${h},left=${Math.max(0, screenX + (outerWidth - w) / 2)},top=${Math.max(0, screenY + (outerHeight - h) / 2)}`);
}
async function startSignIn(ty, win = null) {
  win = win || openBlank();
  stopSignIn();
  setStatus("");
  try { localStorage.removeItem("ie.oauth"); } catch {}
  let url;
  try {
    ({ url } = await post(`/api/oauth/${ty.oauth}/start`, { domain: ty.oauth === "salesforce" ? sfDomain() : null, popup: !!win }));
  } catch (e) { win && win.close(); setStatus(esc(e.message), "err"); return; }
  SIGNIN.waiting = { provider: ty.oauth, type: W.type, at: Date.now() };
  if (!win) {                                          // pop-ups are blocked: use this tab and come back
    try { sessionStorage.setItem("ie.signin", JSON.stringify({ type: W.type, editId: W.editId, sfEnv: W.sfEnv, sfCustom: W.sfCustom })); } catch {}
    location.href = url;
    return;
  }
  win.location.href = url;
  const btn = $("#signInBtn") || $("#saveApp");
  if (btn) { btn.disabled = true; btn.innerHTML = `<span class="spinner"></span> Waiting for ${providerOf(ty)}…`; }
  setStatus(`Finish signing in in the ${providerOf(ty)} window. <button type="button" class="linkbtn" id="cancelSign">Cancel</button>`);
  $("#cancelSign").onclick = () => { stopSignIn(); try { win.close(); } catch {} setStatus(""); renderForm(); };
  SIGNIN.timer = setInterval(checkSignIn, 700);        // backup for browsers that don't announce storage changes
}
function stopSignIn() { clearInterval(SIGNIN.timer); SIGNIN.timer = null; SIGNIN.waiting = null; }
function takeResult() {
  try {
    const r = JSON.parse(localStorage.getItem("ie.oauth") || "null");
    if (r) localStorage.removeItem("ie.oauth");
    return r && Date.now() - r.at < 15 * 60000 ? r : null;
  } catch { return null; }
}
function checkSignIn() {
  if (!SIGNIN.waiting) return;
  const r = takeResult();
  if (!r) { if (Date.now() - SIGNIN.waiting.at > 15 * 60000) { stopSignIn(); renderForm(); } return; }
  const { type } = SIGNIN.waiting;
  stopSignIn();
  if (W.type === type && W.step === 1) applySignIn(r);
}
window.addEventListener("storage", (e) => { if (e.key === "ie.oauth" && e.newValue) checkSignIn(); });
async function applySignIn(r) {
  if (r.error) { await renderForm(); setStatus(esc(r.error), "err"); return; }
  W.config.oauth_ref = r.ref;
  W.account = r.account || "";
  W.copyFrom = null; W.credMode = "new";
  await renderForm();
  $("#wizNext").click();                               // straight on to choosing data
}
/* Back from a sign-in that used this tab */
async function resumeSignIn() {
  if (!new URLSearchParams(location.search).has("connect")) return;
  history.replaceState(null, "", "/");
  let s = null;
  try { s = JSON.parse(sessionStorage.getItem("ie.signin") || "null"); sessionStorage.removeItem("ie.signin"); } catch {}
  if (!s) return;
  const r = takeResult();
  await openWizard(s.editId, s.editId ? null : s.type);
  Object.assign(W, { sfEnv: s.sfEnv, sfCustom: s.sfCustom });
  if (r) applySignIn(r); else renderForm();
}

/* ---------------- connection string -> form fields */
function parseConnString(s) {
  s = s.trim();
  const out = {};
  const u = s.match(/^(?:jdbc:)?[a-z][\w+.-]*:\/\/(?:([^:@/]*)(?::([^@]*))?@)?([^:/?#;,]+)(?::(\d+))?(?:\/([^?#;]*))?(.*)$/i);
  const dec = (v) => { try { return decodeURIComponent(v); } catch { return v; } };
  if (u) {
    Object.assign(out, { username: u[1] && dec(u[1]), password: u[2] && dec(u[2]), host: u[3], port: u[4], database: u[5] && dec(u[5]) });
    s = u[6].replace(/[?&]/g, ";");
  }
  const keys = { server: "host", "data source": "host", host: "host", servernode: "host", address: "host", database: "database", "initial catalog": "database", dbname: "database",
    databasename: "database", service_name: "database", "user id": "username", uid: "username", user: "username", username: "username", password: "password", pwd: "password", port: "port", currentschema: "schema" };
  s.split(";").forEach((p) => {
    const i = p.indexOf("=");
    const k = i > 0 && keys[p.slice(0, i).trim().toLowerCase()];
    if (k) out[k] = p.slice(i + 1).trim();
  });
  const h = (out.host || "").replace(/^tcp:/i, "").match(/^([^,:]+)[,:](\d+)$/);
  if (h) { out.host = h[1]; out.port = h[2]; } else if (out.host) out.host = out.host.replace(/^tcp:/i, "");
  return Object.fromEntries(Object.entries(out).filter(([, v]) => v));
}
function fillFromString(s, ty) {
  const got = parseConnString(s);
  if (!got.host) return;
  const filled = ty.fields.filter((f) => got[f.key]);
  filled.forEach((f) => { W.config[f.key] = got[f.key]; const i = $(`[data-key=${f.key}]`); if (i) i.value = got[f.key]; });
  if (filled.length) { $("#connString").value = ""; $("#connString").placeholder = "Filled in below. Check it, then test."; }
}
