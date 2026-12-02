/* Insight Engine front end: plain JS + Chart.js, no build step. */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const uid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
const PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
const NEG = "#ec4647";
let pinnedTable = "";
let intents = [];

// ------------------------------------------------------------------ utils
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const md = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/\*(.+?)\*/g, "<em>$1</em>");

function compact(v, pct) {
  if (v === null || v === undefined || isNaN(v)) return "–";
  if (pct) return (v * 100).toFixed(1) + "%";
  const a = Math.abs(v);
  if (a >= 1e9) return (v / 1e9).toFixed(2) + "B";
  if (a >= 1e6) return (v / 1e6).toFixed(2) + "M";
  if (a >= 1e4) return (v / 1e3).toFixed(1) + "K";
  if (a >= 100 || Number.isInteger(v)) return Math.round(v).toLocaleString();
  return v.toLocaleString(undefined, { maximumFractionDigits: 2 });
}
function ago(ts) {
  const s = (Date.now() - ts) / 1000;
  if (s < 60) return "now";
  if (s < 3600) return Math.floor(s / 60) + "m";
  if (s < 86400) return Math.floor(s / 3600) + "h";
  return Math.floor(s / 86400) + "d";
}
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

// ------------------------------------------------------------------ chat history (stored in this browser)
const STORE = "insight-engine.chats.v1";
let chats = [];
let currentId = null;

function loadChats() {
  try { chats = JSON.parse(localStorage.getItem(STORE) || "[]"); } catch { chats = []; }
}
function saveChats() {
  for (let i = 0; i < 20; i++) {
    try { localStorage.setItem(STORE, JSON.stringify(chats.slice(0, 60))); return; }
    catch { if (chats.length <= 1) return; chats.pop(); }   // storage full: drop the oldest chat
  }
}
function slim(res) {  // keep history small enough for browser storage
  const r = structuredClone(res);
  (r.charts || []).forEach((c) => (c.series || []).forEach((s) => { if (s.points && s.points.length > 400) s.points = s.points.slice(0, 400); }));
  if (r.table && r.table.rows.length > 60) r.table.rows = r.table.rows.slice(0, 60);
  return r;
}
const current = () => chats.find((c) => c.id === currentId);

function newChat() {
  const empty = chats.find((c) => !c.messages.length);
  if (empty) { openChat(empty.id); return; }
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
  else c.messages.forEach((m, i) => { thread.appendChild(qBubble(m.q)); thread.appendChild(renderAnswer(m.res, m.q, i)); });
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

// ------------------------------------------------------------------ views
function switchView(v) {
  $$("#viewNav button").forEach((b) => b.classList.toggle("active", b.dataset.view === v));
  $("#askView").classList.toggle("hidden", v !== "ask");
  $("#metricsView").classList.toggle("hidden", v !== "metrics");
  if (v === "metrics") loadMetrics();
}

// ------------------------------------------------------------------ sources
async function loadSources() {
  const { sources } = await api("/api/sources");
  const box = $("#sources");
  box.innerHTML = "";
  if (!sources.length) box.innerHTML = `<div class="empty">Nothing connected yet.</div>`;
  for (const s of sources) {
    const el = document.createElement("div");
    el.className = "source";
    el.innerHTML = `<div class="source-head"><div class="source-name" title="${esc(s.name)}">${esc(s.name)}<span class="source-type">${esc(s.type)}</span></div>
      <button class="icon" title="Disconnect">✕</button></div><ul></ul>
      ${s.warnings.length ? `<details class="warn"><summary>⚠ ${s.warnings.length} note(s)</summary>${s.warnings.map(esc).join("<br>")}</details>` : ""}`;
    $("button", el).onclick = async () => { await api(`/api/sources/${s.id}`, { method: "DELETE" }); if (s.tables.some((t) => t.name === pinnedTable)) setPinned(""); loadSources(); };
    const ul = $("ul", el);
    for (const t of s.tables) {
      const li = document.createElement("li");
      li.dataset.table = t.name;
      li.className = t.name === pinnedTable ? "active" : "";
      li.innerHTML = `<span>${esc(t.name)}</span><small>${t.rows.toLocaleString()} rows</small>`;
      li.title = `Measures: ${t.measures.join(", ") || "–"}\nDimensions: ${t.dimensions.slice(0, 8).join(", ") || "–"}\nDates: ${t.dates.join(", ") || "–"}`;
      li.onclick = () => setPinned(t.name === pinnedTable ? "" : t.name);
      ul.appendChild(li);
    }
    box.appendChild(el);
  }
  $("input[name=scope]").onchange = () => setPinned("");
  refreshWelcomeChips();
}

function setPinned(name) {
  pinnedTable = name;
  $("#scopePill").textContent = name || "Auto";
  $$(".source li").forEach((li) => li.classList.toggle("active", li.dataset.table === name));
  $("input[name=scope]").checked = !name;
  refreshWelcomeChips();
}

// ------------------------------------------------------------------ welcome
function renderWelcome() {
  $("#thread").innerHTML = `<section class="welcome" id="welcome">
    <h1>Ask your data anything.</h1>
    <p>Connect databases, files, URLs or Tableau Cloud, then ask in plain English. Every answer comes with Pulse-style insights: what changed, why it changed, and what looks unusual. It is all computed locally by Insight Engine's own model, with no LLM.</p>
    <div class="chips" id="welcomeChips"></div></section>`;
  refreshWelcomeChips();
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
  b.onclick = () => { switchView("ask"); ask(text); };
  return b;
}
function qBubble(q) {
  const qb = document.createElement("div");
  qb.className = "q-bubble";
  qb.innerHTML = `<span>${esc(q)}</span>`;
  return qb;
}

// ------------------------------------------------------------------ asking
async function ask(question, forceIntent = null, replace = null) {
  question = question.trim();
  if (!question) return;
  if (!current()) newChat();
  const chat = current();
  $("#welcome")?.remove();
  const thread = $("#thread");
  if (!replace) thread.appendChild(qBubble(question));
  const typing = document.createElement("div");
  typing.className = "typing";
  typing.textContent = "Analysing";
  replace ? replace.el.replaceWith(typing) : thread.appendChild(typing);
  typing.scrollIntoView({ behavior: "smooth", block: "end" });
  try {
    const res = await post("/api/ask", { question, session_id: chat.id, table: pinnedTable || null, force_intent: forceIntent });
    let idx;
    if (replace) { idx = replace.idx; chat.messages[idx] = { q: question, res: slim(res), t: Date.now() }; }
    else { chat.messages.push({ q: question, res: slim(res), t: Date.now() }); idx = chat.messages.length - 1; }
    if (chat.title === "New chat") chat.title = question.length > 60 ? question.slice(0, 57) + "…" : question;
    chat.updated = Date.now();
    chats = [chat, ...chats.filter((c) => c.id !== chat.id)];
    saveChats();
    renderChatList();
    const card = renderAnswer(res, question, idx);
    typing.replaceWith(card);
    card.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    typing.className = "answer";
    typing.innerHTML = `<div class="headline">Something went wrong: ${esc(e.message)}</div>`;
  }
}

function renderAnswer(res, question, idx) {
  const card = $("#answerTpl").content.firstElementChild.cloneNode(true);
  $(".headline", card).innerHTML = md(res.headline);
  $(".notes", card).innerHTML = (res.notes || []).map((n) => `<div>${md(n)}</div>`).join("");
  $(".filters", card).innerHTML = (res.filters_applied || []).map((f) => `<span>Filter: ${esc(f)}</span>`).join("");
  $(".kpis", card).innerHTML = (res.kpis || []).map((k) => `
    <div class="kpi"><div class="label">${esc(k.label)}</div><div class="value">${esc(k.value)}</div>
    ${k.delta ? `<div class="sub delta ${k.delta_dir || ""}">${esc(k.delta)}</div>` : ""}
    ${k.sub ? `<div class="sub">${esc(k.sub)}</div>` : ""}</div>`).join("");
  const chartsBox = $(".charts", card);
  (res.charts || []).forEach((spec) => chartsBox.appendChild(chartCard(spec)));
  if (res.pulse) {
    renderPulse($(".pulse", card), res.pulse);
    // summary-type questions: lead with the Pulse story, supporting charts after
    if (["overview", "aggregate"].includes(res.interpretation?.intent)) $(".notes", card).after($(".pulse", card));
  }
  if (res.insights && res.insights.length) {
    $(".insights", card).innerHTML = res.insights.map((i) => `<li>${md(i)}</li>`).join("");
    if (!res.pulse) $(".details", card).open = true;
  } else $(".details", card).remove();
  if (res.table && res.table.rows.length) {
    $(".tablewrap", card).innerHTML = tableHtml(res.table);
    $(".datatable summary", card).textContent = `Show data (${res.table.rows.length} rows)`;
  } else $(".datatable", card).remove();
  if (res.interpretation) $(".interp", card).replaceWith(interpHtml(res.interpretation, question, card, idx));
  else $(".interp", card).remove();
  const fu = $(".followups", card);
  (res.suggestions || []).slice(0, 5).forEach((s) => fu.appendChild(chip(s)));
  if (!fu.children.length) $(".followups-label", card).remove();
  return card;
}

// ------------------------------------------------------------------ pulse rendering
function deltaChip(p) {
  const arrow = p.sentiment === "neutral" ? "■" : (p.pct_fmt || "").startsWith("-") ? "▼" : "▲";
  return `<span class="delta-chip ${p.sentiment}">${arrow} ${esc((p.pct_fmt || "").replace(/^[+-]/, ""))}${p.delta_fmt ? ` · ${esc(p.delta_fmt)}` : ""}</span>`;
}
function metricTile(p, title) {
  const el = document.createElement("div");
  el.className = "metric-tile";
  el.innerHTML = `<div class="mname">${esc(title || p.metric.name)}</div><div class="mperiod">${esc(p.period_label)}</div>
    <div class="mvalue">${esc(p.value_fmt)}</div>${deltaChip(p)}<div class="vs">vs ${esc(p.compare_label)}</div>
    <div class="spark"><canvas></canvas></div>`;
  requestAnimationFrame(() => sparkline($("canvas", el), p.spark, p.sentiment));
  return el;
}
function insightCard(c) {
  const el = document.createElement("div");
  el.className = `icard ${c.sentiment}`;
  el.innerHTML = `<div class="tag">${esc(c.label)}</div><div class="ititle">${esc(c.title)}</div><div class="itext">${md(c.text)}</div>`;
  if (c.chart) {
    const box = document.createElement("div");
    box.className = "mini";
    if (c.chart.type === "hbar") box.style.height = Math.max(110, Math.min(260, 24 * c.chart.labels.length + 30)) + "px";
    box.innerHTML = "<canvas></canvas>";
    el.appendChild(box);
    requestAnimationFrame(() => drawChart($("canvas", box), c.chart, true));
  }
  return el;
}
function renderPulse(box, p, opts = {}) {
  box.innerHTML = "";
  const head = document.createElement("div");
  head.className = "pulse-head";
  head.appendChild(metricTile(p));
  const sum = document.createElement("div");
  sum.className = "summary-box";
  sum.innerHTML = `<div class="summary-title">◆ INSIGHTS SUMMARY</div>` + (p.summary || []).map((s) => `<p>${md(s)}</p>`).join("");
  head.appendChild(sum);
  box.appendChild(head);
  const cards = (p.cards || []).filter((c) => c.type !== "pop");
  const grid = document.createElement("div");
  grid.className = "insight-grid";
  const first = opts.all ? cards.length : 3;
  cards.slice(0, first).forEach((c) => grid.appendChild(insightCard(c)));
  box.appendChild(grid);
  if (cards.length > first) {
    const more = document.createElement("button");
    more.className = "linkbtn more-btn";
    more.type = "button";
    more.textContent = `Show ${cards.length - first} more insight${cards.length - first > 1 ? "s" : ""}`;
    more.onclick = () => { cards.slice(first).forEach((c) => grid.appendChild(insightCard(c))); more.remove(); };
    box.appendChild(more);
  }
}

function sparkline(canvas, spark, sentiment) {
  if (!spark || !spark.values.length) return;
  const color = sentiment === "bad" ? NEG : sentiment === "good" ? "#0a7d2c" : PALETTE[0];
  new Chart(canvas, { type: "line", data: { labels: spark.labels, datasets: [{ data: spark.values, borderColor: color, borderWidth: 2,
      pointRadius: spark.values.map((_, i) => (i === spark.values.length - 1 ? 3 : 0)), pointBackgroundColor: color, tension: 0.3, fill: false }] },
    options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: false },
      tooltip: { callbacks: { label: (c) => compact(c.parsed.y) } } }, scales: { x: { display: false }, y: { display: false } } } });
}

function tableHtml(t) {
  const head = t.columns.map((c) => `<th>${esc(c)}</th>`).join("");
  const body = t.rows.map((r) => "<tr>" + r.map((v) => typeof v === "number" ? `<td class="num">${v.toLocaleString(undefined, { maximumFractionDigits: 2 })}</td>` : `<td>${esc(v ?? "")}</td>`).join("") + "</tr>").join("");
  return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

function interpHtml(it, question, card, idx) {
  const f = document.createElement("footer");
  f.className = "interp";
  const parts = [`Understood as <b>${esc(it.intent_label)}</b> (${Math.round(it.confidence * 100)}% sure)`];
  if (it.group) parts.push(`dashboard <b>${esc(it.group)}</b>`);
  else if (it.table) parts.push(`table <b>${esc(it.table)}</b>`);
  if (it.measures?.length) parts.push(`measure <b>${esc(it.measures.join(", "))}</b>`);
  if (it.dimensions?.length) parts.push(`by <b>${esc(it.dimensions.join(", "))}</b>`);
  f.innerHTML = parts.map((p) => `<span>${p}</span>`).join("") +
    `<span title="What the model saw after replacing your column/table/value names with placeholders">model input: <code>${esc(it.masked)}</code></span>` +
    `<button class="linkbtn" type="button">Fix interpretation</button>`;
  $("button", f).onclick = () => {
    const sel = document.createElement("select");
    sel.innerHTML = `<option value="">What did you mean?</option>` + intents.map((i) => `<option value="${i.id}">${esc(i.label)}</option>`).join("");
    sel.onchange = async () => {
      if (!sel.value) return;
      sel.disabled = true;
      await post("/api/feedback", { question, masked: it.masked, intent: sel.value }).catch(() => {});
      refreshModel();
      ask(question, sel.value, { el: card, idx });
    };
    $("button", f).replaceWith(sel);
  };
  return f;
}

// ------------------------------------------------------------------ charts
function chartCard(spec, big = false) {
  const card = document.createElement("div");
  card.className = "chart-card" + (big ? " big" : "");
  card.innerHTML = `<h4>${esc(spec.title || "")}</h4><div class="chart-box"><canvas></canvas></div>`;
  const n = (spec.labels || []).length;
  if (spec.type === "hbar") $(".chart-box", card).style.height = Math.max(200, Math.min(640, 26 * n + 50)) + "px";
  requestAnimationFrame(() => drawChart($("canvas", card), spec));
  return card;
}

function drawChart(canvas, spec, mini = false) {
  const pct = spec.format === "percent";
  const fmt = (v) => compact(v, pct);
  const visible = (spec.series || []).filter((s) => !String(s.style || "").startsWith("band"));
  const legend = { display: visible.length > 1, position: "bottom", labels: { boxWidth: 10, font: { size: mini ? 10 : 12 }, filter: (it) => !/80% range/.test(it.text) } };
  const grid = { color: "#eef0f3" };
  const tick = { font: { size: mini ? 10 : 12 } };
  const base = { responsive: true, maintainAspectRatio: false, animation: { duration: 250 },
    interaction: { mode: "index", intersect: false },
    plugins: { legend, tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${fmt(c.parsed.y ?? c.parsed.x)}` } } } };
  let cfg;
  if (spec.type === "scatter") {
    const pts = spec.series.find((s) => s.points);
    const line = spec.series.find((s) => s.line);
    cfg = { type: "scatter", data: { datasets: [
        { label: pts.name, data: pts.points.map(([x, y]) => ({ x, y })), backgroundColor: PALETTE[0] + "88", pointRadius: 3, pointHoverRadius: 5 },
        line && { type: "line", label: line.name, data: line.line.map(([x, y]) => ({ x, y })), borderColor: PALETTE[1], borderWidth: 2, pointRadius: 0 },
      ].filter(Boolean) },
      options: { ...base, interaction: { mode: "nearest", intersect: true },
        plugins: { legend, tooltip: { callbacks: { label: (c) => `${spec.x_title}: ${compact(c.parsed.x)}, ${spec.y_title}: ${compact(c.parsed.y)}` } } },
        scales: { x: { title: { display: true, text: spec.x_title }, grid, ticks: { callback: (v) => compact(v) } },
                  y: { title: { display: true, text: spec.y_title }, grid, ticks: { callback: (v) => compact(v) } } } } };
  } else if (spec.type === "line") {
    let ci = 0;
    const datasets = spec.series.map((s) => {
      const st = s.style || "solid";
      if (st === "band_upper") return { label: s.name, data: s.data, borderWidth: 0, pointRadius: 0, backgroundColor: PALETTE[1] + "26", fill: "+1" };
      if (st === "band_lower") return { label: s.name, data: s.data, borderWidth: 0, pointRadius: 0, fill: false };
      if (st === "points") return { label: s.name, data: s.data, showLine: false, pointRadius: 6, pointHoverRadius: 8,
        backgroundColor: NEG, borderColor: "#fff", borderWidth: 2 };
      const color = st === "dashed" && spec.series[0].name === "Actual" ? PALETTE[1] : (st === "dashed" ? "#9aa1ab" : PALETTE[ci++ % PALETTE.length]);
      return { label: s.name, data: s.data, borderColor: color, backgroundColor: color, borderWidth: 2, pointRadius: s.data.length > 40 || mini ? (mini ? s.data.map((_, i) => (i === s.data.length - 1 ? 3 : 0)) : 0) : 2.5,
        borderDash: st === "dashed" ? [6, 4] : [], spanGaps: false, tension: 0.25 };
    });
    cfg = { type: "line", data: { labels: spec.labels, datasets },
      options: { ...base, scales: { x: { grid: { display: false }, ticks: { ...tick, maxTicksLimit: mini ? 6 : 12, autoSkip: true, maxRotation: 0 } }, y: { grid, ticks: { ...tick, callback: fmt, maxTicksLimit: mini ? 4 : 8 } } } } };
  } else {
    const horizontal = spec.type === "hbar";
    const stacked = spec.type === "stacked";
    const hist = spec.type === "histogram";
    const hl = spec.highlight;
    const datasets = spec.series.map((s, i) => ({ label: s.name, data: s.data,
      backgroundColor: spec.series.length === 1 && !hist
        ? s.data.map((v, j) => (v < 0 ? NEG : hl !== undefined && hl !== null ? (j === hl ? PALETTE[0] : PALETTE[0] + "55") : PALETTE[0]))
        : PALETTE[i % PALETTE.length],
      borderRadius: hist ? 0 : 4, borderSkipped: "start", borderColor: "#fff", borderWidth: hist ? 1 : (stacked ? { top: 2 } : 0),
      categoryPercentage: hist ? 1 : 0.8, barPercentage: hist ? 1 : 0.9, maxBarThickness: mini ? 22 : 48 }));
    const valueAxis = { grid, stacked, ticks: { ...tick, callback: fmt, maxTicksLimit: mini ? 4 : 8 } };
    const catAxis = { grid: { display: false }, stacked, ticks: { ...tick, autoSkip: !horizontal, maxRotation: mini ? 0 : 45 } };
    cfg = { type: "bar", data: { labels: spec.labels, datasets },
      options: { ...base, indexAxis: horizontal ? "y" : "x", interaction: { mode: "index", intersect: false },
        plugins: { ...base.plugins, legend: { ...legend, display: legend.display && !mini }, tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${fmt(horizontal ? c.parsed.x : c.parsed.y)}` } } },
        scales: horizontal ? { x: valueAxis, y: catAxis } : { x: catAxis, y: valueAxis } } };
  }
  new Chart(canvas, cfg);
}

// ------------------------------------------------------------------ metrics page (Pulse-style)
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
    for (const m of metrics) {
      const el = document.createElement("div");
      el.className = "mcard";
      el.innerHTML = `<div class="mtable">${esc(m.metric.table)}</div>`;
      const tile = metricTile(m);
      tile.style.border = "none";
      tile.style.padding = "0";
      el.appendChild(tile);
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

// ------------------------------------------------------------------ connect modal
function setupModal() {
  const modal = $("#modal");
  const status = $("#modalStatus");
  let dbMode = "single";
  $("#openConnect").onclick = () => { modal.classList.remove("hidden"); status.textContent = ""; };
  $("#closeModal").onclick = () => modal.classList.add("hidden");
  modal.onclick = (e) => { if (e.target === modal) modal.classList.add("hidden"); };
  $$("#tabs button").forEach((b) => (b.onclick = () => {
    $$("#tabs button").forEach((x) => x.classList.toggle("active", x === b));
    $$(".tab-body").forEach((f) => f.classList.toggle("hidden", f.dataset.body !== b.dataset.tab));
    status.textContent = "";
  }));
  $$("#dbMode button").forEach((b) => (b.onclick = () => {
    dbMode = b.dataset.mode;
    $$("#dbMode button").forEach((x) => x.classList.toggle("active", x === b));
    $(".mode-single").classList.toggle("hidden", dbMode !== "single");
    $(".mode-multi").classList.toggle("hidden", dbMode !== "multi");
  }));
  $("#discoverBtn").onclick = async () => {
    const url = $("input[name=server_url]").value.trim();
    const list = $("#dbList");
    if (!url) { list.textContent = "Enter a server URL first."; return; }
    list.textContent = "Looking for databases…";
    try {
      const { databases } = await post("/api/discover-databases", { server_url: url });
      list.innerHTML = databases.length ? databases.map((d) => `<label><input type="checkbox" name="db" value="${esc(d)}" checked> ${esc(d)}</label>`).join("")
        : "No user databases found.";
    } catch (e) { list.textContent = e.message; }
  };
  const fileInput = $("#drop input");
  fileInput.onchange = () => {
    $("#drop span").innerHTML = [...fileInput.files].map((f) => esc(f.name)).join("<br>") || "Drop files here or click to browse";
    $("#drop").classList.toggle("has-files", fileInput.files.length > 0);
  };
  ["dragover", "drop"].forEach((ev) => $("#drop").addEventListener(ev, (e) => {
    e.preventDefault();
    if (ev === "drop") { fileInput.files = e.dataTransfer.files; fileInput.onchange(); }
  }));

  $$(".tab-body").forEach((form) => (form.onsubmit = async (e) => {
    e.preventDefault();
    const kind = form.dataset.body;
    const fd = new FormData(form);
    status.className = "modal-status";
    status.textContent = kind === "tableau" ? "Signing in to Tableau and downloading view data… this can take a minute." : "Connecting…";
    $("button.primary", form).disabled = true;
    try {
      let res;
      if (kind === "file") {
        if (!fileInput.files.length) throw new Error("Choose at least one file.");
        res = await api("/api/connect/file", { method: "POST", body: fd });
      } else if (kind === "sql" && dbMode === "single") {
        if (!fd.get("url")) throw new Error("Enter a connection URL.");
        res = await post("/api/connect/sql", { url: fd.get("url"), name: fd.get("name") || null, db_schema: fd.get("db_schema") || null,
          tables: fd.get("tables") ? fd.get("tables").split(",").map((s) => s.trim()).filter(Boolean) : null, query: fd.get("query") || null });
      } else if (kind === "sql") {
        const urls = (fd.get("urls") || "").split("\n").map((s) => s.trim()).filter(Boolean);
        const server = (fd.get("server_url") || "").trim();
        if (!urls.length && !server) throw new Error("Enter connection URLs, or a server URL.");
        const picked = $$("#dbList input[name=db]");
        const databases = picked.length ? picked.filter((x) => x.checked).map((x) => x.value) : null;
        if (server && picked.length && !databases.length) throw new Error("Tick at least one database.");
        status.textContent = "Connecting to each database…";
        res = await post("/api/connect/sql-multi", { urls, server_url: server || null, databases, combine: fd.get("combine") === "on", name: fd.get("name") || null });
      } else if (kind === "url") {
        const auth = fd.get("auth");
        res = await post("/api/connect/url", { url: fd.get("url"), name: fd.get("name") || null, headers: auth ? { Authorization: auth } : null });
      } else {
        res = await post("/api/connect/tableau", { server_url: fd.get("server_url"), site: fd.get("site") || "", token_name: fd.get("token_name"),
          token_secret: fd.get("token_secret"), project: fd.get("project") || null, workbook: fd.get("workbook") || null,
          max_views: Number(fd.get("max_views") || 25), include_datasources: fd.get("include_datasources") === "on" });
      }
      const n = res.source.tables.length;
      status.className = "modal-status ok";
      status.textContent = `Connected “${res.source.name}”: ${n} table${n === 1 ? "" : "s"} loaded.`;
      form.reset();
      $("#dbList").innerHTML = "";
      await loadSources();
      if (n) setPinned(res.source.tables[0].name);
      setTimeout(() => modal.classList.add("hidden"), 900);
    } catch (err) {
      status.className = "modal-status err";
      status.textContent = err.message;
    } finally {
      $("button.primary", form).disabled = false;
    }
  }));
}

async function refreshModel() {
  const { model, intents: list } = await api("/api/model");
  intents = list;
  $("#modelBadge").textContent = `Own NLU model · ${model.examples.toLocaleString()} training examples` +
    (model.feedback_examples ? ` + ${model.feedback_examples} learned from you` : "") + " · no LLM";
}

// ------------------------------------------------------------------ boot
$("#composer").onsubmit = (e) => { e.preventDefault(); const q = $("#q").value; $("#q").value = ""; ask(q); };
$("#newChat").onclick = newChat;
$("#clearChats").onclick = () => { if (confirm("Delete all chats saved in this browser?")) { chats = []; saveChats(); newChat(); } };
$$("#viewNav button").forEach((b) => (b.onclick = () => switchView(b.dataset.view)));
$("#grainSel").onchange = loadMetrics;
$("#compareSel").onchange = loadMetrics;
setupModal();
refreshModel();
loadChats();
loadSources().then(() => { if (chats.length && chats[0].messages.length) openChat(chats[0].id); else newChat(); });
