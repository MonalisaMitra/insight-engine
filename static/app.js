/* Data Insights powered by Halsa — app shell. Depends on render.js (rendering + charts). */
const uid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
let pinnedTable = "";
let intents = [];
let sourceTypes = [];
const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Kolkata";

/* ================================================================ utils */
function lsGet(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } }
function lsSet(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch { return false; } }
/* signed-in session: {enabled, user, can, settings} from /api/auth/me */
let SESSION = { enabled: false, user: null, can: { edit: true, admin: false, public_links: true, share_people: false } };
function me() { return SESSION.enabled ? SESSION.user : lsGet("ie.user", null); }
async function api(path, opts = {}) {
  const u = SESSION.enabled ? null : me();
  opts.headers = { ...(opts.headers || {}), ...(u ? { "X-User": u.email || u.name } : {}) };
  opts.credentials = "same-origin";
  const res = await fetch(path, opts);
  if ((res.headers.get("content-type") || "").includes("spreadsheet")) return res;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && data.auth && window.showAuthScreen) showAuthScreen("login");
    const err = new Error(data.detail || res.statusText); err.status = res.status; throw err;
  }
  return data;
}
/* POST that reads a Server-Sent Events stream: calls on[event](data) for each piece, resolves with the "done" payload.
   If streaming isn't possible (old proxy, network hiccup before anything arrived) it falls back to the plain endpoint. */
async function streamPost(path, body, on = {}, fallback = null) {
  let res, got = false;
  try {
    res = await fetch(path, { method: "POST", credentials: "same-origin", body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", Accept: "text/event-stream", ...(!SESSION.enabled && me() ? { "X-User": me().email || me().name } : {}) } });
  } catch (e) { if (fallback) return post(fallback, body); throw e; }
  if (!res.ok || !(res.headers.get("content-type") || "").includes("event-stream")) {
    const data = await res.json().catch(() => ({}));
    if (res.status === 401 && data.auth && window.showAuthScreen) showAuthScreen("login");
    if (res.status === 404 && fallback) return post(fallback, body);
    const err = new Error(data.detail || res.statusText); err.status = res.status; throw err;
  }
  const reader = res.body.getReader(), dec = new TextDecoder();
  let buf = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let cut;
      while ((cut = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, cut); buf = buf.slice(cut + 2);
        let ev = "message", data = "";
        for (const line of chunk.split("\n")) {
          if (line.startsWith("event:")) ev = line.slice(6).trim();
          else if (line.startsWith("data:")) data += line.slice(5).trim();
        }
        if (!data) continue;
        got = true;
        const payload = JSON.parse(data);
        if (ev === "done") return payload;
        if (ev === "error") { const err = new Error(payload.detail || "Something went wrong"); err.status = payload.status; throw err; }
        try { on[ev] && on[ev](payload); } catch (e) { console.warn("stream handler", e); }
      }
    }
  } catch (e) {
    if (e.status || got || !fallback) throw e;
    return post(fallback, body);
  }
  if (!got && fallback) return post(fallback, body);
  throw new Error("The connection closed before the answer was finished. Please try again.");
}
const post = (path, body, method = "POST") => api(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
function toast(msg, ms = 2600) {
  const t = $("#toast");
  t.innerHTML = msg;
  t.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), ms);
}
function openModal(html, onReady) {
  $("#modalBox").innerHTML = html;
  $("#modalBox").classList.remove("wide");
  $("#modal").classList.remove("hidden");
  $$("[data-close]", $("#modalBox")).forEach((b) => (b.onclick = closeModal));
  onReady && onReady($("#modalBox"));
}
function closeModal() { $("#modal").classList.add("hidden"); }
$("#modal").onclick = (e) => { if (e.target.id === "modal" && !$("#modal").dataset.locked) closeModal(); };
function fmtDate(ts, withTime = false) {
  if (!ts) return "–";
  const d = new Date(ts * 1000);
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) + (withTime ? " " + d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : "");
}
function ago(ms) {
  const s = (Date.now() - ms) / 1000;
  if (s < 60) return "now";
  if (s < 3600) return Math.floor(s / 60) + "m";
  if (s < 86400) return Math.floor(s / 3600) + "h";
  return Math.floor(s / 86400) + "d";
}
const ICONS = {
  mysql: ["My", "#00758f"], postgresql: ["Pg", "#336791"], mssql: ["MS", "#cc2927"], oracle: ["Or", "#c74634"], aws: ["RDS", "#ff9900"],
  sqlite: ["SQ", "#0f80cc"], db: ["DB", "#6b7280"], excel: ["XLS", "#1d6f42"], csv: ["CSV", "#475569"], xml: ["XML", "#2563eb"],
  folder: ["▤", "#d4a017"], pdf: ["PDF", "#d93025"], parquet: ["PQ", "#3b82f6"], sharepoint: ["SP", "#038387"], web: ["URL", "#6b7280"],
  tableau: ["Tb", "#e97627"], salesforce: ["SF", "#00a1e0"], multi: ["MDB", "#13756E"], unified: ["UNI", "#E39B2E"], sap_hana: ["SAP", "#0070f2"], powerbi: ["BI", "#c9a400"],
};
function iconHtml(icon, big = false) {
  const t0 = typeof icon === "object" ? icon : null;
  if (t0 && t0.logo) return `<span class="src-icon logo${big ? " big" : ""}"><img src="${t0.logo}" alt="" loading="lazy"></span>`;
  const [t, c] = t0 && t0.badge ? [t0.badge, t0.color] : ICONS[t0 ? t0.icon : icon] || ICONS.db || ["DB", "#6b7280"];
  return `<span class="src-icon${big ? " big" : ""}" style="--c:${c}">${esc(t)}</span>`;
}
const typeById = (id) => sourceTypes.find((t) => t.id === id) || { label: id, icon: id === "multi" ? "multi" : "db", fields: [] };
const typeIcon = (id) => (id === "multi" ? "multi" : typeById(id));

/* ================================================================ user, theme */
function renderUser() {
  const u = me();
  const name = u ? (u.name || u.email) : "U";
  $("#avatarBtn").textContent = (name || "U").trim()[0].toUpperCase();
  $("#avatarBtn").title = u ? `${u.name || ""} ${u.email ? "<" + u.email + ">" : ""}`.trim() : "Your profile";
}
function askProfile(force = false) {
  if (SESSION.enabled) return;     // real accounts: name and e-mail come from the signed-in user
  const u = me() || {};
  if (u.name && !force) return;
  if (!force) $("#modal").dataset.locked = "1";
  const before = u.email || u.name || "";
  openModal(`<h2>${force ? "Your profile" : "Welcome to Data Insights"}</h2>
    <p class="muted">Your name appears as <b>Created by</b> on connections, saved answers and schedules.</p>
    <form class="form" id="profForm">
      <label>Name<input name="name" required value="${esc(u.name || "")}" placeholder="Monalisa"></label>
      <label>Work e-mail<input name="email" type="email" value="${esc(u.email || "")}" placeholder="you@company.com"></label>
      <div class="modal-actions">${force ? `<button class="btn" type="button" data-close>Cancel</button>` : ""}<button class="btn primary">Continue</button></div>
    </form>`, (box) => {
    $("#profForm", box).onsubmit = async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const now = { name: fd.get("name").trim(), email: fd.get("email").trim() };
      const key = (now.email || now.name).toLowerCase();
      if (force && key !== before.toLowerCase()) { try { await post("/api/profile", { email: key }); } catch (err) { toast(esc(err.message)); return; } }
      lsSet("ie.user", now);
      announceProfile();
      if (key !== before.toLowerCase()) { location.reload(); return; }      // open this profile's own space
      delete $("#modal").dataset.locked;
      closeModal();
      renderUser();
      if ($("#welcome")) renderWelcome();
    };
  });
}
$("#avatarBtn").onclick = (e) => {
  e.stopPropagation();
  if (SESSION.enabled && window.accountMenu) return accountMenu();
  const u = me() || {};
  const pop = $("#avatarPop");
  pop.innerHTML = `<div class="pop-head"><b>${esc(u.name || "Guest")}</b><div class="muted">${esc(u.email || "")}</div></div>
    ${spaceMenuHtml()}<button type="button" id="editProf">Edit profile</button><button type="button" id="secureWs">Secure this workspace</button><button type="button" id="signOut">Sign out</button>`;
  setTimeout(() => { const b = $("#secureWs"); if (b) b.onclick = () => { pop.classList.add("hidden"); switchView("admin"); }; });
  pop.classList.toggle("hidden");
  bindSpaceMenu();
  $("#scopePop").classList.add("hidden");
  $("#editProf").onclick = () => { pop.classList.add("hidden"); askProfile(true); };
  $("#signOut").onclick = () => { localStorage.removeItem("ie.user"); announceProfile(); pop.classList.add("hidden"); renderUser(); askProfile(); };
};
$("#themeBtn").onclick = () => {
  const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  setTheme(t);
  $("#themeBtn").textContent = t === "dark" ? "☀" : "☾";
};
document.addEventListener("click", (e) => {
  if (!e.target.closest(".popover") && !e.target.closest("#scopeBtn")) $("#scopePop").classList.add("hidden");
  if (!e.target.closest(".popover") && !e.target.closest("#avatarBtn")) $("#avatarPop").classList.add("hidden");
  if (!e.target.closest(".dropdown")) $$(".dropdown .menu").forEach((m) => m.classList.add("hidden"));
});

/* ================================================================ views */
const VIEWS = ["ask", "agent", "predict", "metrics", "library", "schedules", "connections", "wizard", "admin"];
function switchView(v) {
  const nav = v === "wizard" ? "connections" : v;
  $$("#viewNav button").forEach((b) => b.classList.toggle("active", b.dataset.view === nav));
  VIEWS.forEach((x) => $(`#${x}View`).classList.toggle("hidden", x !== v));
  $("#sidebar").classList.toggle("hidden", v !== "ask");
  $("#layout").classList.toggle("no-side", v !== "ask");
  if (v === "metrics") loadMetrics();
  if (v === "library") loadLibrary();
  if (v === "schedules") loadSchedules();
  if (v === "connections") loadConnections();
  if (v === "ask") { loadSources(); refreshWelcomeChips(); }
  if (v === "agent" && window.initAgentView) initAgentView();
  if (v === "predict" && window.initPredictView) initPredictView();
  if (v === "admin" && window.initAdminView) initAdminView();
  $("#dock")?.classList.remove("open");
  $$("#dockList .dock-btn").forEach((b) => b.classList.toggle("active", v === "wizard" && b.dataset.type === W.type));
}
$$("#viewNav button").forEach((b) => (b.onclick = () => switchView(b.dataset.view)));
document.addEventListener("click", (e) => { const g = e.target.closest("[data-goto]"); if (g) { e.preventDefault(); switchView(g.dataset.goto); } });

/* ================================================================ scope pill */
async function refreshScope() {
  try {
    const s = await api("/api/scope");
    const where = s.space && s.space.kind === "workspace" ? s.space.name + " · " : "";
    $("#scopeBtn").textContent = where + (s.connections.length === s.all ? "All data · your access applied"
      : `${s.connections.length} of ${s.all} connections · ${s.tables} tables`);
    return s;
  } catch { return null; }
}
$("#scopeBtn").onclick = async (e) => {
  e.stopPropagation();
  const pop = $("#scopePop");
  if (!pop.classList.contains("hidden")) { pop.classList.add("hidden"); return; }
  const { connections } = await api("/api/connections");
  pop.innerHTML = `<div class="pop-head"><b>Data used for chat</b><div class="muted">Only these connections are searched when you ask.</div></div>
    ${connections.map((c) => `<label class="pop-row">${iconHtml(c.kind !== "single" ? c.kind : typeIcon(c.type))}<span>${esc(c.name)}</span>
      <input type="checkbox" class="switch" data-id="${c.id}" ${c.use_for_chat ? "checked" : ""}></label>`).join("") || `<div class="muted pad">No connections yet.</div>`}
    <button type="button" data-goto="connections" class="pop-link">Manage connections →</button>`;
  pop.classList.remove("hidden");
  $("#avatarPop").classList.add("hidden");
  $$("input[data-id]", pop).forEach((i) => (i.onchange = async () => {
    await post(`/api/connections/${i.dataset.id}/use`, { use_for_chat: i.checked }, "PATCH");
    refreshScope(); loadSources();
  }));
};

/* ================================================================ chat history (stored in this browser) */
let STORE = "insight-engine.chats.v1";      // one list per person and space, set in openChats()
let chats = [];
function openChats() {
  const old = STORE;
  STORE = `${old}|${spaceKey()}`;
  const legacy = lsGet(old, null);
  if (legacy) { try { if (!localStorage.getItem(STORE)) lsSet(STORE, legacy); localStorage.removeItem(old); } catch {} }
  chats = lsGet(STORE, []);
}
let currentId = null;
function saveChats() {
  for (let i = 0; i < 25; i++) {
    if (lsSet(STORE, chats.slice(0, 60))) return;
    if (chats.length <= 1) return;
    chats.pop();
  }
}
function slim(res) {
  const r = structuredClone(res);
  (r.charts || []).forEach((c) => (c.series || []).forEach((s) => { if (s.points && s.points.length > 400) s.points = s.points.slice(0, 400); }));
  if (r.table && r.table.rows.length > 60) r.table.rows = r.table.rows.slice(0, 60);
  return r;
}
const current = () => chats.find((c) => c.id === currentId);
function newChat() {
  const empty = chats.find((c) => !c.messages.length);
  if (empty) {   // reuse the unused chat, and move it to the top so it reads as the newest
    chats = [empty, ...chats.filter((c) => c !== empty)];
    empty.created = empty.updated = Date.now();
    saveChats();
    openChat(empty.id);
    return;
  }
  const c = { id: uid(), title: "New chat", created: Date.now(), updated: Date.now(), messages: [] };
  chats.unshift(c);
  saveChats();
  openChat(c.id);
}
function openChat(id) {
  currentId = id;
  const c = current();
  const thread = $("#thread");
  thread.innerHTML = "";
  if (!c || !c.messages.length) renderWelcome();
  else c.messages.forEach((m, i) => { thread.appendChild(qBubble(m.q)); thread.appendChild(answerCard(m.res, m.q, i)); });
  renderChatList();
  switchView("ask");
  thread.scrollTop = thread.scrollHeight;
}
function renderChatList() {
  const box = $("#chatList");
  box.innerHTML = "";
  const used = chats.filter((c) => c.messages.length);
  if (!used.length) { box.innerHTML = `<div class="empty">Your chats will appear here.</div>`; return; }
  for (const c of used) {
    const el = document.createElement("div");
    el.className = "chat-item" + (c.id === currentId ? " active" : "");
    el.innerHTML = `<span class="t" title="${esc(c.title)}">${esc(c.title)}</span><small>${ago(c.updated)}</small><button class="icon" title="Delete chat">✕</button>`;
    el.onclick = () => openChat(c.id);
    $("button", el).onclick = (e) => {
      e.stopPropagation();
      chats = chats.filter((x) => x.id !== c.id);
      saveChats();
      if (c.id === currentId) newChat(); else renderChatList();
    };
    box.appendChild(el);
  }
}
$("#newChat").onclick = newChat;
$("#clearChats").onclick = () => { if (confirm("Delete all chats saved in this browser?")) { chats = []; saveChats(); newChat(); } };

/* ---------------------------------------------------------------- tables in scope (sidebar) */
async function loadSources() {
  const { sources } = await api("/api/sources");
  const box = $("#sources");
  box.innerHTML = "";
  const withTables = sources.filter((s) => s.tables.length);
  if (!withTables.length) box.innerHTML = `<div class="empty">No data in scope. <a href="#" data-goto="connections">Add a connection</a>.</div>`;
  for (const s of withTables) {
    const el = document.createElement("div");
    el.className = "source";
    el.innerHTML = `<div class="source-head"><div class="source-name" title="${esc(s.name)}">${esc(s.name)}</div></div><ul></ul>`;
    const ul = $("ul", el);
    for (const t of s.tables) {
      const li = document.createElement("li");
      li.dataset.table = t.name;
      li.className = t.name === pinnedTable ? "active" : "";
      li.innerHTML = `<span>${esc(t.name)}</span><small>${t.rows.toLocaleString()}</small>`;
      li.title = `Measures: ${t.measures.join(", ") || "–"}\nDimensions: ${t.dimensions.slice(0, 8).join(", ") || "–"}\nDates: ${t.dates.join(", ") || "–"}`;
      li.onclick = () => setPinned(t.name === pinnedTable ? "" : t.name);
      ul.appendChild(li);
    }
    box.appendChild(el);
  }
  $("input[name=scope]").onchange = () => setPinned("");
}
function setPinned(name) {
  pinnedTable = name;
  $("#scopePill").textContent = name || "Auto";
  $$(".source li").forEach((li) => li.classList.toggle("active", li.dataset.table === name));
  $("input[name=scope]").checked = !name;
  refreshWelcomeChips();
}

/* ---------------------------------------------------------------- ask */
function renderWelcome() {
  const u = me();
  $("#thread").innerHTML = `<section class="welcome" id="welcome">
    <svg class="hero-pulse" viewBox="0 0 1200 160" preserveAspectRatio="none" aria-hidden="true">
      <path class="hp-base" d="M0 110 H420 L455 110 L480 40 L512 150 L540 80 L560 110 H1200"/>
      <path class="hp-run" d="M0 110 H420 L455 110 L480 40 L512 150 L540 80 L560 110 H1200"/></svg>
    <h1>${u && u.name ? `${esc(u.name.split(" ")[0])}, what` : "What"} do you want to know about the business?</h1>
    <p>Ask in plain English across every connected source. Every answer is calculated from your data and comes with what changed, why, and what looks unusual${aiInfo.enabled ? ". Switch on <b>Claude</b> for open-ended questions" : ""}.</p>
    <div class="chips" id="welcomeChips"></div>
    <section class="attention" id="homeAttention"></section>
    <div class="features">
      <button type="button" class="feature" data-goto="agent"><span class="f-ico"><svg viewBox="0 0 24 24"><path d="M3 13h4l2-6 4 12 3-8 2 2h3"/></svg></span>
        <b>Insights Agent</b><span>Runs nine models on your data and writes a decision brief with actions, owners and expected impact.</span><em>Run an investigation</em></button>
      <button type="button" class="feature" data-goto="predict"><span class="f-ico"><svg viewBox="0 0 24 24"><path d="M3 17l5-5 4 3 4-5"/><path d="M16 10l5-4" stroke-dasharray="2 2.5"/></svg></span>
        <b>Predictions</b><span>Forecasts for every metric, customers likely to spend less, and what-if scenarios such as a discount cut.</span><em>See what's next</em></button>
      <button type="button" class="feature" data-goto="metrics"><span class="f-ico"><svg viewBox="0 0 24 24"><path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/></svg></span>
        <b>Live metrics</b><span>Every measure tracked against the previous period, with what moved it and anything unusual.</span><em>Open metrics</em></button>
    </div></section>`;
  refreshWelcomeChips();
  loadHomeAttention();
}
let homeAttTries = 0;
async function loadHomeAttention() {
  const box = $("#homeAttention");
  if (!box) return;
  try {
    const r = await api("/api/metrics");
    if (!r.metrics.length && homeAttTries++ < 8) { setTimeout(loadHomeAttention, 2000); return; }   // data still loading
    renderAttention(box, r.metrics);
  } catch {}
}
async function refreshWelcomeChips() {
  const box = $("#welcomeChips");
  if (!box) return;
  const q = new URLSearchParams({ session_id: currentId || "" });
  if (pinnedTable) q.set("table", pinnedTable);
  const { suggestions } = await api("/api/suggestions?" + q);
  box.innerHTML = "";
  ["what data do you have?", ...suggestions].forEach((s) => box.appendChild(chip(s)));
}
function chip(text) {
  const b = document.createElement("button");
  b.className = "chip";
  b.type = "button";
  b.textContent = text;
  b.onclick = () => { if (!current()) newChat(); switchView("ask"); ask(text); };
  return b;
}
function qBubble(q) {
  const qb = document.createElement("div");
  qb.className = "q-bubble";
  qb.innerHTML = `<span>${esc(q)}</span>`;
  return qb;
}
async function ask(question, forceIntent = null, replace = null) {
  question = question.trim();
  if (!question) return;
  if (!current()) newChat();
  const chat = current();
  $("#welcome")?.remove();
  const thread = $("#thread");
  if (!replace) thread.appendChild(qBubble(question));
  const typing = document.createElement("div");
  typing.className = "thinking";
  typing.innerHTML = `<div class="thinking-label"><span class="beat" aria-hidden="true"></span>${aiPick === DEEP ? "Claude is running a deep analysis" : aiMode ? "Claude is analysing your data" : "Analysing your data"}</div>
    <div class="skel skel-h"></div><div class="skel-row"><div class="skel"></div><div class="skel"></div><div class="skel"></div></div><div class="skel skel-chart"></div>`;
  replace ? replace.el.replaceWith(typing) : thread.appendChild(typing);
  typing.scrollIntoView({ behavior: "smooth", block: "end" });
  try {
    const mode = forceIntent ? "auto" : aiPick === DEEP ? "deep" : aiMode ? "ai" : "auto";
    const live = liveAnswer(typing);
    const res = await streamPost("/api/ask/stream", { question, session_id: chat.id, table: pinnedTable || null, force_intent: forceIntent, mode, ai_model: pickedModel() },
      { token: (d) => live.token(d.text), step: (d) => live.step(d.question), analysis: (d) => live.analysis(d.question, d.result) }, "/api/ask");
    let idx;
    if (replace) { idx = replace.idx; chat.messages[idx] = { q: question, res: slim(res), t: Date.now() }; }
    else { chat.messages.push({ q: question, res: slim(res), t: Date.now() }); idx = chat.messages.length - 1; }
    if (chat.title === "New chat") chat.title = question.length > 60 ? question.slice(0, 57) + "…" : question;
    chat.updated = Date.now();
    chats = [chat, ...chats.filter((c) => c.id !== chat.id)];
    saveChats();
    renderChatList();
    const card = answerCard(res, question, idx);
    typing.replaceWith(card);
    card.scrollIntoView({ behavior: "smooth", block: "start" });
    addAiSummary(res, question, card, chat, idx);
  } catch (e) {
    typing.className = "answer error-card";
    typing.innerHTML = `<div class="headline">Something went wrong: ${esc(e.message)}</div><div class="muted">Please try again or rephrase your question.</div>`;
  }
}
$("#composer").onsubmit = (e) => { e.preventDefault(); const q = $("#q").value; $("#q").value = ""; ask(q); };

/* ---------------------------------------------------------------- AI layer (Claude) */
let aiInfo = { enabled: false };
let aiMode = false;
const DEEP = "__deep__";
let aiPick = "";   // "" = best model for each task · DEEP = deep analysis · otherwise a model name
try { aiMode = localStorage.getItem("ie_ai_mode") === "1"; aiPick = localStorage.getItem("ie_ai_model") || ""; } catch {}
const pickedModel = () => (aiPick && aiPick !== DEEP ? aiPick : null);
const SKIP_SUMMARY = ["help", "list_tables", "describe", "show_rows"];
/* one notice when the AI account can't be used (no credits / bad key), instead of an error on every answer */
function showAiNotice(message) {
  aiInfo.blocked = true;
  let n = $("#aiNotice");
  if (!n) {
    n = document.createElement("div");
    n.id = "aiNotice";
    n.className = "ai-notice";
    $("#composer").before(n);
  }
  const link = /credit|console\.anthropic/.test(message) ? ` <a href="https://console.anthropic.com" target="_blank" rel="noopener">Anthropic console</a> ·` : "";
  n.innerHTML = `<span><b>Claude is paused.</b> ${esc(message)} Answers still work without it.</span>
    <span class="ai-notice-actions">${link} <button type="button" class="linklike" data-retry>Retry</button> <button type="button" class="linklike" data-hide aria-label="Dismiss">✕</button></span>`;
  $("[data-hide]", n).onclick = () => n.remove();
  $("[data-retry]", n).onclick = async () => {
    n.querySelector("span").innerHTML = "<b>Checking the Claude account…</b>";
    try { aiInfo = { ...aiInfo, ...(await api("/api/ai/status?check=true")) }; } catch {}
    if (aiInfo.ok) { aiInfo.blocked = false; n.remove(); toast("Claude is working again."); }
    else showAiNotice(aiInfo.error || "The Claude account is still unavailable.");
  };
}

/* the "thinking" placeholder, filled in while the answer streams: steps Claude ran, then its words as they're written */
function liveAnswer(box) {
  let steps = null, text = null, raw = "", frame = 0;
  const ensureSteps = () => {
    if (!steps) {
      $$(".skel, .skel-row", box).forEach((e) => e.remove());
      steps = document.createElement("ol"); steps.className = "live-steps"; box.appendChild(steps);
    }
    return steps;
  };
  return {
    step(q) {
      if (text) { text.remove(); text = null; raw = ""; }
      const li = document.createElement("li"); li.className = "running";
      li.innerHTML = `<span class="ls-dot"></span><span>${esc(q)}</span><small>running…</small>`;
      ensureSteps().appendChild(li);
    },
    analysis(q, r) {
      const li = [...ensureSteps().children].reverse().find((x) => x.classList.contains("running"));
      if (!li) return;
      li.classList.replace("running", "ok");
      $("small", li).innerHTML = r && r.headline ? md(r.headline) : "done";
      if (typeof paintNumbers === "function") paintNumbers(li);
    },
    token(t) {
      if (!text) {
        $$(".skel, .skel-row", box).forEach((e) => e.remove());
        text = document.createElement("div"); text.className = "live-text md"; box.appendChild(text);
        $(".thinking-label", box).lastChild.textContent = " Claude is writing";
      }
      raw += t;
      if (!frame) frame = requestAnimationFrame(() => { frame = 0; text.innerHTML = mdBlock(raw) + '<span class="caret"></span>'; });
    },
  };
}

async function addAiSummary(res, question, card, chat, idx) {
  if (!aiInfo.enabled || aiInfo.blocked || res.ai_answer || res.ai_summary || !res.headline || !res.interpretation) return;
  if (SKIP_SUMMARY.includes(res.interpretation.intent)) return;
  setAiSummary(card, null, aiInfo.model);
  const t0 = Date.now();
  const tick = setInterval(() => { const el = $(".ai-summary .pa-wait", card); if (el) el.textContent = `Writing the insight… ${Math.round((Date.now() - t0) / 1000)}s`; }, 1000);
  try {
    let shown = false;
    const r = await Promise.race([
      streamPost("/api/ai/summary/stream", { question, result: slim(res), ai_model: pickedModel() }, {
        partial: (d) => {
          if (!d.summary && !(d.insights || []).length) return;
          if (!shown) { clearInterval(tick); shown = true; }
          setAiSummary(card, d.summary || "", d.model || aiInfo.model, d, true);
        } }, "/api/ai/summary"),
      new Promise((_, no) => setTimeout(() => no(new Error("Claude took more than a minute, so the insight was skipped. The analysis above is complete.")), 60000))]);
    const extra = { insights: r.insights || [], recommendations: r.recommendations || [], risks: r.risks || [], next_questions: r.next_questions || [] };
    clearInterval(tick);
    res.ai_summary = r.summary; res.ai_summary_model = r.model; res.ai_insight = extra;
    setAiSummary(card, r.summary, r.model, extra);
    if (chat && chat.messages[idx]) {
      Object.assign(chat.messages[idx].res, { ai_summary: r.summary, ai_summary_model: r.model, ai_insight: extra });
      saveChats();
    }
  } catch (e) {
    clearInterval(tick);
    if (e.status === 503) { $(".ai-summary", card)?.remove(); showAiNotice(e.message); }   // account problem: one notice
    else setAiError(card, e.message);
    console.warn("AI summary:", e.message);
  }
}
async function initAi() {
  try { aiInfo = await api("/api/ai/status"); } catch { aiInfo = { enabled: false }; }
  const btn = $("#aiToggle");
  if (!btn) return;
  if (!aiInfo.enabled) { btn.classList.add("hidden"); aiMode = false; return; }
  btn.classList.remove("hidden");
  if (aiInfo.blocked && aiInfo.error) showAiNotice(aiInfo.error);
  const paint = () => {
    btn.classList.toggle("on", aiMode);
    btn.title = aiMode ? `Claude chat is on (${aiInfo.model}): open-ended answers, numbers still come from your data. Click to switch off.`
                       : `Click to chat with Claude (${aiInfo.model}). When off, Claude still helps with questions the engine doesn't understand.`;
    btn.setAttribute("aria-pressed", aiMode ? "true" : "false");
    $("#q").placeholder = aiMode ? "Ask Claude anything about your data, e.g. what should I focus on this quarter?" : "Ask about your data, e.g. why did sales change last month?";
  };
  btn.onclick = () => { aiMode = !aiMode; try { localStorage.setItem("ie_ai_mode", aiMode ? "1" : "0"); } catch {} paint(); $("#q").focus(); };
  paint();
  initModelPicker(paint);
}

/* model picker: Auto (best model per task), Deep analysis, or one model for everything */
async function initModelPicker(paint) {
  const sel = $("#aiModel");
  if (!sel) return;
  const tasks = aiInfo.models || {};
  const fill = (models) => {
    const tag = (m) => [m.tools === false ? "no tools" : "", m.thinking ? "reasoning" : "", m.vision ? "vision" : ""].filter(Boolean).join(", ");
    const usable = models.filter((m) => m.tools !== false);
    sel.innerHTML =
      `<option value="">Auto (best model per task)</option>` +
      `<option value="${DEEP}">Deep analysis${tasks.deep ? " · " + esc(tasks.deep) : ""}</option>` +
      (usable.length ? `<optgroup label="Use one model for everything">${usable.map((m) =>
        `<option value="${esc(m.id)}">${esc(m.name || m.id)}</option>`).join("")}</optgroup>` : "");
    if (aiPick && ![...sel.options].some((o) => o.value === aiPick)) aiPick = "";
    sel.value = aiPick;
  };
  fill([]);
  sel.classList.remove("hidden");
  sel.title = `Auto uses: ${Object.entries(tasks).map(([t, m]) => `${t} → ${m}`).join(" · ")}`;
  sel.onchange = () => {
    aiPick = sel.value;
    try { localStorage.setItem("ie_ai_model", aiPick); } catch {}
    if (aiPick === DEEP) $("#q").placeholder = "Ask for a thorough analysis, e.g. how is the business doing and what should we do next?";
    else paint();
    $("#q").focus();
  };
  if (aiPick === DEEP) sel.onchange();
  try { fill((await api("/api/ai/models")).models || []); } catch { /* keep Auto + Deep */ }
}

/* ---------------------------------------------------------------- answer + action bar */
function answerCard(res, question, idx, opts = {}) {
  const card = renderAnswerCard(res, question, { chip, interp: (it) => interpFooter(it, question) });
  card.dataset.idx = idx ?? "";
  if (opts.noActions) return card;
  const bar = document.createElement("div");
  bar.className = "answer-actions";
  const secs = (res.elapsed_ms || 0) / 1000;
  bar.innerHTML = `
    <div class="act-row">
      <button class="act" data-act="save" type="button">Save to library</button>
      <button class="act" data-act="schedule" type="button">Send on a schedule</button>
      <div class="dropdown"><button class="act" data-act="download" type="button">Download ▾</button>
        <div class="menu hidden"><button type="button" data-dl="png">Image (PNG)</button><button type="button" data-dl="pdf">PDF</button>
          <button type="button" data-dl="csv"${res.table ? "" : " disabled"}>Data (CSV)</button><button type="button" data-dl="xlsx"${res.table ? "" : " disabled"}>Data (Excel)</button></div></div>
      <button class="act" data-act="share" type="button">Share</button>
      <button class="act icon-only" data-act="up" type="button" title="Good answer">👍</button>
      <button class="act icon-only" data-act="down" type="button" title="Not right">👎</button>
      <span class="spacer"></span>
      <button class="act icon-only speak" data-act="speak" type="button" title="Read aloud" aria-label="Read aloud">🔊</button>
    </div>
    <div class="elapsed">Answered in <b>${secs < 10 ? secs.toFixed(1) : Math.round(secs)}s</b></div>`;
  card.appendChild(bar);
  const it = res.interpretation || {};
  const title = plain(res.headline).slice(0, 120);
  $$("[data-act]", bar).forEach((b) => (b.onclick = async (e) => {
    const act = b.dataset.act;
    try {
      if (act === "save") {
        await post("/api/library", { question, title: question, table: it.table, result: res });
        b.textContent = "✓ Saved to library"; b.disabled = true; toast("Saved to your library.");
      } else if (act === "schedule") scheduleDialog(question, it.table);
      else if (act === "download") { e.stopPropagation(); b.nextElementSibling.classList.toggle("hidden"); }
      else if (act === "share" && window.openShareDialog) { openShareDialog(question, res); }
      else if (act === "share") {
        const s = await post("/api/share", { question, title: question, result: res });
        const url = location.origin + s.path;
        try { await navigator.clipboard.writeText(url); } catch {}
        openModal(`<h2>Share this insight</h2><p class="muted">Anyone with the link can view this answer as a read-only snapshot.</p>
          <div class="row"><input readonly value="${esc(url)}" id="shareUrl"><button class="btn primary" type="button" id="copyShare">Copy</button></div>
          <div class="modal-actions"><a class="btn" href="${esc(url)}" target="_blank" rel="noopener">Open</a><button class="btn" type="button" data-close>Done</button></div>`,
          (box) => { $("#copyShare", box).onclick = async () => { $("#shareUrl", box).select(); try { await navigator.clipboard.writeText(url); } catch { document.execCommand("copy"); } toast("Link copied."); }; });
      } else if (act === "up" || act === "down") {
        await post("/api/rating", { question, masked: it.masked || "", intent: it.intent || "", rating: act === "up" ? 1 : -1 }).catch(() => {});
        $$(".icon-only[data-act=up], .icon-only[data-act=down]", bar).forEach((x) => x.classList.toggle("on", x === b));
        if (act === "up") toast("Thanks. I'll remember that this was understood correctly.");
        else { toast("Sorry about that. Pick what you meant below."); $(".fix-btn", card)?.click(); }
      } else if (act === "speak") speak(res, b);
    } catch (err) { toast(esc(err.message)); }
  }));
  $$("[data-dl]", bar).forEach((b) => (b.onclick = () => { b.parentElement.classList.add("hidden"); download(b.dataset.dl, res, card, title || question); }));
  return card;
}

function interpFooter(it, question) {
  const f = document.createElement("footer");
  f.className = "interp";
  f.innerHTML = interpText(it) + `<span title="What the model saw after replacing your column/table/value names with placeholders">model input: <code>${esc(it.masked)}</code></span>
    <button class="linkbtn fix-btn" type="button">Fix interpretation</button>`;
  $(".fix-btn", f).onclick = () => {
    const sel = document.createElement("select");
    sel.innerHTML = `<option value="">What did you mean?</option>` + intents.map((i) => `<option value="${i.id}">${esc(i.label)}</option>`).join("");
    sel.onchange = async () => {
      if (!sel.value) return;
      sel.disabled = true;
      await post("/api/feedback", { question, masked: it.masked, intent: sel.value }).catch(() => {});
      const card = f.closest(".answer");
      const idx = card.dataset.idx === "" ? null : Number(card.dataset.idx);
      if (idx === null) { toast("Learned. Ask it again in chat to see the new answer."); return; }
      ask(question, sel.value, { el: card, idx });
    };
    $(".fix-btn", f).replaceWith(sel);
    sel.focus();
  };
  return f;
}

function speak(res, btn) {
  const parts = [res.ai_answer || res.headline, res.ai_summary || "", ...((res.pulse && res.pulse.summary) || []), ...(res.insights || []).slice(0, 3)];
  speakInsight(parts, shownLang(btn), btn);                                   // in the language the card is shown in
}

async function download(kind, res, card, title) {
  const fname = (title || "insight").replace(/[^\w\- ]+/g, "").slice(0, 60).trim() || "insight";
  if (kind === "csv") {
    const t = res.table;
    const q = (v) => (v === null || v === undefined ? "" : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v));
    const csv = [t.columns.map(q).join(","), ...t.rows.map((r) => r.map(q).join(","))].join("\n");
    saveBlob(new Blob([csv], { type: "text/csv" }), fname + ".csv");
  } else if (kind === "xlsx") {
    const r = await api("/api/export/xlsx", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: fname, columns: res.table.columns, rows: res.table.rows }) });
    saveBlob(await r.blob(), fname + ".xlsx");
  } else if (kind === "png") {
    if (!window.html2canvas) { toast("Image export is still loading. Try again in a moment."); return; }
    const bg = getComputedStyle(document.documentElement).getPropertyValue("--surface").trim() || "#fff";
    const canvas = await html2canvas(card, { backgroundColor: bg, scale: 2, ignoreElements: (el) => el.classList?.contains("answer-actions") });
    canvas.toBlob((b) => saveBlob(b, fname + ".png"));
  } else if (kind === "pdf") {
    card.classList.add("print-target");
    document.body.classList.add("printing");
    setTimeout(() => { window.print(); document.body.classList.remove("printing"); card.classList.remove("print-target"); }, 150);
  }
}
function saveBlob(blob, name) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}

function scheduleDialog(question, table) {
  const days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  const u = me() || {};
  openModal(`<h2>Send on a schedule</h2>
    <p class="muted">Data Insights re-runs this question on fresh data and sends the answer.</p>
    <form class="form" id="schedForm">
      <label>Title<input name="title" value="${esc(question)}" required></label>
      <div class="row">
        <label>Frequency<select name="freq"><option value="daily">Daily</option><option value="weekly">Weekly</option><option value="monthly">Monthly</option><option value="hourly">Hourly</option></select></label>
        <label class="wk hidden">Day<select name="weekday">${days.map((d, i) => `<option value="${i}">${d}</option>`).join("")}</select></label>
        <label class="mo hidden">Day of month<input name="monthday" type="number" min="1" max="28" value="1"></label>
        <label>Time<input name="time" type="time" value="09:00"></label>
      </div>
      <label>Send to (e-mails, comma separated)<input name="recipients" value="${esc(u.email || "")}" placeholder="you@company.com, boss@company.com"></label>
      <div class="hint" id="mailHint"></div>
      <div class="muted small">Time zone: ${esc(TZ)}</div>
      <div class="modal-actions"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary">Create schedule</button></div>
    </form>`, async (box) => {
    const f = $("#schedForm", box);
    const sync = () => { $(".wk", box).classList.toggle("hidden", f.freq.value !== "weekly"); $(".mo", box).classList.toggle("hidden", f.freq.value !== "monthly"); };
    f.freq.onchange = sync;
    const { email_enabled } = await api("/api/schedules");
    $("#mailHint", box).textContent = email_enabled ? "" : "E-mail isn't set up on this server yet, so each run is saved under Schedules. An admin can add SMTP settings to turn e-mail on.";
    f.onsubmit = async (e) => {
      e.preventDefault();
      const [h, m] = (f.time.value || "09:00").split(":").map(Number);
      const r = await post("/api/schedules", { question, title: f.title.value, table, freq: f.freq.value, hour: h, minute: m,
        weekday: Number(f.weekday.value), monthday: Number(f.monthday.value), tz: TZ,
        recipients: f.recipients.value.split(",").map((x) => x.trim()).filter(Boolean) });
      closeModal();
      toast(`Scheduled. Next run: ${fmtDate(r.next_run, true)}`);
    };
  });
}

/* ================================================================ metrics */
async function loadMetrics() {
  $("#metricDetail").classList.add("hidden");
  $("#metricGrid").classList.remove("hidden");
  const grid = $("#metricGrid");
  grid.innerHTML = `<div class="typing">Computing metrics</div>`;
  const q = new URLSearchParams({ compare: $("#compareSel").value });
  if ($("#grainSel").value) q.set("grain", $("#grainSel").value);
  try {
    const { metrics } = await api("/api/metrics?" + q);
    grid.innerHTML = metrics.length ? "" : `<div class="empty">No metrics yet. Connect a table that has a date column and a numeric measure.</div>`;
    renderAttention($("#metricsAttention"), metrics);
    for (const m of metrics) {
      const el = document.createElement("div");
      el.className = `mcard ${m.sentiment || "neutral"} l${changeLevel(m.pct)}`;
      el.innerHTML = `<div class="mtable">${esc(m.metric.table)}</div>`;
      const tile = metricTile(m);
      tile.classList.add("bare");
      el.appendChild(tile);
      if (m.story) el.insertAdjacentHTML("beforeend", `<p class="mstory">${md(m.story)}</p>`);
      if (m.top_insight) el.insertAdjacentHTML("beforeend", `<div class="minsight">${md(m.top_insight.title)}</div>`);
      el.onclick = () => openMetric(m.metric.id);
      grid.appendChild(el);
    }
  } catch (e) { grid.innerHTML = `<div class="empty">Could not load metrics: ${esc(e.message)}</div>`; }
}
async function openMetric(id) {
  const box = $("#metricDetail");
  $("#metricGrid").classList.add("hidden");
  box.classList.remove("hidden");
  box.innerHTML = `<div class="typing">Analysing metric</div>`;
  const q = new URLSearchParams({ compare: $("#compareSel").value });
  if ($("#grainSel").value) q.set("grain", $("#grainSel").value);
  const p = await api(`/api/metrics/${encodeURIComponent(id)}?` + q);
  box.innerHTML = `<button class="btn back" type="button">← All metrics</button>`;
  $(".back", box).onclick = loadMetrics;
  const wrap = document.createElement("article");
  wrap.className = "answer";
  wrap.innerHTML = `<div class="headline"><strong>${esc(p.metric.name)}</strong> <span class="vs">· ${esc(p.metric.table)} · by ${esc(p.grain_name)}</span></div>`;
  const pulseBox = document.createElement("section");
  pulseBox.className = "pulse";
  renderPulse(pulseBox, p, { all: true });
  wrap.appendChild(pulseBox);
  const hist = document.createElement("div");
  hist.className = "charts";
  hist.appendChild(chartCard(p.history, true));
  wrap.insertBefore(hist, pulseBox.nextSibling);
  wrap.insertAdjacentHTML("beforeend", `<div class="followups-label">Ask about this metric</div>`);
  const fu = document.createElement("div");
  fu.className = "chips followups";
  (p.followups || []).forEach((s) => fu.appendChild(chip(s)));
  wrap.appendChild(fu);
  box.appendChild(wrap);
}
$("#grainSel").onchange = loadMetrics;
$("#compareSel").onchange = loadMetrics;

/* ================================================================ library */
async function loadLibrary() {
  $("#libraryDetail").classList.add("hidden");
  const list = $("#libraryList");
  list.classList.remove("hidden");
  const { items } = await api("/api/library");
  list.innerHTML = items.length ? "" : `<div class="empty big">Nothing saved yet. Use <b>Save to library</b> under any answer.</div>`;
  if (window.renderSharedWithMe) await renderSharedWithMe(list);
  for (const it of items) {
    const el = document.createElement("div");
    el.className = "lib-card";
    el.innerHTML = `<div class="lib-title">${esc(it.title)}</div><div class="muted small">${esc(it.table_name || "auto-detected table")}</div>
      <div class="lib-meta"><span>${esc(it.created_by)}</span><span>${fmtDate(it.created_at)}</span></div>
      <div class="lib-actions"><button class="btn sm primary" data-a="open" type="button">Open</button><button class="btn sm" data-a="refresh" type="button">↻ Refresh</button>
      <button class="icon trash" data-a="del" title="Delete" type="button">🗑</button></div>`;
    $$("[data-a]", el).forEach((b) => (b.onclick = async (e) => {
      e.stopPropagation();
      if (b.dataset.a === "del") { if (confirm("Delete this saved answer?")) { await api(`/api/library/${it.id}`, { method: "DELETE" }); loadLibrary(); } return; }
      showLibrary(it.id, b.dataset.a === "refresh");
    }));
    el.onclick = () => showLibrary(it.id, false);
    list.appendChild(el);
  }
}
async function showLibrary(id, refresh) {
  const box = $("#libraryDetail");
  $("#libraryList").classList.add("hidden");
  box.classList.remove("hidden");
  box.innerHTML = `<div class="typing">${refresh ? "Re-running on the latest data" : "Opening"}</div>`;
  const it = refresh ? await post(`/api/library/${id}/refresh`, {}) : await api(`/api/library/${id}`);
  box.innerHTML = `<div class="detail-bar"><button class="btn back" type="button">← Library</button>
    <button class="btn" type="button" id="libRefresh">↻ Refresh with latest data</button>
    <button class="btn" type="button" id="libAsk">Continue in chat</button></div>
    <div class="q-bubble left"><span>${esc(it.question)}</span></div>`;
  $(".back", box).onclick = loadLibrary;
  $("#libRefresh", box).onclick = () => showLibrary(id, true);
  $("#libAsk", box).onclick = () => { newChat(); ask(it.question); };
  box.appendChild(answerCard(it.result, it.question, null));
}

/* ================================================================ schedules */
async function loadSchedules() {
  $("#scheduleDetail").classList.add("hidden");
  const box = $("#scheduleList");
  box.classList.remove("hidden");
  const { items, email_enabled } = await api("/api/schedules");
  $("#schedSub").innerHTML = "Questions that re-run automatically and send their answer." +
    (email_enabled ? "" : " <span class='warn-inline'>E-mail isn't configured on this server, so each run's result is saved here.</span>");
  const days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const freqTxt = (s) => {
    const t = `${String(s.hour).padStart(2, "0")}:${String(s.minute).padStart(2, "0")}`;
    return s.freq === "hourly" ? `Hourly at :${String(s.minute).padStart(2, "0")}` : s.freq === "weekly" ? `Weekly · ${days[s.weekday]} ${t}` :
      s.freq === "monthly" ? `Monthly · day ${s.monthday} ${t}` : `Daily · ${t}`;
  };
  if (!items.length) { box.innerHTML = `<div class="empty big">No schedules yet. Use <b>Send on a schedule</b> under any answer.</div>`; return; }
  box.innerHTML = `<div class="table-card"><table class="conn-table"><thead><tr><th>Title</th><th>Frequency</th><th>Recipients</th><th>Next run</th><th>Last run</th><th class="c">Active</th><th class="c">Manage</th></tr></thead><tbody></tbody></table></div>`;
  const tb = $("tbody", box);
  for (const s of items) {
    const tr = document.createElement("tr");
    tr.innerHTML = `<td><b>${esc(s.title)}</b><div class="muted small">${esc(s.created_by)}</div></td><td>${freqTxt(s)}<div class="muted small">${esc(s.tz || "")}</div></td>
      <td class="small">${(s.recipients || []).map(esc).join("<br>") || "–"}</td><td>${s.active ? fmtDate(s.next_run, true) : "Paused"}</td>
      <td>${s.last_run ? fmtDate(s.last_run, true) + `<div class="muted small">${esc(s.last_status || "")}</div>` : "Never"}</td>
      <td class="c"><input type="checkbox" class="switch" ${s.active ? "checked" : ""}></td>
      <td class="c manage"><button class="icon-sq" data-a="run" title="Run now" type="button">▶</button>
        <button class="icon-sq" data-a="view" title="View last result" type="button" ${s.has_result ? "" : "disabled"}>👁</button>
        <button class="icon-sq" data-a="del" title="Delete" type="button">🗑</button></td>`;
    $("input.switch", tr).onchange = async (e) => { await post(`/api/schedules/${s.id}`, { active: e.target.checked }, "PATCH"); loadSchedules(); };
    $$("[data-a]", tr).forEach((b) => (b.onclick = async () => {
      if (b.dataset.a === "run") { b.disabled = true; b.textContent = "…"; const r = await post(`/api/schedules/${s.id}/run`, {}); toast("Ran now: " + esc(r.status || "")); loadSchedules(); }
      if (b.dataset.a === "del" && confirm("Delete this schedule?")) { await api(`/api/schedules/${s.id}`, { method: "DELETE" }); loadSchedules(); }
      if (b.dataset.a === "view") {
        const full = await api(`/api/schedules/${s.id}`);
        const d = $("#scheduleDetail");
        $("#scheduleList").classList.add("hidden");
        d.classList.remove("hidden");
        d.innerHTML = `<div class="detail-bar"><button class="btn back" type="button">← Schedules</button><span class="muted">Last run ${fmtDate(full.last_run, true)}</span></div>`;
        $(".back", d).onclick = loadSchedules;
        d.appendChild(answerCard(full.last_result, full.question, null));
      }
    }));
    tb.appendChild(tr);
  }
}

/* ================================================================ connection history */
let multiMode = false;
const multiSel = new Set();
async function loadConnections() {
  renderDock();
  const q = new URLSearchParams();
  if ($("#connSearch").value) q.set("search", $("#connSearch").value);
  if ($("#connType").value) q.set("type", $("#connType").value);
  if ($("#connFrom").value) q.set("date_from", new Date($("#connFrom").value + "T00:00:00").getTime() / 1000);
  if ($("#connTo").value) q.set("date_to", new Date($("#connTo").value + "T23:59:59").getTime() / 1000);
  const { connections } = await api("/api/connections?" + q);
  const t = $("#connTable");
  $("#connSub").innerHTML = multiMode
    ? `Select the connections to combine into one multi DB connection — at least 2. <b>${multiSel.size} selected.</b>`
    : `Every data source you've connected. Switch on <b>Use for chat</b> for the ones questions should run on.`;
  $("#connActions").classList.toggle("hidden", multiMode);
  $("#multiActions").classList.toggle("hidden", !multiMode);
  t.innerHTML = `<thead><tr><th>Name</th><th>Type</th><th class="num">Selected objects</th><th>Created by</th><th>Date</th>
    <th class="c">${multiMode ? "Combine" : "Use for chat"}</th><th class="c">Manage</th></tr></thead><tbody></tbody>`;
  const tb = $("tbody", t);
  if (!connections.length) tb.innerHTML = `<tr><td colspan="7" class="empty">No connections match.</td></tr>`;
  for (const c of connections) {
    const isMulti = c.kind !== "single", isUni = c.kind === "unified";
    const ty = typeById(c.type);
    const st = c.status || {};
    const dot = st.state === "ready" ? "ok" : st.state === "error" ? "err" : "load";
    const reauth = st.state === "error" && String((c.config_public || {}).auth_mode || "").startsWith("Sign in with");
    const tr = document.createElement("tr");
    if (multiMode && multiSel.has(c.id)) tr.classList.add("sel");
    tr.innerHTML = `<td><div class="name-cell">${iconHtml(isMulti ? c.kind : ty)}<div><b>${esc(c.name)}</b>
        <div class="status ${dot}" title="${esc(st.message || "")}">${st.state === "ready" ? `${c.tables.length} table${c.tables.length === 1 ? "" : "s"} loaded${isMulti && !isUni && st.message ? " · " + esc(st.message) : /as a summary/.test(st.message || "") ? " · as a summary" : ""}` : st.state === "error" ? "Error: " + esc((st.message || "").slice(0, 80)) : "Loading…"}</div>${reauth ? `<button class="linkbtn edit-only" data-a="edit" type="button">Sign in again</button>` : ""}</div></div></td>
      <td>${esc(c.type_label)}</td><td class="num">${isMulti ? `${c.object_count} ${isUni ? "tables" : "sources"}` : c.object_count}</td>
      <td class="ellipsis" title="${esc(c.created_by)}">${esc(c.created_by)}</td><td>${fmtDate(c.created_at)}</td>
      <td class="c">${multiMode ? `<input type="checkbox" class="cb" ${multiSel.has(c.id) ? "checked" : ""} ${isMulti ? "disabled" : ""}>` : `<input type="checkbox" class="switch" ${c.use_for_chat ? "checked" : ""}>`}</td>
      <td class="c manage"><button class="icon-sq" data-a="edit" title="${isMulti && !isUni ? "Rename" : "Edit"}" type="button">✎</button>
        <button class="icon-sq" data-a="reload" title="Reload data" type="button">↻</button>
        <button class="icon-sq" data-a="del" title="Delete" type="button">🗑</button></td>`;
    if (multiMode) {
      $("input.cb", tr).onchange = (e) => { e.target.checked ? multiSel.add(c.id) : multiSel.delete(c.id); loadConnections(); };
    } else {
      $("input.switch", tr).onchange = async (e) => { await post(`/api/connections/${c.id}/use`, { use_for_chat: e.target.checked }, "PATCH"); refreshScope(); toast(e.target.checked ? `“${esc(c.name)}” is now used for chat.` : `“${esc(c.name)}” removed from chat.`); };
    }
    $$("[data-a]", tr).forEach((b) => (b.onclick = async () => {
      if (b.dataset.a === "del") {
        if (!confirm(`Delete “${c.name}”? Saved credentials and selections are removed.`)) return;
        await api(`/api/connections/${c.id}`, { method: "DELETE" }); multiSel.delete(c.id); loadConnections(); refreshScope();
      } else if (b.dataset.a === "reload") {
        b.textContent = "…"; await post(`/api/connections/${c.id}/reload`, {}); loadConnections();
      } else if (isUni) openUnified(c.id);
      else if (isMulti) {
        const name = prompt("Rename Multi DB connection", c.name);
        if (name) { await post("/api/connections/multi", { name, members: c.members, combine: (c.rules || {}).combine !== false }); await api(`/api/connections/${c.id}`, { method: "DELETE" }); loadConnections(); }
      } else openWizard(c.id);
    }));
    tb.appendChild(tr);
  }
}
$("#connSearch").oninput = () => { clearTimeout(loadConnections._t); loadConnections._t = setTimeout(loadConnections, 250); };
["connType", "connFrom", "connTo"].forEach((id) => ($(`#${id}`).onchange = loadConnections));
$("#addConnBtn").onclick = (e) => { e.stopPropagation(); $("#addConnMenu").classList.toggle("hidden"); };
$$("#addConnMenu [data-add]").forEach((b) => (b.onclick = () => {
  $("#addConnMenu").classList.add("hidden");
  if (b.dataset.add === "single") openWizard();
  else if (b.dataset.add === "unified") openUnified();
  else { multiMode = true; multiSel.clear(); loadConnections(); }
}));
$("#multiCancel").onclick = () => { multiMode = false; multiSel.clear(); loadConnections(); };
$("#multiContinue").onclick = () => {
  if (multiSel.size < 2) { toast("Select at least 2 connections to combine."); return; }
  openModal(`<h2>Create Multi DB connection</h2><p class="muted">${multiSel.size} connections will be queried together. Tables with the same name and matching columns are also stacked into one table with a <code>source_database</code> column, so you can compare sources.</p>
    <form class="form" id="multiForm"><label>Name<input name="name" value="Multi DB connection" required></label>
    <label class="check"><input type="checkbox" name="combine" checked> Combine tables with the same name across sources</label>
    <div class="modal-actions"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary">Create</button></div></form>`, (box) => {
    $("#multiForm", box).onsubmit = async (e) => {
      e.preventDefault();
      try {
        const r = await post("/api/connections/multi", { name: e.target.name.value, members: [...multiSel], combine: e.target.combine.checked });
        closeModal(); multiMode = false; multiSel.clear(); loadConnections(); refreshScope();
        toast(`Created “${esc(r.connection.name)}” · ${esc(r.status.message || "")}`);
      } catch (err) { toast(esc(err.message)); }
    };
  });
};

/* ================================================================ wizard */
const W = {};
function resetWizard() {
  Object.assign(W, { run: (W.run || 0) + 1,       // answers that arrive for an earlier run or another source are ignored
    step: 1, type: "salesforce", tab: "apps", config: {}, credMode: "new", copyFrom: null, uploadId: null, files: [],
    objects: [], selected: new Set(), rules: { synonyms: [], calculated: [], filters: [], directions: [], notes: "" }, columns: {}, columnsKey: null,
    name: "", editId: null, useForChat: true, nameTouched: false, account: "", reauth: false, sfOwn: false });
}
async function openWizard(editId = null, presetType = null) {
  resetWizard();
  window.stopSignIn && stopSignIn();
  if (presetType) { const ty = typeById(presetType); Object.assign(W, { type: presetType, tab: ty.group || "apps" }); }
  if (editId) {
    const c = await api(`/api/connections/${editId}`);
    const ty = typeById(c.type);
    Object.assign(W, { editId, type: c.type, tab: ty.group, config: { ...c.config_public }, name: c.name, nameTouched: true,
      selected: new Set(c.objects.map((o) => o.name || o)), rules: { synonyms: [], calculated: [], filters: [], directions: [], notes: "", ...c.rules },
      useForChat: c.use_for_chat });
    // saved before browser sign-in existed: show the method it really uses
    if (ty.oauth && !W.config.auth_mode) W.config.auth_mode = c.type === "tableau" ? "Personal access token" : W.config.instance_url ? "Session ID / access token"
      : W.config.consumer_key ? "OAuth client credentials" : "Username + password + token";
  }
  $("#wizTitle").textContent = editId ? `Edit “${W.name}”` : "Connect a data source";
  switchView("wizard");
  renderWizard();
  if (presetType || editId) showForm();
}
/* On phones the form sits below the source list, so bring it into view */
function showForm() { if (innerWidth <= 900) setTimeout(() => $("#wizForm")?.scrollIntoView({ behavior: "smooth", block: "start" }), 350); }
function setStatus(msg, kind = "") { const s = $("#wizStatus"); s.className = "wiz-status " + kind; s.innerHTML = msg || ""; }

function renderWizard() {
  $$("#stepper li").forEach((li) => {
    const n = Number(li.dataset.step);
    li.classList.toggle("active", n === W.step);
    li.classList.toggle("done", n < W.step);
  });
  $("#wizBack").textContent = W.step === 1 ? "Cancel" : "Back";
  $("#wizNext").textContent = { 1: "Test & continue", 2: "Continue", 3: "Continue", 4: W.editId ? "Save changes" : "Save & go live" }[W.step];
  $("#wizNext").classList.remove("hidden");
  $("#wizNext").disabled = false;
  const body = $("#wizBody");
  body.oninput = body.onchange = null;
  setStatus("");
  ({ 1: wizStep1, 2: wizStep2, 3: wizStep3, 4: wizStep4 })[W.step]();
}

function wizStep1() {
  const body = $("#wizBody");
  const groups = { apps: "Business apps & BI", files: "Files", databases: "Databases" };
  const visible = sourceTypes.filter((t) => !t.hidden || t.id === W.type);
  if (!groups[W.tab]) W.tab = "apps";
  const ty = typeById(W.type);
  if (!W.nameTouched) W.name = `${ty.label} — `;
  const q = (W.search || "").toLowerCase();
  const shown = visible.filter((t) => (q ? t.label.toLowerCase().includes(q) : t.group === W.tab || (t.hidden && t.id === W.type)));
  body.innerHTML = `<p class="lead">Pick a source. Tableau and Salesforce connect with a normal sign-in. The app only reads your data.</p>
    <div class="wiz-cols">
      <div class="wiz-left">
        <div class="field-label row-between">Data source <span class="muted small">${visible.filter((t) => !t.hidden).length} connectors</span></div>
        <div class="search tile-search"><span>⌕</span><input id="srcSearch" placeholder="Search connectors (e.g. Salesforce, Power BI, SAP)" value="${esc(W.search || "")}"></div>
        <div class="tabs">${Object.entries(groups).map(([k, v]) => `<button type="button" data-tab="${k}" class="${!q && W.tab === k ? "active" : ""}">${v}
          <span class="cnt">${visible.filter((t) => t.group === k && !t.hidden).length}</span></button>`).join("")}</div>
        <div class="tile-grid">${shown.map((t) => `
          <button type="button" class="tile ${t.id === W.type ? "active" : ""}" data-type="${t.id}" title="${esc(t.label)}">${iconHtml(t, true)}<span>${esc(t.label)}</span></button>`).join("") || `<div class="empty">No connector matches “${esc(W.search)}”.</div>`}</div>
        <div class="soon">Coming soon…</div>
      </div>
      <div class="wiz-right" id="wizForm"></div>
    </div>`;
  const si = $("#srcSearch");
  si.oninput = () => { W.search = si.value; const pos = si.selectionStart; wizStep1(); const n = $("#srcSearch"); n.focus(); n.setSelectionRange(pos, pos); };
  $$(".tabs [data-tab]", body).forEach((b) => (b.onclick = () => {
    W.tab = b.dataset.tab; W.search = "";
    const first = visible.find((t) => t.group === W.tab && !t.hidden);
    if (typeById(W.type).group !== W.tab && first) { W.type = first.id; W.config = {}; W.account = ""; W.uploadId = null; W.files = []; W.copyFrom = null; W.credMode = "new"; }
    wizStep1();
  }));
  $$(".tile", body).forEach((b) => (b.onclick = () => {
    if (W.type !== b.dataset.type) { W.type = b.dataset.type; W.config = {}; W.account = ""; W.uploadId = null; W.files = []; W.copyFrom = null; W.credMode = "new"; W.tab = typeById(W.type).group; }
    wizStep1();
    showForm();
  }));
  renderForm();
}

async function renderForm() {
  const ty = typeById(W.type);
  const box = $("#wizForm");
  const upload = ty.upload;
  const canCopy = (!upload || ty.upload_optional) && W.type !== "sql_url" && ty.fields.length > 0;
  if (ty.oauth && window.renderSignIn && await renderSignIn(ty, box)) return;
  $("#wizNext").classList.remove("hidden");
  const saved = canCopy ? (await api("/api/connections?type=" + W.type)).connections.filter((c) => c.id !== W.editId && !String((c.config_public || {}).auth_mode || "").startsWith("Sign in with")) : [];
  if (W.type !== ty.id || !box.isConnected) return;       // another source was picked while this one loaded
  const swap = ty.oauth ? methodSwitch(ty) : "";
  const isDb = ty.fields.some((f) => f.key === "host");
  box.innerHTML = `${swap}<label class="field">Connection name<input id="connName" value="${esc(W.name)}"></label>
    ${isDb ? `<label class="field">Have a connection string? Paste it to fill in the form<input id="connString" autocomplete="off" spellcheck="false" placeholder="Server=…;Database=…;User Id=…  or  postgresql://user@host/db"></label>` : ""}
    ${canCopy ? `<div class="seg2"><button type="button" data-cm="new" class="${W.credMode === "new" ? "active" : ""}">${W.editId ? "Keep / change credentials" : "Enter new credentials"}</button>
      <button type="button" data-cm="copy" class="${W.credMode === "copy" ? "active" : ""}" ${saved.length ? "" : "disabled title='No saved connections of this type yet'"}>Copy from a saved connection</button></div>` : ""}
    ${W.credMode === "copy" ? `<label class="field">Saved connection<select id="copySel"><option value="">Choose…</option>${saved.map((c) => `<option value="${c.id}" ${W.copyFrom === c.id ? "selected" : ""}>${esc(c.name)}</option>`).join("")}</select></label>` : ""}
    ${upload ? `<label class="drop" id="drop"><input type="file" ${upload === "folder" ? "webkitdirectory directory multiple" : `multiple accept="${upload.join(",")}"`}>
        <span>${W.files.length ? W.files.map(esc).join("<br>") : `${upload === "folder" ? "Choose a folder" : "Drop files here or click to browse"}${ty.upload_optional ? " (optional)" : ""}<br><small>${upload === "folder" ? "CSV, Excel, JSON, XML, Parquet and PDF files inside it" : upload.join(" · ")}</small>`}</span></label>
        ${W.editId && !W.files.length ? `<div class="hint">Leave empty to keep the files already uploaded.</div>` : ""}` : ""}
    <div class="form-grid">${ty.fields.filter((f) => !f.advanced && f.key !== "oauth_ref" && !(ty.id === "tableau" && f.key === "auth_mode") && fieldShown(f)).map((f) => fieldHtml(f.key === "auth_mode" && ty.oauth ? { ...f, options: f.options.filter((o) => !o.startsWith("Sign in with")) } : f)).join("")}</div>
    ${ty.fields.some((f) => f.advanced) ? `<details class="adv"><summary>Advanced</summary><div class="form-grid">${ty.fields.filter((f) => f.advanced && fieldShown(f)).map(fieldHtml).join("")}</div></details>` : ""}
    ${ty.hint ? `<div class="hint">${esc(ty.hint)}</div>` : ""}
    ${["mysql", "postgresql", "mssql", "rds_mysql"].includes(W.type) ? `<button type="button" class="linkbtn" id="discoverBtn">List databases on this server</button><div id="dbList" class="db-list"></div>` : ""}`;
  $("#connName").oninput = (e) => { W.name = e.target.value; W.nameTouched = true; };
  $$("[data-cm]", box).forEach((b) => (b.onclick = () => { W.credMode = b.dataset.cm; if (W.credMode === "new") W.copyFrom = null; renderForm(); }));
  if ($("#copySel")) $("#copySel").onchange = async (e) => {
    W.copyFrom = e.target.value || null;
    if (W.copyFrom) {
      const c = await api(`/api/connections/${W.copyFrom}`);
      W.config = { ...c.config_public };
      renderForm();
    }
  };
  if (swap) bindMethodSwitch(ty, box);
  if ($("#connString")) $("#connString").oninput = (e) => fillFromString(e.target.value, ty);
  const drivers = new Set(ty.fields.flatMap((f) => Object.keys(f.when || {})));
  $$("[data-key]", box).forEach((inp) => (inp.oninput = inp.onchange = (ev) => {
    W.config[inp.dataset.key] = inp.type === "checkbox" ? inp.checked : inp.value;
    if (ev.type === "change" && drivers.has(inp.dataset.key)) renderForm();
  }));
  // field defaults (e.g. port) count as entered values
  ty.fields.forEach((f) => { if (f.default !== undefined && W.config[f.key] === undefined) W.config[f.key] = f.default; });
  if (upload) {
    const fi = $("#drop input", box);
    fi.onchange = async () => {
      if (!fi.files.length) return;
      const fd = new FormData();
      [...fi.files].forEach((f) => fd.append("files", f, f.webkitRelativePath || f.name));
      $("#drop span", box).textContent = "Uploading…";
      try {
        const r = await api("/api/wizard/upload", { method: "POST", body: fd });
        W.uploadId = r.upload_id; W.files = r.files;
        if (!W.nameTouched || /— ?$/.test(W.name)) W.name = `${ty.label} — ${r.files[0].split("/")[0].replace(/\.[^.]+$/, "")}`;
        renderForm();
      } catch (e) { setStatus(esc(e.message), "err"); }
    };
    ["dragover", "drop"].forEach((ev) => $("#drop", box).addEventListener(ev, (e) => { e.preventDefault(); if (ev === "drop") { fi.files = e.dataTransfer.files; fi.onchange(); } }));
  }
  if ($("#discoverBtn")) $("#discoverBtn").onclick = async () => {
    const list = $("#dbList");
    list.textContent = "Looking for databases…";
    try {
      const { databases } = await post("/api/wizard/discover", { type: W.type, config: W.config, copy_from: W.copyFrom, connection_id: W.editId });
      list.innerHTML = databases.map((d) => `<button type="button" class="chip sm" data-db="${esc(d)}">${esc(d)}</button>`).join("") || "No databases found.";
      $$("[data-db]", list).forEach((b) => (b.onclick = () => {
        W.config.database = b.dataset.db;
        $("[data-key=database]").value = b.dataset.db;
        if (!W.nameTouched || /— ?\S*$/.test(W.name)) { W.name = `${ty.label} — ${b.dataset.db}`; $("#connName").value = W.name; }
      }));
    } catch (e) { list.textContent = e.message; }
  };
}
function fieldShown(f) {
  const ty = typeById(W.type);
  return Object.entries(f.when || {}).every(([k, vals]) => vals.includes(W.config[k] ?? (ty.fields.find((x) => x.key === k) || {}).default));
}
function fieldHtml(f) {
  const v = W.config[f.key] ?? f.default ?? "";
  const saved = (W.editId || W.copyFrom) && f.secret;
  const cls = `field${f.half ? " half" : ""}`;
  if (f.type === "checkbox") return `<label class="${cls} check"><input type="checkbox" data-key="${f.key}" ${v === true || v === "true" || v === "on" ? "checked" : ""}> ${esc(f.label)}</label>`;
  if (f.type === "textarea") return `<label class="${cls}">${esc(f.label)}<textarea data-key="${f.key}" rows="4" spellcheck="false"
    placeholder="${saved ? "•••••••• saved — leave blank to keep" : esc(f.placeholder || "")}">${f.secret ? "" : esc(v)}</textarea></label>`;
  if (f.options) return `<label class="${cls}">${esc(f.label)}<select data-key="${f.key}">${f.options.map((o) => `<option ${String(v) === o ? "selected" : ""}>${esc(o)}</option>`).join("")}</select></label>`;
  return `<label class="${cls}">${esc(f.label)}<input data-key="${f.key}" type="${f.type === "password" ? "password" : "text"}" autocomplete="off"
    value="${f.secret ? "" : esc(v)}" placeholder="${saved ? "•••••••• saved — leave blank to keep" : esc(f.placeholder || "")}"></label>`;
}

function wizStep2() {
  const body = $("#wizBody");
  const kinds = [...new Set(W.objects.map((o) => o.kind))];
  body.innerHTML = `<p class="lead">Keep only the tables that matter. Fewer objects mean faster, sharper answers.</p>
    <div class="obj-tools"><div class="search"><span>⌕</span><input id="objSearch" placeholder="Search ${W.objects.length} objects"></div>
      ${kinds.length > 1 ? `<select id="objKind"><option value="">All kinds</option>${kinds.map((k) => `<option>${esc(k)}</option>`).join("")}</select>` : ""}
      <button type="button" class="linkbtn" id="selAll">Select all</button><button type="button" class="linkbtn" id="selNone">Clear</button>
      <span class="muted" id="selCount"></span></div>
    <div class="obj-list" id="objList"></div>`;
  const count = () => { $("#selCount").textContent = `${W.selected.size} of ${W.objects.length} selected`; };
  const draw = () => {
    const q = ($("#objSearch").value || "").toLowerCase();
    const k = $("#objKind")?.value || "";
    const rows = W.objects.filter((o) => (!q || o.name.toLowerCase().includes(q) || (o.detail || "").toLowerCase().includes(q)) && (!k || o.kind === k));
    $("#objList").innerHTML = rows.map((o) => `<label class="obj-row ${W.selected.has(o.name) ? "sel" : ""}"><input type="checkbox" data-n="${esc(o.name)}" ${W.selected.has(o.name) ? "checked" : ""}>
      <span class="obj-name">${esc(o.name)}</span><span class="kind">${esc(o.kind)}</span><span class="muted small">${esc(o.detail || "")}</span></label>`).join("") || `<div class="empty">Nothing matches.</div>`;
    $$("#objList input").forEach((i) => (i.onchange = () => { i.checked ? W.selected.add(i.dataset.n) : W.selected.delete(i.dataset.n); i.closest(".obj-row").classList.toggle("sel", i.checked); count(); }));
    count();
  };
  $("#objSearch").oninput = draw;
  if ($("#objKind")) $("#objKind").onchange = draw;
  $("#selAll").onclick = () => { W.objects.forEach((o) => W.selected.add(o.name)); draw(); };
  $("#selNone").onclick = () => { W.selected.clear(); draw(); };
  draw();
}

async function wizStep3(refetch = true) {
  const body = $("#wizBody");
  const objs = W.objects.filter((o) => W.selected.has(o.name));
  const key = objs.map((o) => o.name).join("|");
  if (refetch && W.columnsKey !== key) {
    body.innerHTML = `<div class="typing">Reading columns of the selected objects</div>`;
    try {
      const { columns } = await post("/api/wizard/columns", { type: W.type, config: W.config, upload_id: W.uploadId, copy_from: W.copyFrom, connection_id: W.editId, objects: objs });
      W.columns = columns;
      W.columnsKey = key;
    } catch (e) { W.columns = {}; }
  }
  const tables = Object.keys(W.columns);
  const allCols = [...new Set(Object.values(W.columns).flat().map((c) => c.name))];
  const measures = [...new Set(Object.values(W.columns).flat().filter((c) => c.role === "measure").map((c) => c.name))];
  const R = W.rules;
  const tblSel = (v) => `<select data-f="table"><option value="">Any table</option>${tables.map((t) => `<option ${v === t ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>`;
  const colSel = (v, list = allCols) => `<select data-f="column"><option value="">Column…</option>${[...new Set([...(v ? [v] : []), ...list])].map((c) => `<option ${v === c ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>`;
  const section = (k, title, sub, rowFn, empty) => `<section class="rule-sec" data-sec="${k}"><div class="rule-head"><div><b>${title}</b><div class="muted small">${sub}</div></div>
      <button type="button" class="btn sm" data-add="${k}">＋ Add</button></div><div class="rule-rows">${(R[k] || []).map((r, i) => `<div class="rule-row" data-i="${i}">${rowFn(r)}<button type="button" class="icon" data-del title="Remove">✕</button></div>`).join("") || `<div class="muted small pad">${empty}</div>`}</div></section>`;
  body.innerHTML = `<p class="lead">Teach Data Insights your business context. Every rule is optional, and each one makes answers sharper.</p>
    ${section("synonyms", "Business glossary", "The words your team uses → the column they mean (e.g. “turnover” → revenue).",
      (r) => `<input data-f="term" placeholder="Business term" value="${esc(r.term || "")}"><span class="arrow">→</span>${colSel(r.column)}${tblSel(r.table)}`, "No terms yet.")}
    ${section("calculated", "Calculated fields", "New columns from a formula, e.g. margin = revenue - cost. Use `backticks` for names with spaces.",
      (r) => `<input data-f="name" placeholder="Field name" value="${esc(r.name || "")}"><span class="arrow">=</span><input data-f="expression" class="grow" placeholder="revenue - cost" value="${esc(r.expression || "")}">${tblSel(r.table)}`, "No calculated fields.")}
    ${section("filters", "Data filters", "Rows to always keep or exclude, e.g. status != Cancelled, or exclude test accounts.",
      (r) => `${tblSel(r.table)}${colSel(r.column)}<select data-f="op">${["=", "!=", ">", ">=", "<", "<=", "in", "not in", "contains"].map((o) => `<option ${r.op === o ? "selected" : ""}>${o}</option>`).join("")}</select><input data-f="value" placeholder="Value" value="${esc(r.value ?? "")}">`, "No filters — all rows are used.")}
    ${section("directions", "Metric direction", "Which way is good for each measure. Drives the green/red colouring in insights.",
      (r) => `${colSel(r.column, measures)}<select data-f="direction"><option value="higher" ${r.direction !== "lower" ? "selected" : ""}>Higher is better</option><option value="lower" ${r.direction === "lower" ? "selected" : ""}>Lower is better</option></select>`, "Defaults: higher is better, except costs, discounts, churn and similar.")}
    <section class="rule-sec"><b>Notes for your team</b><div class="muted small">Context such as fiscal year, data refresh times or known gaps.</div>
      <textarea id="ruleNotes" rows="3" placeholder="Fiscal year starts in April. Data refreshes nightly at 2 AM.">${esc(R.notes || "")}</textarea></section>`;
  const blank = { synonyms: { term: "", column: "" }, calculated: { name: "", expression: "" }, filters: { column: "", op: "!=", value: "" }, directions: { column: "", direction: "higher" } };
  const sync = () => {
    $$(".rule-sec[data-sec]", body).forEach((sec) => {
      R[sec.dataset.sec] = $$(".rule-row", sec).map((row) => Object.fromEntries($$("[data-f]", row).map((i) => [i.dataset.f, i.value])));
    });
    R.notes = $("#ruleNotes").value;
  };
  body.oninput = body.onchange = sync;
  $$("[data-add]", body).forEach((b) => (b.onclick = () => { sync(); (R[b.dataset.add] = R[b.dataset.add] || []).push({ ...blank[b.dataset.add] }); wizStep3(false); }));
  $$("[data-del]", body).forEach((b) => (b.onclick = () => { sync(); R[b.closest(".rule-sec").dataset.sec].splice(Number(b.closest(".rule-row").dataset.i), 1); wizStep3(false); }));
}

function wizStep4() {
  const ty = typeById(W.type);
  const R = W.rules;
  const n = (k) => (R[k] || []).filter((r) => Object.values(r).some((v) => v)).length;
  const conf = Object.entries(W.config).filter(([k, v]) => v !== "" && v !== null && v !== undefined && !ty.fields.find((f) => f.key === k && f.secret));
  $("#wizBody").innerHTML = `<p class="lead">Confirm and go live. You can change anything later from Connection History.</p>
    <div class="review">
      <div class="rev-card"><div class="rev-h">${iconHtml(ty, true)}<div><b>${esc(W.name)}</b><div class="muted small">${esc(ty.label)}</div></div></div>
        ${conf.map(([k, v]) => `<div class="kv"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("")}
        ${W.files.length ? `<div class="kv"><span>files</span><b>${W.files.length}</b></div>` : ""}
        ${W.copyFrom ? `<div class="kv"><span>credentials</span><b>copied from a saved connection</b></div>` : ""}</div>
      <div class="rev-card"><b>${W.selected.size} object${W.selected.size === 1 ? "" : "s"} selected</b>
        <div class="rev-list">${[...W.selected].slice(0, 30).map((s) => `<span class="tagpill">${esc(s)}</span>`).join("")}${W.selected.size > 30 ? ` +${W.selected.size - 30} more` : ""}</div></div>
      <div class="rev-card"><b>Rules</b>
        <div class="kv"><span>Glossary terms</span><b>${n("synonyms")}</b></div><div class="kv"><span>Calculated fields</span><b>${n("calculated")}</b></div>
        <div class="kv"><span>Data filters</span><b>${n("filters")}</b></div><div class="kv"><span>Metric directions</span><b>${n("directions")}</b></div>
        ${R.notes ? `<div class="muted small">${esc(R.notes)}</div>` : ""}</div>
    </div>
    <label class="check big"><input type="checkbox" id="useChat" ${W.useForChat ? "checked" : ""}> Use this connection for chat right away</label>`;
  $("#useChat").onchange = (e) => (W.useForChat = e.target.checked);
}

$("#wizBack").onclick = () => {
  if (W.step === 1) { switchView("connections"); return; }
  W.step -= 1;
  renderWizard();
};
$("#wizNext").onclick = async () => {
  const btn = $("#wizNext");
  const run = W.run, type = W.type;
  const moved = () => W.run !== run || W.type !== type;
  btn.disabled = true;
  try {
    if (W.step === 1) {
      const ty = typeById(W.type);
      if (W.credMode === "copy" && !W.copyFrom) throw new Error("Choose a saved connection to copy credentials from.");
      setStatus(`<span class="spinner"></span> Testing connection…`);
      const r = await post("/api/wizard/test", { type: W.type, config: W.config, upload_id: W.uploadId, copy_from: W.copyFrom, connection_id: W.editId });
      if (moved()) return;
      W.objects = r.objects;
      if (!W.objects.length) throw new Error("Connected, but no tables or views were found.");
      const names = new Set(W.objects.map((o) => o.name));
      W.selected = new Set([...W.selected].filter((s) => names.has(s)));
      if (!W.selected.size && W.objects.length <= 12) W.objects.forEach((o) => W.selected.add(o.name));
      const label = (r.info || {}).org_name || (r.info || {}).site || W.config.database;
      if (/—\s*$/.test(W.name)) W.name = label ? `${ty.label} — ${label}` : ty.label;
      toast(`Connected${r.info && r.info.server_version ? ` to ${esc(r.info.dialect)} ${esc(r.info.server_version)}` : ""} · ${r.objects.length} objects found.`);
      W.step = 2;
    } else if (W.step === 2) {
      if (!W.selected.size) throw new Error("Select at least one object.");
      W.step = 3;
    } else if (W.step === 3) {
      W.step = 4;
    } else {
      setStatus(`<span class="spinner"></span> Saving and loading data… Large sources can take a few minutes.`);
      const objs = W.objects.filter((o) => W.selected.has(o.name)).map((o) => ({ name: o.name, kind: o.kind, ...(o.ref ? { ref: o.ref } : {}) }));
      const r = await post("/api/connections", { id: W.editId, name: W.name.trim().replace(/—\s*$/, "").trim() || typeById(W.type).label, type: W.type,
        config: W.config, upload_id: W.uploadId, copy_from: W.copyFrom, connection_id: W.editId, objects: objs, rules: W.rules, use_for_chat: W.useForChat });
      if (moved()) { refreshScope(); renderDock(); return; }
      if (r.status.state === "error") {
        W.editId = r.connection.id;                    // trying again updates this one instead of adding a copy
        throw new Error("Saved, but loading failed: " + r.status.message);
      }
      toast(`“${esc(r.connection.name)}” is live · ${r.connection.tables.length} table(s) ready${W.useForChat ? " for chat" : ""}.${/as a summary/.test(r.status.message || "") ? `<br>${esc(r.status.message)}` : ""}`, /as a summary/.test(r.status.message || "") ? 12000 : 3500);
      refreshScope();
      switchView("connections");
      return;
    }
    renderWizard();
  } catch (e) {
    if (!moved()) setStatus(esc(e.message), "err");
  } finally {
    if (!moved()) btn.disabled = false;
  }
};

/* ================================================================ connector dock (right side) */
async function renderDock() {
  const list = $("#dockList");
  if (!list || !sourceTypes.length) return;
  let counts = {};
  try {
    const { connections } = await api("/api/connections");
    connections.forEach((c) => { if (c.kind === "single") counts[c.type] = (counts[c.type] || 0) + 1; });
  } catch {}
  list.innerHTML = sourceTypes.filter((t) => !t.hidden).map((t, i) => `
    <button type="button" class="dock-btn${counts[t.id] ? " on" : ""}" data-type="${t.id}" style="--i:${i}" aria-label="Connect ${esc(t.label)}">
      ${t.logo ? `<img src="${t.logo}" alt="" loading="lazy">` : `<b>${esc(t.badge || t.label.slice(0, 2))}</b>`}
      ${counts[t.id] ? `<span class="dock-badge">${counts[t.id]}</span>` : ""}
      <span class="dock-tip">${esc(t.label)}<small>${counts[t.id] ? `${counts[t.id]} connected` : "Not connected · click to add"}</small></span></button>`).join("");
  $$(".dock-btn", list).forEach((b) => (b.onclick = () => openWizard(null, b.dataset.type)));
}
$("#dataBtn").onclick = (e) => {
  e.stopPropagation();
  const d = $("#dock"); d.classList.toggle("open");
  $("#dataBtn").setAttribute("aria-expanded", d.classList.contains("open"));
};
document.addEventListener("click", (e) => { if (!e.target.closest("#dock") && !e.target.closest("#dataBtn")) $("#dock")?.classList.remove("open"); });

/* ================================================================ boot */
async function refreshModel() {
  try { intents = (await api("/api/model")).intents; } catch {}
}
(async function boot() {
  announceProfile();
  if (window.loadSession) { const ok = await loadSession(); if (!ok) return; }   // sign-in screen is showing
  openChats();
  renderUser();
  $("#themeBtn").textContent = document.documentElement.dataset.theme === "dark" ? "☀" : "☾";
  applyChartTheme();
  const { types } = await api("/api/source-types");
  sourceTypes = types;
  $("#connType").innerHTML = `<option value="">All source types</option>` + types.filter((t) => !t.hidden).map((t) => `<option value="${t.id}">${esc(t.label)}</option>`).join("") + `<option value="multi">Combined sources</option><option value="unified">Unified sources</option>`;
  renderDock();
  window.resumeSignIn && resumeSignIn();
  askProfile();
  refreshModel();
  initAi();
  refreshScope();
  await loadSources();
  if (me()) resumeSpace();
  newChat();   // every page load starts a fresh chat; earlier chats stay in the sidebar (an unused empty chat is reused)
  // after a restart the data loads in the background; refresh the sidebar until it's ready
  let tries = 0;
  const poll = setInterval(async () => {
    tries++;
    const s = await refreshScope();
    if ((s && s.tables) || tries > 20) { clearInterval(poll); loadSources(); refreshWelcomeChips(); }
  }, 1500);
})();

/* Metrics and Predict: one language switch per page; anything the page loads later follows the chosen language */
["metricsView", "predictView"].forEach((id) => {
  const page = $(`#${id} .page`);
  const controls = $(`#${id} .page-head .controls`);
  if (!page || !controls) return;
  attachTranslator(controls, page, { inline: true });
  let t = null;
  new MutationObserver(() => { clearTimeout(t); t = setTimeout(() => retranslate(page), 500); })
    .observe(page, { childList: true, subtree: true });
});
