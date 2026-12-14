/* Shared rendering: answers, Pulse insights, charts. Used by the app and the public share page. */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
const NEG = "#ec4647";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const md = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/\*(.+?)\*/g, "<em>$1</em>");
/* small markdown for AI text: paragraphs, bullet/numbered lists, bold/italic */
function mdBlock(text) {
  const out = []; let list = null;
  const close = () => { if (list) { out.push(`</${list}>`); list = null; } };
  String(text ?? "").split(/\n/).forEach((raw) => {
    const line = raw.trim();
    let m;
    if (!line) { close(); return; }
    if ((m = line.match(/^[-*•]\s+(.*)$/))) { if (list !== "ul") { close(); out.push("<ul>"); list = "ul"; } out.push(`<li>${md(m[1])}</li>`); return; }
    if ((m = line.match(/^\d+[.)]\s+(.*)$/))) { if (list !== "ol") { close(); out.push("<ol>"); list = "ol"; } out.push(`<li>${md(m[1])}</li>`); return; }
    close();
    if ((m = line.match(/^#{1,6}\s+(.*)$/))) { out.push(`<p><strong>${md(m[1])}</strong></p>`); return; }
    out.push(`<p>${md(line)}</p>`);
  });
  close();
  return out.join("");
}
const aiBadge = (model) => `<span class="ai-badge" title="Written by ${esc(model || "AI")}">✨ AI${model ? " · " + esc(model) : ""}</span>`;

function setAiSummary(card, text, model, extra = null) {
  let box = $(".ai-summary", card);
  if (!box) { box = document.createElement("div"); box.className = "ai-summary"; $(".headline", card).after(box); }
  if (text === null) { box.innerHTML = `${aiBadge(model)}<span class="muted">Writing a business insight…</span>`; return; }
  const list = (title, items) => (items && items.length ? `<div class="ai-block"><div class="ai-sub">${title}</div><ul>${items.map((i) => `<li>${md(i)}</li>`).join("")}</ul></div>` : "");
  const x = extra || {};
  const grid = list("Recommended actions", x.recommendations) + list("Risks to watch", x.risks);
  box.innerHTML = `${aiBadge(model)}${mdBlock(text)}${grid ? `<div class="ai-grid">${grid}</div>` : ""}${list("Questions to ask next", x.next_questions)}`;
}
function setAiError(card, message) {
  let box = $(".ai-summary", card);
  if (!box) { box = document.createElement("div"); box.className = "ai-summary"; $(".headline", card).after(box); }
  box.classList.add("ai-error");
  box.innerHTML = `${aiBadge()}<span class="muted">AI insight unavailable: ${esc(message)}</span>`;
}

const plain = (s) => String(s ?? "").replace(/\*\*/g, "").replace(/[▲▼■]/g, "");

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

function applyChartTheme() {
  const cs = getComputedStyle(document.documentElement);
  Chart.defaults.color = cs.getPropertyValue("--text-2").trim() || "#5f6670";
  Chart.defaults.borderColor = cs.getPropertyValue("--grid").trim() || "#eef0f3";
  Object.values(Chart.instances || {}).forEach((c) => {
    Object.values(c.options.scales || {}).forEach((sc) => { if (sc.grid && sc.grid.display !== false) sc.grid.color = Chart.defaults.borderColor; });
    c.update("none");
  });
}

/* ------------------------------------------------------------------ answer card */
function renderAnswerCard(res, question, opts = {}) {
  const card = document.createElement("article");
  card.className = "answer";
  card.innerHTML = `<div class="headline"></div><div class="notes"></div><div class="filters"></div><div class="kpis"></div>
    <div class="charts"></div><section class="pulse"></section>
    <details class="details"><summary>Analysis details</summary><ul class="insights"></ul></details>
    <details class="datatable"><summary>Show data</summary><div class="tablewrap"></div></details>
    <footer class="interp"></footer><div class="followups-label">Ask a follow-up</div><div class="chips followups"></div>`;
  $(".headline", card).innerHTML = md(res.headline);
  if (res.ai_answer) {
    const ai = document.createElement("div");
    ai.className = "ai-answer";
    ai.innerHTML = aiBadge(res.ai?.model) + (res.ai?.mode === "deep" ? `<span class="ai-badge deep">🧠 Deep analysis</span>` : "") + mdBlock(res.ai_answer) +
      ((res.ai_analyses || []).length ? `<details class="ai-steps"><summary>How I worked this out (${res.ai_analyses.length} ${res.ai_analyses.length === 1 ? "analysis" : "analyses"})</summary><ul>${
        res.ai_analyses.map((a) => `<li><b>${esc(a.question)}</b> — ${md(a.headline)}</li>`).join("")}</ul></details>` : "");
    $(".headline", card).replaceWith(ai);
  } else if (res.ai_summary) setAiSummary(card, res.ai_summary, res.ai_summary_model, res.ai_insight);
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
  if (res.interpretation && opts.interp) $(".interp", card).replaceWith(opts.interp(res.interpretation));
  else if (res.interpretation) $(".interp", card).innerHTML = interpText(res.interpretation);
  else $(".interp", card).remove();
  const fu = $(".followups", card);
  if (opts.chip) (res.suggestions || []).slice(0, 5).forEach((s) => fu.appendChild(opts.chip(s)));
  if (!fu.children.length) { $(".followups-label", card).remove(); fu.remove(); }
  return card;
}

function interpText(it) {
  const parts = [`Understood as <b>${esc(it.intent_label)}</b> (${Math.round(it.confidence * 100)}% sure)`];
  if (it.group) parts.push(`dashboard <b>${esc(it.group)}</b>`);
  else if (it.table) parts.push(`table <b>${esc(it.table)}</b>${it.source ? ` <span class="muted">· ${esc(it.source)}</span>` : ""}`);
  if (it.measures?.length) parts.push(`measure <b>${esc(it.measures.join(", "))}</b>`);
  if (it.dimensions?.length) parts.push(`by <b>${esc(it.dimensions.join(", "))}</b>`);
  return parts.map((p) => `<span>${p}</span>`).join("");
}

function tableHtml(t) {
  const head = t.columns.map((c) => `<th>${esc(c)}</th>`).join("");
  const body = t.rows.map((r) => "<tr>" + r.map((v) => typeof v === "number" ? `<td class="num">${v.toLocaleString(undefined, { maximumFractionDigits: 2 })}</td>` : `<td>${esc(v ?? "")}</td>`).join("") + "</tr>").join("");
  return `<table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

/* ------------------------------------------------------------------ pulse */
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

/* ------------------------------------------------------------------ charts */
function sparkline(canvas, spark, sentiment) {
  if (!spark || !spark.values.length) return;
  const color = sentiment === "bad" ? NEG : sentiment === "good" ? "#0a7d2c" : PALETTE[0];
  new Chart(canvas, { type: "line", data: { labels: spark.labels, datasets: [{ data: spark.values, borderColor: color, borderWidth: 2,
      pointRadius: spark.values.map((_, i) => (i === spark.values.length - 1 ? 3 : 0)), pointBackgroundColor: color, tension: 0.3, fill: false }] },
    options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: false },
      tooltip: { callbacks: { label: (c) => compact(c.parsed.y) } } }, scales: { x: { display: false }, y: { display: false } } } });
}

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
  const grid = { color: Chart.defaults.borderColor };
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
      if (st === "points") return { label: s.name, data: s.data, showLine: false, pointRadius: 6, pointHoverRadius: 8, backgroundColor: NEG, borderColor: "#fff", borderWidth: 2 };
      const color = st === "dashed" && spec.series[0].name === "Actual" ? PALETTE[1] : (st === "dashed" ? "#9aa1ab" : PALETTE[ci++ % PALETTE.length]);
      return { label: s.name, data: s.data, borderColor: color, backgroundColor: color, borderWidth: 2,
        pointRadius: mini ? s.data.map((_, i) => (i === s.data.length - 1 ? 3 : 0)) : (s.data.length > 40 ? 0 : 2.5),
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

/* ------------------------------------------------------------------ theme */
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("ie.theme", t); } catch {}
  applyChartTheme();
}
(function initTheme() {
  let t = "light";
  try { t = localStorage.getItem("ie.theme") || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"); } catch {}
  document.documentElement.dataset.theme = t;
  if (window.Chart) applyChartTheme();
})();
