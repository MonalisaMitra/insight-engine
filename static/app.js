/* Insight Engine front end: plain JS + Chart.js, no build step. */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const SESSION = (crypto.randomUUID && crypto.randomUUID()) || String(Math.random()).slice(2);
const PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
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

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}
const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

// ------------------------------------------------------------------ sources
async function loadSources() {
  const { sources } = await api("/api/sources");
  const box = $("#sources");
  box.innerHTML = "";
  const scope = $("#scope");
  scope.innerHTML = `<label><input type="radio" name="scope" value="" ${pinnedTable ? "" : "checked"}> Auto-detect table</label>`;
  if (!sources.length) box.innerHTML = `<div class="hint">Nothing connected yet.</div>`;
  for (const s of sources) {
    const el = document.createElement("div");
    el.className = "source";
    el.innerHTML = `<div class="source-head"><div class="source-name" title="${esc(s.name)}">${esc(s.name)}<span class="source-type">${esc(s.type)}</span></div>
      <button class="icon" title="Disconnect">✕</button></div><ul></ul>
      ${s.warnings.length ? `<div class="warn">⚠ ${s.warnings.map(esc).join("<br>⚠ ")}</div>` : ""}`;
    $("button", el).onclick = async () => { await api(`/api/sources/${s.id}`, { method: "DELETE" }); if (s.tables.some(t => t.name === pinnedTable)) setPinned(""); loadSources(); };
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
  $$("input[name=scope]").forEach((r) => (r.onchange = () => setPinned("")));
  loadSuggestions();
}

function setPinned(name) {
  pinnedTable = name;
  $("#scopePill").textContent = name || "Auto";
  $$(".source li").forEach((li) => li.classList.toggle("active", li.dataset.table === name));
  const auto = $("input[name=scope]");
  if (auto) auto.checked = !name;
  loadSuggestions();
}

async function loadSuggestions() {
  const q = new URLSearchParams({ session_id: SESSION });
  if (pinnedTable) q.set("table", pinnedTable);
  const { suggestions } = await api("/api/suggestions?" + q);
  const box = $("#welcomeChips");
  if (!box) return;
  box.innerHTML = "";
  ["what data do you have?", ...suggestions].forEach((s) => box.appendChild(chip(s)));
}

function chip(text) {
  const b = document.createElement("button");
  b.className = "chip";
  b.type = "button";
  b.textContent = text;
  b.onclick = () => ask(text);
  return b;
}

// ------------------------------------------------------------------ asking
async function ask(question, forceIntent = null, replaceEl = null) {
  question = question.trim();
  if (!question) return;
  $("#welcome")?.remove();
  const thread = $("#thread");
  if (!replaceEl) {
    const qb = document.createElement("div");
    qb.className = "q-bubble";
    qb.innerHTML = `<span>${esc(question)}</span>`;
    thread.appendChild(qb);
  }
  const typing = document.createElement("div");
  typing.className = "typing";
  typing.textContent = "Analysing";
  replaceEl ? replaceEl.replaceWith(typing) : thread.appendChild(typing);
  typing.scrollIntoView({ behavior: "smooth", block: "end" });
  try {
    const res = await post("/api/ask", { question, session_id: SESSION, table: pinnedTable || null, force_intent: forceIntent });
    const card = renderAnswer(res, question);
    typing.replaceWith(card);
    card.scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    typing.className = "answer";
    typing.innerHTML = `<div class="headline">Something went wrong: ${esc(e.message)}</div>`;
  }
}

function renderAnswer(res, question) {
  const card = $("#answerTpl").content.firstElementChild.cloneNode(true);
  $(".headline", card).innerHTML = md(res.headline);
  $(".notes", card).innerHTML = (res.notes || []).map((n) => `<div>${md(n)}</div>`).join("");
  $(".filters", card).innerHTML = (res.filters_applied || []).map((f) => `<span>Filter: ${esc(f)}</span>`).join("");
  $(".kpis", card).innerHTML = (res.kpis || []).map((k) => `
    <div class="kpi"><div class="label">${esc(k.label)}</div><div class="value">${esc(k.value)}</div>
    ${k.delta ? `<div class="sub delta ${k.delta_dir || ""}">${esc(k.delta)}</div>` : ""}
    ${k.sub ? `<div class="sub">${esc(k.sub)}</div>` : ""}</div>`).join("");
  $(".insights", card).innerHTML = (res.insights || []).map((i) => `<li>${md(i)}</li>`).join("");
  const chartsBox = $(".charts", card);
  (res.charts || []).forEach((spec) => chartsBox.appendChild(chartCard(spec)));
  if (res.table && res.table.rows.length) {
    $(".tablewrap", card).innerHTML = tableHtml(res.table);
    $(".datatable summary", card).textContent = `Show data (${res.table.rows.length} rows)`;
  } else $(".datatable", card).remove();
  if (res.interpretation) $(".interp", card).replaceWith(interpHtml(res.interpretation, question, card));
  else $(".interp", card).remove();
  const fu = $(".followups", card);
  (res.suggestions || []).slice(0, 5).forEach((s) => fu.appendChild(chip(s)));
  return card;
}

function tableHtml(t) {
  const head = t.columns.map((c) => `<th>${esc(c)}</th>`).join("");
  const body = t.rows.map((r) => "<tr>" + r.map((v) => typeof v === "number" ? `<td class="num">${v.toLocaleString(undefined, { maximumFractionDigits: 2 })}</td>` : `<td>${esc(v ?? "")}</td>`).join("") + "</tr>").join("");
  return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

function interpHtml(it, question, card) {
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
      ask(question, sel.value, card);
    };
    $("button", f).replaceWith(sel);
  };
  return f;
}

// ------------------------------------------------------------------ charts
function chartCard(spec) {
  const card = document.createElement("div");
  card.className = "chart-card";
  card.innerHTML = `<h4>${esc(spec.title || "")}</h4><div class="chart-box"><canvas></canvas></div>`;
  const n = (spec.labels || []).length;
  if (spec.type === "hbar") $(".chart-box", card).style.height = Math.max(200, Math.min(640, 26 * n + 50)) + "px";
  requestAnimationFrame(() => drawChart($("canvas", card), spec));
  return card;
}

function drawChart(canvas, spec) {
  const pct = spec.format === "percent";
  const fmt = (v) => compact(v, pct);
  const visible = (spec.series || []).filter((s) => !String(s.style || "").startsWith("band"));
  const legend = { display: visible.length > 1, position: "bottom", labels: { boxWidth: 12, filter: (it) => !/80% range/.test(it.text) } };
  const grid = { color: "#eef0f3" };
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
        backgroundColor: PALETTE[7], borderColor: "#fff", borderWidth: 2 };
      const color = st === "dashed" && spec.series[0].name === "Actual" ? PALETTE[1] : (st === "dashed" ? "#9aa1ab" : PALETTE[ci++ % PALETTE.length]);
      return { label: s.name, data: s.data, borderColor: color, backgroundColor: color, borderWidth: 2, pointRadius: s.data.length > 40 ? 0 : 2.5,
        borderDash: st === "dashed" ? [6, 4] : [], spanGaps: false, tension: 0.25 };
    });
    cfg = { type: "line", data: { labels: spec.labels, datasets },
      options: { ...base, scales: { x: { grid: { display: false }, ticks: { maxTicksLimit: 12, autoSkip: true } }, y: { grid, ticks: { callback: fmt } } } } };
  } else {
    const horizontal = spec.type === "hbar";
    const stacked = spec.type === "stacked";
    const hist = spec.type === "histogram";
    const datasets = spec.series.map((s, i) => ({ label: s.name, data: s.data,
      backgroundColor: spec.series.length === 1 && !hist ? s.data.map((v) => (v < 0 ? PALETTE[7] : PALETTE[0])) : PALETTE[i % PALETTE.length],
      borderRadius: hist ? 0 : 4, borderSkipped: "start", borderColor: "#fff", borderWidth: hist ? 1 : (stacked ? { top: 2 } : 0),
      categoryPercentage: hist ? 1 : 0.8, barPercentage: hist ? 1 : 0.9, maxBarThickness: 48 }));
    const valueAxis = { grid, stacked, ticks: { callback: fmt } };
    const catAxis = { grid: { display: false }, stacked, ticks: { autoSkip: !horizontal, maxRotation: 45 } };
    cfg = { type: "bar", data: { labels: spec.labels, datasets },
      options: { ...base, indexAxis: horizontal ? "y" : "x", interaction: { mode: "index", intersect: false },
        plugins: { ...base.plugins, tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${fmt(horizontal ? c.parsed.x : c.parsed.y)}` } } },
        scales: horizontal ? { x: valueAxis, y: catAxis } : { x: catAxis, y: valueAxis } } };
  }
  new Chart(canvas, cfg);
}

// ------------------------------------------------------------------ connect modal
function setupModal() {
  const modal = $("#modal");
  const status = $("#modalStatus");
  $("#openConnect").onclick = () => { modal.classList.remove("hidden"); status.textContent = ""; };
  $("#closeModal").onclick = () => modal.classList.add("hidden");
  modal.onclick = (e) => { if (e.target === modal) modal.classList.add("hidden"); };
  $$("#tabs button").forEach((b) => (b.onclick = () => {
    $$("#tabs button").forEach((x) => x.classList.toggle("active", x === b));
    $$(".tab-body").forEach((f) => f.classList.toggle("hidden", f.dataset.body !== b.dataset.tab));
    status.textContent = "";
  }));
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
      } else if (kind === "sql") {
        res = await post("/api/connect/sql", { url: fd.get("url"), name: fd.get("name") || null, db_schema: fd.get("db_schema") || null,
          tables: fd.get("tables") ? fd.get("tables").split(",").map((s) => s.trim()).filter(Boolean) : null, query: fd.get("query") || null });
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
setupModal();
refreshModel();
loadSources();
