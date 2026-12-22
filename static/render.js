/* Shared rendering: answers, Pulse insights, charts. Used by the app and the public share page. */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const PALETTE = ["#13756E", "#E39B2E", "#3D6FB6", "#9A5BB5", "#5FA36A", "#C9604A", "#2BA3B5", "#7A8A3C"];
const NEG = "#B9412B";
const REDUCED = (() => { try { return matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; } })();
/* charts grow in: bars one after another, lines drawn left to right */
function growAnimation(n, mini) {
  if (REDUCED) return false;
  const step = Math.min(60, 700 / Math.max(n, 1));
  return { duration: mini ? 700 : 900, easing: "easeOutQuart",
    delay: (ctx) => (ctx.type === "data" && ctx.mode === "default" ? ctx.dataIndex * step + (ctx.datasetIndex || 0) * 120 : 0) };
}
function drawLineAnimation(n) {
  if (REDUCED || n > 160) return growAnimation(n, false);
  const each = 1100 / Math.max(n, 1);
  const prevY = (ctx) => (ctx.index === 0 ? ctx.chart.scales.y.getPixelForValue(0)
    : ctx.chart.getDatasetMeta(ctx.datasetIndex).data[ctx.index - 1]?.getProps(["y"], true).y);
  return { x: { type: "number", easing: "linear", duration: each, from: NaN,
              delay: (ctx) => (ctx.type !== "data" || ctx.xStarted ? 0 : ((ctx.xStarted = true), ctx.index * each)) },
           y: { type: "number", easing: "linear", duration: each, from: prevY,
              delay: (ctx) => (ctx.type !== "data" || ctx.yStarted ? 0 : ((ctx.yStarted = true), ctx.index * each)) } };
}

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
/* {{good:up 12%}} / {{bad:down 4%}}: a figure marked by the server (or Claude) as good or bad news -> bold green / bold red */
const MARKS = /\{\{(good|bad):(.+?)\}\}/g;
const md = (s) => esc(s).replace(MARKS, '<strong class="num-$1">$2</strong>')
  .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/\*(.+?)\*/g, "<em>$1</em>");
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
const aiBadge = (model) => `<span class="ai-badge" title="Written by ${esc(model || "Claude")}">Claude${model ? " · " + esc(model) : ""}</span>`;

/* old saved answers may hold a raw (sometimes cut-off) JSON reply: recover the readable parts */
function salvageInsight(text, extra) {
  const t = String(text || "").trim();
  if (!t.startsWith("{")) return { summary: t, ...(extra || {}) };
  try { const d = JSON.parse(t); return { summary: d.headline || d.summary || "", insights: d.insights, recommendations: d.actions || d.recommendations,
    risks: d.watch || d.risks, next_questions: d.next_questions }; } catch {}
  const str = (k) => { const m = t.match(new RegExp(`"${k}"\\s*:\\s*"((?:[^"\\\\]|\\\\.)*)"`)); try { return m ? JSON.parse(`"${m[1]}"`) : ""; } catch { return ""; } };
  const arr = (k) => { const m = t.match(new RegExp(`"${k}"\\s*:\\s*\\[([\\s\\S]*?)\\]`)); if (!m) return [];
    return [...m[1].matchAll(/"((?:[^"\\]|\\.)*)"/g)].map((x) => { try { return JSON.parse(`"${x[1]}"`); } catch { return x[1]; } }); };
  return { summary: str("headline") || str("summary"), recommendations: arr("actions").length ? arr("actions") : arr("recommendations"),
    risks: arr("watch").length ? arr("watch") : arr("risks"), next_questions: arr("next_questions") };
}
const INSIGHT_TYPE = { trend: "Trend", driver: "Driver", detractor: "Detractor", outlier: "Unusual", forecast: "Forecast", concentration: "Concentration", risk: "Risk" };
function setAiSummary(card, text, model, extra = null, streaming = false) {
  let box = $(".ai-summary", card);
  if (!box) { box = document.createElement("div"); box.className = "ai-summary"; $(".headline", card).after(box); }
  box.classList.remove("ai-error");
  if (streaming) box.classList.add("live");
  box.classList.toggle("writing", streaming);
  if (text === null) {
    box.innerHTML = `<div class="pa-top">${aiBadge(model)}<span class="muted small pa-wait">Writing the insight… 0s</span></div>
      <div class="skel" style="height:18px;width:70%;margin:6px 0 14px"></div><div class="pa-cards"><div class="skel" style="height:86px"></div><div class="skel" style="height:86px"></div><div class="skel" style="height:86px"></div></div>`;
    return;
  }
  const d = salvageInsight(text, extra);
  const x = { ...(extra || {}), ...Object.fromEntries(Object.entries(d).filter(([, v]) => v && (!Array.isArray(v) || v.length))) };
  const pts = (x.insights || []).filter((p) => p && p.title);
  const list = (title, items, cls) => (items && items.length ? `<div class="pa-list ${cls}"><div class="pa-sub">${title}</div><ul>${items.map((i) => `<li>${md(i)}</li>`).join("")}</ul></div>` : "");
  box.innerHTML = `<div class="pa-top">${aiBadge(model)}</div>
    <p class="pa-headline">${md(x.summary || d.summary || "")}${streaming ? '<span class="caret"></span>' : ""}</p>
    ${pts.length ? `<div class="pa-cards">${pts.map((p) => `<div class="pa-card ${esc(p.sentiment || "neutral")}">
        <div class="pa-tag">${esc(INSIGHT_TYPE[p.type] || "Insight")}</div>
        <div class="pa-title">${md(p.title)}</div>${p.value ? `<div class="pa-value">${esc(p.value)}</div>` : ""}
        <div class="pa-detail">${md(p.detail || "")}</div></div>`).join("")}</div>` : ""}
    ${!streaming && x.checked && x.checked.removed ? `<p class="pa-checked">Checked against your data: ${x.checked.removed} statement${x.checked.removed > 1 ? "s" : ""} with figures that didn't match were left out.</p>` : ""}
    ${list("Recommended actions", x.recommendations, "pa-do") || list("Risks to watch", x.risks, "watch") ? `<div class="pa-foot">${list("Recommended actions", x.recommendations, "pa-do")}${list("Risks to watch", x.risks, "watch")}</div>` : ""}
    ${(x.next_questions || []).length ? `<div class="pa-next"><span class="pa-sub">Ask next</span>${x.next_questions.map((q) => `<button type="button" class="chip sm" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div>` : ""}`;
  $$("[data-q]", box).forEach((b) => (b.onclick = () => { if (typeof ask === "function") { if (typeof switchView === "function") switchView("ask"); ask(b.dataset.q); } }));
  if (!streaming) retranslate(card);              // the finished AI insight follows the card's language
}
function setAiError(card, message) {
  let box = $(".ai-summary", card);
  if (!box) { box = document.createElement("div"); box.className = "ai-summary"; $(".headline", card).after(box); }
  box.classList.add("ai-error");
  box.innerHTML = `${aiBadge()}<span class="muted">AI insight unavailable: ${esc(message)}</span>`;
}

const plain = (s) => String(s ?? "").replace(MARKS, "$2").replace(/\*\*/g, "").replace(/[▲▼■]/g, "");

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
  if (res && res.agent_brief) return renderBrief(res.agent_brief, opts);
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
    ai.innerHTML = aiBadge(res.ai?.model) + (res.ai?.mode === "deep" ? `<span class="ai-badge deep">Deep analysis</span>` : "") + mdBlock(res.ai_answer) +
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
  attachTranslator(card);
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
  sum.innerHTML = `<div class="summary-title">Insights summary</div>` + (p.summary || []).map((s) => `<p>${md(s)}</p>`).join("");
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
    options: { responsive: true, maintainAspectRatio: false, animation: drawLineAnimation(spark.values.length), plugins: { legend: { display: false },
      tooltip: { callbacks: { label: (c) => compact(c.parsed.y) } } }, scales: { x: { display: false }, y: { display: false } } } });
}

function chartCard(spec, big = false) {
  const card = document.createElement("div");
  card.className = "chart-card" + (big ? " big" : "");
  card.innerHTML = `<h4>${esc(spec.title || "")}</h4>${spec.caption ? `<p class="chart-caption">${md(spec.caption)}</p>` : ""}<div class="chart-box"><canvas></canvas></div>`;
  const n = (spec.labels || []).length;
  if (spec.type === "hbar") $(".chart-box", card).style.height = Math.max(200, Math.min(640, 26 * n + 50)) + "px";
  requestAnimationFrame(() => drawChart($("canvas", card), spec));
  return card;
}

function drawChart(canvas, spec, mini = false) {
  const pct = spec.format === "percent";
  const fmt = (v) => compact(v, pct);
  const visible = (spec.series || []).filter((s) => !String(s.style || "").startsWith("band"));
  const legend = { display: visible.length > 1 && !mini, position: "bottom", labels: { boxWidth: 10, font: { size: mini ? 10 : 12 }, filter: (it) => !/80% range/.test(it.text) } };
  const grid = { color: Chart.defaults.borderColor };
  const tick = { font: { size: mini ? 10 : 12 } };
  const npts = (spec.labels || []).length;
  const base = { responsive: true, maintainAspectRatio: false,
    animation: spec.type === "line" && !mini ? drawLineAnimation(npts) : growAnimation(npts, mini),
    interaction: { mode: "index", intersect: false },
    plugins: { legend, tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${fmt(c.parsed.y ?? c.parsed.x)}` } } } };
  let cfg;
  if (spec.type === "waterfall") {
    /* first and last bars are totals; the ones between float from the running total */
    const v = spec.series[0].data;
    let run = v[0];
    const data = v.map((x, i) => {
      if (i === 0 || i === v.length - 1) return [0, x];
      const seg = [run, run + x]; run += x; return seg;
    });
    const colors = v.map((x, i) => (i === 0 || i === v.length - 1 ? PALETTE[0] : x >= 0 ? "#2E9E62" : NEG));
    cfg = { type: "bar", data: { labels: spec.labels, datasets: [{ label: spec.series[0].name, data, backgroundColor: colors, borderRadius: 4, borderSkipped: false, maxBarThickness: 64 }] },
      options: { ...base, plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => {
        const i = c.dataIndex; return (i === 0 || i === v.length - 1 ? "Total: " : (v[i] >= 0 ? "+" : "")) + fmt(v[i]); } } } },
        scales: { x: { grid: { display: false }, ticks: tick }, y: { grid, ticks: { ...tick, callback: fmt } } } } };
  } else if (spec.type === "scatter") {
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
  lightenHover(cfg);
  new Chart(canvas, cfg);
}
/* Chart.js darkens bars and points on hover by default; use a lighter tint instead */
function lighter(c) {
  if (typeof c !== "string" || !/^#[0-9a-f]{6}/i.test(c)) return c;
  const n = parseInt(c.slice(1, 7), 16), mix = (v) => Math.round(v + (255 - v) * 0.3);
  const hex = "#" + [n >> 16, (n >> 8) & 255, n & 255].map((v) => mix(v).toString(16).padStart(2, "0")).join("");
  return hex + (c.length === 9 ? c.slice(7) : "");
}
function lightenHover(cfg) {
  (cfg.data.datasets || []).forEach((ds) => {
    if (!ds) return;
    const bg = ds.backgroundColor, bc = ds.borderColor;
    if (bg) ds.hoverBackgroundColor = Array.isArray(bg) ? bg.map(lighter) : lighter(bg);
    if (bc && typeof bc === "string") ds.hoverBorderColor = lighter(bc);
    if (ds.pointBackgroundColor) ds.pointHoverBackgroundColor = lighter(ds.pointBackgroundColor);
  });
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

/* ------------------------------------------------------------------ Insights Agent brief */
const PRIORITY = { now: "Act now", next: "Next", later: "Later" };
function renderBrief(b, opts = {}) {
  const el = document.createElement("article");
  el.className = "brief";
  const list = (items) => (items || []).map((i) => `<li>${md(i)}</li>`).join("");
  const kpis = (b.kpis || []).map((k) => `<div class="kpi ${esc(k.tone || "")}"><div class="label">${esc(k.label)}</div>
    <div class="value">${esc(k.value)}</div>${k.context ? `<div class="sub">${esc(k.context)}</div>` : ""}</div>`).join("");
  const findings = (b.findings || []).map((f) => `<div class="finding"><div><span class="impact ${esc(f.impact)}">${esc((f.impact || "").replace(/^./, (c) => c.toUpperCase()))} impact</span></div>
    <div><b>${md(f.title)}</b><p>${md(f.detail)}</p>${f.category ? `<small>${esc(f.category)}</small>` : ""}</div></div>`).join("");
  const decisions = (b.decisions || []).map((d) => `<div class="decision p-${esc(d.priority || "next")}">
    <div class="when"><span>${esc(PRIORITY[d.priority] || d.priority || "")}</span><span>${esc(d.owner || "")}</span></div>
    <b>${md(d.action)}</b><p>${md(d.why || "")}</p>${d.expected_impact ? `<p class="gain">${md(d.expected_impact)}</p>` : ""}</div>`).join("");
  const models = (b.models || []).map((m) => `<tr><td>${esc(m.purpose)}${m.target ? ` <span class="muted">· ${esc(m.target)}</span>` : ""}</td>
    <td>${esc(m.name || "")}</td><td>${m.score === null || m.score === undefined ? "–" : `${esc(m.metric || "")} ${esc(m.metric && /WAPE/.test(m.metric) ? (m.score * 100).toFixed(1) + "%" : m.score)}`}</td>
    <td>${m.quality ? `<span class="qual ${esc(m.quality)}">${esc(m.quality)}</span>` : ""}</td></tr>`).join("");
  const by = b.mode === "claude" ? aiBadge(b.model) : `<span class="ai-badge" title="Built-in ML models">Built-in ML models</span>`;
  el.innerHTML = `<div class="brief-top">${by}<span class="muted small">${b.elapsed_s ? `Investigated in ${b.elapsed_s}s` : ""}</span></div>
    ${b.notice ? `<div class="brief-notice">${esc(b.notice)}</div>` : ""}
    <h2 class="brief-headline">${md(b.headline)}</h2>
    <p class="brief-summary">${md(b.executive_summary || "")}</p>
    ${kpis ? `<div class="kpis">${kpis}</div>` : ""}
    ${decisions ? `<h3>Decisions to take</h3><div class="decisions">${decisions}</div>` : ""}
    ${findings ? `<h3>What the data shows</h3><div class="findings">${findings}</div>` : ""}
    <div class="charts-wrap"></div>
    <div class="brief-cols">
      ${(b.risks || []).length ? `<div><h3>Risks to watch</h3><ul class="plain">${list(b.risks)}</ul></div>` : ""}
      ${(b.next_questions || []).length ? `<div><h3>Questions to ask next</h3><div class="chips followups nq"></div></div>` : ""}
    </div>
    ${models ? `<details class="details"><summary>Models used and how accurate they were</summary>
      <div class="tablewrap"><table class="models"><thead><tr><th>Job</th><th>Model</th><th>Held-out accuracy</th><th>Quality</th></tr></thead><tbody>${models}</tbody></table></div></details>` : ""}`;
  if ((b.charts || []).length) {
    const wrap = $(".charts-wrap", el);
    wrap.innerHTML = `<h3>Evidence</h3><div class="charts"></div>`;
    b.charts.forEach((c) => $(".charts", wrap).appendChild(chartCard(c)));
  }
  const nq = $(".nq", el);
  if (nq) (b.next_questions || []).forEach((q) => nq.appendChild(opts.chip ? opts.chip(q) : Object.assign(document.createElement("span"), { className: "chip", textContent: q })));
  attachTranslator(el);
  return el;
}


/* ------------------------------------------------------------------ colour coding by direction and size of change */
const LOSS_WORDS = /\b(lose|loses|losing|loss|losses|lost|at risk|unusually low|below (?:their|the) usual|overdue|went quiet|go quiet)\b/i;
const INVERSE_WORDS = /\b(cost|costs|discount|discounts|expense|expenses|churn|returns?|delays?|defects?|complaints?|cancell?ations?)\b/i;
const UP_WORDS = /\b(up|grew|grow|growth|increased?|increases|rose|higher|record high|above|gains?|improved?|ahead|beat)\b/i;
const DOWN_WORDS = /\b(down|fell|falls? (?:by|to)|drop(?:ped|s)?|declined?|declines|decreased?|decreases|lower|below|shrank|shrinking|slow(?:ed|ing)?|behind|missed)\b/i;
function changeLevel(pct) {
  const a = Math.abs(Number(pct) || 0) * (Math.abs(pct) <= 1.5 ? 100 : 1);
  return a >= 20 ? 3 : a >= 8 ? 2 : a > 0 ? 1 : 0;
}
function toneOf(text) {
  const t = plain(text);
  if (LOSS_WORDS.test(t)) return { tone: "bad", level: 3 };
  let sign = 0, mag = 8;
  const m = t.match(/([+\-−▲▼])\s?(\d[\d,]*\.?\d*)\s?%/);
  if (m) { sign = "+▲".includes(m[1]) ? 1 : -1; mag = parseFloat(m[2].replace(/,/g, "")); }
  else if (UP_WORDS.test(t) && !DOWN_WORDS.test(t)) sign = 1;
  else if (DOWN_WORDS.test(t) && !UP_WORDS.test(t)) sign = -1;
  if (!sign) return { tone: "neutral", level: 0 };
  if (INVERSE_WORDS.test(t)) sign = -sign;
  return { tone: sign > 0 ? "good" : "bad", level: mag >= 20 ? 3 : mag >= 8 ? 2 : 1 };
}
const SIGNED = /(^|[\s(:,;])([+\-−▲▼]\s?\d[\d,]*(?:\.\d+)?\s?(?:%|[KMB]\b|pts\b|points\b)?)/g;
/* colour signed numbers inside the text nodes of an element (+ green, − red) */
function paintNumbers(el) {
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
  const nodes = [];
  while (walker.nextNode()) if (SIGNED.test(walker.currentNode.nodeValue)) nodes.push(walker.currentNode);
  nodes.forEach((n) => {
    if (n.parentElement && n.parentElement.closest(".num-pos, .num-neg, .num-good, .num-bad, .delta-chip, select, option")) return;
    const frag = document.createDocumentFragment();
    let last = 0;
    const v = n.nodeValue;
    v.replace(SIGNED, (all, pre, num, idx) => {
      frag.appendChild(document.createTextNode(v.slice(last, idx) + pre));
      const sp = document.createElement("span");
      sp.className = "+▲".includes(num.trim()[0]) ? "num-pos" : "num-neg";
      sp.textContent = num;
      frag.appendChild(sp);
      last = idx + all.length;
      return all;
    });
    frag.appendChild(document.createTextNode(v.slice(last)));
    n.replaceWith(frag);
  });
}
const TONE_SEL = ".insights li, .summary-box p, .finding, .pred-text, .ai-answer li, .trail .tsum, .minsight, .brief ul.plain li";
const PAINT_SEL = ".insights li, .summary-box p, .itext, .finding p, .pred-text, .ai-answer, .brief-summary, .decision p, .tsum, .minsight, .kpi .sub, .brief ul.plain li, .fc-card .muted, .pa-headline, .pa-detail";
function paintTones(root) {
  if (!root || root.nodeType !== 1) return;
  const pick = (sel) => (root.matches(sel) ? [root] : []).concat([...root.querySelectorAll(sel)]);
  pick(TONE_SEL).forEach((el) => {
    if (el.dataset.toned) return;
    el.dataset.toned = "1";
    const mark = el.querySelector(".num-good, .num-bad");   // the server already said whether this is good news
    const { tone, level } = mark ? { tone: mark.classList.contains("num-good") ? "good" : "bad", level: 2 } : toneOf(el.textContent);
    el.classList.add("tone", "tone-" + tone, "lv" + level);
  });
  // older saved results have no marks: fall back to colouring signed numbers (+ green, − red)
  pick(PAINT_SEL).forEach((el) => { if (!el.dataset.painted) { el.dataset.painted = "1"; if (!el.querySelector(".num-good, .num-bad")) paintNumbers(el); } });
}

/* "Needs your attention": the biggest movers across all metrics, coloured by whether the change is good or bad */
function renderAttention(box, metrics) {
  if (!box) return;
  const ms = (metrics || []).filter((m) => m.pct !== null && m.pct !== undefined && isFinite(m.pct))
    .sort((a, b) => Math.abs(b.pct) - Math.abs(a.pct)).slice(0, 5);
  if (!ms.length) { box.innerHTML = ""; return; }
  const bad = ms.filter((m) => m.sentiment === "bad").length;
  box.innerHTML = `<div class="att-head"><b>Needs your attention</b><span>${bad ? `${bad} metric${bad > 1 ? "s" : ""} moving the wrong way` : "all big movers are positive"} · latest period vs previous</span></div>
    <div class="att-row">${ms.map((m, i) => `<button type="button" class="att ${esc(m.sentiment)} l${changeLevel(m.pct)}" data-id="${esc(m.metric.id)}" style="--i:${i}">
      <span class="att-arrow">${m.pct >= 0 ? "▲" : "▼"}</span>
      <span class="att-body"><b>${esc(m.metric.name)}</b><span class="att-pct">${esc(m.pct_fmt || "")}</span>
      <small>${esc(m.value_fmt)} · ${esc(m.period_label)}</small></span>
      ${i === 0 && m.sentiment === "bad" ? '<span class="att-ping" aria-hidden="true"></span>' : ""}</button>`).join("")}</div>`;
  $$(".att", box).forEach((b) => (b.onclick = () => {
    if (typeof switchView === "function") { switchView("metrics"); setTimeout(() => window.openMetric && openMetric(b.dataset.id), 300); }
  }));
}

/* ------------------------------------------------------------------ translator: English · বাংলা · हिन्दी
   One switch per insight (answer, brief, metric) or per page. The server's built-in translator does the work with no AI;
   Claude only helps with free-written text, when it is set up. Every figure and good/bad colour must survive unchanged,
   or that sentence stays in English. */
const TR_LANGS = [["en", "EN", "English"], ["bn", "বাংলা", "Bengali"], ["hi", "हिन्दी", "Hindi"]];
const TR_SEL = [".headline", ".notes > div", ".kpi .label", ".kpi .sub", ".chart-card h4", ".chart-caption", ".summary-title", ".summary-box p",
  ".icard .tag", ".icard .ititle", ".icard .itext", ".insights li", ".details > summary", ".pa-headline", ".pa-tag", ".pa-title", ".pa-detail",
  ".pa-sub", ".pa-list li", ".pa-checked", ".ai-answer > p", ".ai-answer li", ".brief-headline", ".brief-summary", ".finding b", ".finding p",
  ".finding small", ".decision b", ".decision p", ".brief ul.plain li", ".brief h3", ".mname", ".mperiod", ".vs", ".mstory", ".minsight",
  ".pred-text", ".sec-head h2", ".fc-card .muted", ".att-head b", ".att-head span", ".followups-label", ".tsum"].join(", ");
const TR_ORIG = new WeakMap();

/* the element's text with its formatting as marks, so the translation can be drawn the same way */
function toMarked(node) {
  let out = "";
  node.childNodes.forEach((n) => {
    if (n.nodeType === 3) { out += n.nodeValue; return; }
    if (n.nodeType !== 1) return;
    const inner = toMarked(n);
    if (n.matches("strong.num-good, .num-pos")) out += `{{good:${inner}}}`;
    else if (n.matches("strong.num-bad, .num-neg")) out += `{{bad:${inner}}}`;
    else if (n.matches("strong, b")) out += `**${inner}**`;
    else if (n.matches("em, i")) out += `*${inner}*`;
    else if (n.matches("br")) out += " ";
    else out += inner;
  });
  return out.replace(/\s+/g, " ").trim();
}
function trTargets(root) {
  const all = [...root.querySelectorAll(TR_SEL)].filter((el) => !el.closest(".tr-bar") && el.textContent.trim()
    && !el.querySelector("canvas, button, input, select, textarea, details") && !/^[\d\s.,%KMB+\-−–:/()]*$/.test(el.textContent.trim()));
  return all.filter((el) => !all.some((o) => o !== el && o.contains(el)));       // outermost only
}
function trRestore(root) {
  trTargets(root).forEach((el) => { const o = TR_ORIG.get(el); if (o && el.lang) { el.innerHTML = o.html; el.removeAttribute("lang"); } });
}
function trSetBar(bar, lang) {
  $$("button[data-lang]", bar).forEach((b) => { b.classList.toggle("on", b.dataset.lang === lang); b.setAttribute("aria-pressed", b.dataset.lang === lang); });
}
async function translateIn(root, lang) {
  const bar = root._trBar;
  root._trLang = lang;
  if (bar) trSetBar(bar, lang);
  if (lang === "en") { trRestore(root); return; }
  const els = trTargets(root).filter((el) => el.lang !== lang);
  els.forEach((el) => { if (!el.lang) TR_ORIG.set(el, { html: el.innerHTML, src: toMarked(el) }); });
  if (!els.length) return;
  if (bar) bar.classList.add("busy");
  try {
    const r = await post("/api/translate", { lang, texts: els.map((el) => TR_ORIG.get(el).src) });
    if (root._trLang !== lang) return;                                        // switched again meanwhile
    els.forEach((el, i) => { el.innerHTML = md(r.texts[i]); el.lang = lang; });
    if (r.kept_english) toast(`${r.kept_english} sentence${r.kept_english > 1 ? "s stay" : " stays"} in English: no exact translation is available for ${r.kept_english > 1 ? "them" : "it"} yet.`, 3600);
  } catch (e) {
    toast(e.message || "Translation failed.", 4200);
    root._trLang = "en";
    if (bar) trSetBar(bar, "en");
    trRestore(root);
  } finally { if (bar) bar.classList.toggle("busy", false); }
}
/* a switch at the top of `host` that translates everything inside `root` */
function attachTranslator(host, root = host, opts = {}) {
  if (!host || location.pathname.startsWith("/s/") || typeof post !== "function" || root._trBar) return;
  const bar = document.createElement("div");
  bar.className = "tr-bar" + (opts.inline ? " inline" : "");
  bar.setAttribute("role", "group");
  bar.setAttribute("aria-label", "Read this insight in");
  bar.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3z"/></svg>`
    + TR_LANGS.map(([k, label, name]) => `<button type="button" data-lang="${k}" lang="${k}" title="${name}" aria-pressed="false">${label}</button>`).join("");
  root._trBar = bar;
  if (opts.inline) host.appendChild(bar); else host.prepend(bar);
  $$("button[data-lang]", bar).forEach((b) => (b.onclick = (e) => {
    e.stopPropagation();
    stopSpeaking();                                                           // the voice follows the language: start again in the new one
    translateIn(root, b.dataset.lang);
  }));
  trSetBar(bar, "en");                                                        // always opens in English; a choice applies to this area only
  root._trLang = "en";
}
try { localStorage.removeItem("ie.lang"); } catch {}                          // forget a language remembered by earlier versions
/* new content arrived inside an already-translated area (AI insight finished, page reloaded): translate it too */
function retranslate(root) {
  if (root && root._trLang && root._trLang !== "en") translateIn(root, root._trLang);
}

/* ------------------------------------------------------------------ read aloud, in the language the insight is shown in
   The text is translated the same way as on screen, then read with a voice for that language. A sentence that stays in
   English is read with an English voice. If the device has no Bengali or Hindi voice, the English is read instead. */
const VOICE_LANG = { en: "en", bn: "bn", hi: "hi" };
const SAY_UNITS = {
  en: { K: " thousand", M: " million", B: " billion" },
  bn: { K: " হাজার", M: " মিলিয়ন", B: " বিলিয়ন" },
  hi: { K: " हज़ार", M: " मिलियन", B: " बिलियन" },
};
/* the language an element is shown in: that of the nearest area with a translator switch */
function shownLang(el) {
  for (let n = el; n; n = n.parentElement) if (n._trLang) return n._trLang;
  return "en";
}
function voicesReady() {
  const v = speechSynthesis.getVoices();
  if (v.length) return Promise.resolve(v);
  return new Promise((done) => {                                              // some browsers load the voice list late
    const t = setTimeout(() => done(speechSynthesis.getVoices()), 1200);
    speechSynthesis.addEventListener("voiceschanged", () => { clearTimeout(t); done(speechSynthesis.getVoices()); }, { once: true });
  });
}
function voiceFor(voices, lang) {
  const code = VOICE_LANG[lang] || "en";
  const ok = voices.filter((v) => (v.lang || "").toLowerCase().replace("_", "-").split("-")[0] === code);
  const region = lang === "en" ? null : "-in";
  return ok.find((v) => v.localService && region && v.lang.toLowerCase().replace("_", "-").endsWith(region))
    || ok.find((v) => v.default) || ok.find((v) => v.localService) || ok[0] || null;
}
/* plain words a voice reads well: no marks, 4.2K as "4.2 thousand" */
function sayable(text, lang) {
  const u = SAY_UNITS[lang] || SAY_UNITS.en;
  return plain(text).replace(/(\d)\s?([KMB])\b/g, (_, d, k) => d + u[k]).replace(/\bpts\b/g, lang === "en" ? "percentage points" : "pts")
    .replace(/\s+/g, " ").trim();
}
let SPEAK_BTN = null;
function stopSpeaking() {
  if (!("speechSynthesis" in window)) return;
  speechSynthesis.cancel();
  if (SPEAK_BTN) SPEAK_BTN.classList.remove("on");
  SPEAK_BTN = null;
}
/* read `parts` (English insight text, marks allowed) aloud in `lang`; the button shows it is speaking and stops it */
async function speakInsight(parts, lang, btn) {
  if (!("speechSynthesis" in window)) { toast("Read-aloud isn't supported in this browser."); return; }
  if (SPEAK_BTN === btn || speechSynthesis.speaking) { stopSpeaking(); return; }
  parts = parts.map((t) => String(t || "").trim()).filter(Boolean);
  if (!parts.length) return;
  SPEAK_BTN = btn;
  btn.classList.add("on");
  const voices = await voicesReady();
  let said = parts.map((t) => ({ text: t, lang: "en" }));
  if (lang && lang !== "en") {
    const name = (TR_LANGS.find((l) => l[0] === lang) || [])[2] || lang;
    if (!voiceFor(voices, lang)) {
      toast(`This device has no ${name} voice, so it reads in English. You can add one in your system's speech or accessibility settings.`, 5200);
    } else {
      try {
        const r = await post("/api/translate", { lang, texts: parts });
        said = parts.map((t, i) => ({ text: r.texts[i], lang: r.texts[i] !== t ? lang : "en" }));
      } catch (e) { toast(`Couldn't translate for reading aloud, so it reads in English. ${e.message || ""}`, 4200); }
    }
  }
  if (SPEAK_BTN !== btn) return;                                              // stopped while getting ready
  const en = voiceFor(voices, "en");
  said.forEach((p, i) => {
    const u = new SpeechSynthesisUtterance(sayable(p.text, p.lang));
    const v = voiceFor(voices, p.lang) || en;
    if (v) u.voice = v;
    u.lang = v ? v.lang : (p.lang === "en" ? "en-US" : p.lang + "-IN");
    u.rate = p.lang === "en" ? 1.02 : 0.95;
    if (i === said.length - 1) u.onend = u.onerror = () => { if (SPEAK_BTN === btn) stopSpeaking(); };
    speechSynthesis.speak(u);                                                 // one utterance a part: long ones get cut off in some browsers
  });
}
