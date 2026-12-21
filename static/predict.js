/* Predictions page: forecasts, customer outlook, what-if simulator, growth breakdown, profit leaks. */
(function () {
  let table = "";
  let loadedFor = null;
  const skel = (h = 140) => `<div class="skel" style="height:${h}px"></div>`;
  const qs = () => (table ? "?table=" + encodeURIComponent(table) : "");
  const pretty = (s) => String(s || "").replace(/_/g, " ");
  const errBox = (msg) => `<div class="pred-empty">${esc(msg)}</div>`;
  /* a section still computing on the server: show a note and try again shortly */
  const retryLater = (fn, r) => { if (r && r.pending) { setTimeout(fn, 15000); return true; } return false; };

  function qualityBadge(q, extra) {
    return q ? `<span class="qual-pill ${esc(q)}" title="${esc(extra || "")}">${esc(q.replace(/^./, (c) => c.toUpperCase()))} accuracy</span>` : "";
  }

  /* ---------------- forecasts */
  async function loadForecasts() {
    const grid = $("#fcGrid");
    grid.innerHTML = [1, 2, 3, 4].map(() => `<div class="fc-card">${skel(170)}</div>`).join("");
    let r;
    try { r = await api("/api/predict/forecasts?periods=3"); } catch (e) { grid.innerHTML = errBox(e.message); return; }
    const list = Array.isArray(r.forecasts) ? r.forecasts : [];
    if (!list.length) { grid.innerHTML = errBox(r.forecasts?.error || "No metric has enough history to forecast yet."); retryLater(loadForecasts, r.forecasts); return; }
    $("#fcMeta").textContent = `Next 3 ${list[0].grain === "M" ? "months" : list[0].grain === "W" ? "weeks" : "days"} · models chosen by backtest`;
    grid.innerHTML = "";
    list.forEach((f) => {
      const ch = f.change_vs_previous_pct;
      const good = ch === null ? "neutral" : (ch >= 0) === (f.polarity >= 0) ? "good" : "bad";
      const el = document.createElement("article");
      el.className = `fc-card ${good} l${changeLevel(ch)}`;
      el.innerHTML = `<div class="fc-top"><b>${esc(f.name)}</b><span class="muted small">${esc(f.table)}</span></div>
        <div class="fc-val"><span class="mvalue">${esc(compact(f.total))}</span>
          ${ch === null ? "" : `<span class="delta-chip ${good}">${ch >= 0 ? "▲" : "▼"} ${Math.abs(ch).toFixed(1)}%</span>`}</div>
        <div class="muted small">expected next ${f.periods} · first: ${esc(f.next.period)} ${esc(compact(f.next.value))}
          <span class="range">(${esc(compact(f.next.low))}–${esc(compact(f.next.high))})</span></div>
        <div class="fc-chart"><canvas></canvas></div>
        <div class="fc-foot">${qualityBadge(f.quality, f.method)}${f.error_pct !== null ? `<span class="muted small">±${f.error_pct}% backtest error</span>` : ""}</div>`;
      grid.appendChild(el);
      const spec = { ...f.chart, labels: f.chart.labels.slice(-18), series: f.chart.series.map((s) => ({ ...s, data: s.data.slice(-18) })) };
      requestAnimationFrame(() => drawChart($("canvas", el), spec, true));
    });
  }

  /* ---------------- customer outlook */
  async function loadCustomers() {
    const body = $("#custBody");
    body.innerHTML = skel(60) + skel(200);
    let r;
    try { r = await api("/api/predict/customers" + qs()); } catch (e) { body.innerHTML = errBox(e.message); return; }
    if (r.error) { body.innerHTML = errBox(r.error); $("#custMeta").textContent = ""; retryLater(loadCustomers, r); return; }
    const m = r.models[r.models.length - 1] || {};
    $("#custMeta").textContent = `as of ${r.as_of} · ${r.customers} ${r.entity_noun}`;
    const max = Math.max(1, ...r.top_at_risk.map((x) => Math.max(x.last_window_value, x.compare_value)));
    const cmpLabel = r.compare_label || `expected next ${r.horizon_days} days`;
    body.innerHTML = `<div class="kpis tight">
        <div class="kpi"><div class="label">Expected from existing ${esc(r.entity_noun)} · next ${r.horizon_days}d</div><div class="value">${esc(compact(r.expected_value_next))}</div>
          ${r.expected_change_pct !== null ? `<div class="sub delta ${r.expected_change_pct >= 0 ? "up" : "down"}">${r.expected_change_pct >= 0 ? "+" : ""}${r.expected_change_pct}% vs last ${r.horizon_days}d</div>` : ""}</div>
        <div class="kpi"><div class="label">${esc(r.entity_noun)} at risk</div><div class="value">${r.at_risk_count}</div></div>
        <div class="kpi bad"><div class="label">Value at risk</div><div class="value">${esc(compact(r.value_at_risk))}</div></div></div>
      <p class="pred-text">${md(r.findings[1] || "")}</p>
      <div class="risk-list">${r.top_at_risk.slice(0, 7).map((x) => `
        <div class="risk-row"><span class="rn">${esc(x.name)}</span>
          <span class="rbar"><i style="--w:${(x.last_window_value / max) * 100}%"></i><i class="exp" style="--w:${(x.compare_value / max) * 100}%"></i></span>
          <span class="rv">${x.p_quiet !== null ? `${Math.round(x.p_quiet * 100)}% risk` : x.change_pct !== null ? `${x.change_pct > 0 ? "+" : ""}${x.change_pct}%` : ""}</span></div>`).join("")}</div>
      <div class="legend-row"><span><i class="lg last"></i>last ${r.horizon_days} days</span><span><i class="lg exp"></i>${esc(cmpLabel)}</span></div>
      <div class="model-note">${r.models.map((x) => `${qualityBadge(x.quality)} <span>${esc(x.purpose)}: ${esc(x.name)}${
        x.backtest_total_error_pct !== undefined ? ` · total for all ${esc(r.entity_noun)} within ${x.backtest_total_error_pct}% in backtest` : ` · ${esc(x.metric)} ${x.score}`}</span>`).join("<br>")}</div>`;
  }

  /* ---------------- what-if */
  let wiTimer = null;
  async function loadWhatIf() {
    const body = $("#wiBody");
    body.innerHTML = skel(220);
    let o;
    try { o = await api("/api/predict/whatif" + qs()); } catch (e) { body.innerHTML = errBox(e.message); return; }
    if (o.error || !o.levers.length) { body.innerHTML = errBox(o.error || "Needs at least two measures to simulate."); return; }
    const lever = o.levers.find((l) => /discount|price|spend|cost/i.test(l)) || o.levers[0];
    body.innerHTML = `<div class="wi-form">
        <label>Outcome<select id="wiTarget">${o.targets.map((t) => `<option ${t === o.target ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></label>
        <label>If this changes<select id="wiLever">${o.levers.map((t) => `<option ${t === lever ? "selected" : ""}>${esc(t)}</option>`).join("")}</select></label>
      </div>
      <div class="wi-slider"><input type="range" id="wiChange" min="-30" max="30" step="1" value="-5" aria-label="Change">
        <output id="wiOut">-5</output></div>
      <div class="wi-result" id="wiResult">${skel(90)}</div>`;
    const run = () => {
      clearTimeout(wiTimer);
      const ch = Number($("#wiChange").value);
      $("#wiOut").textContent = (ch > 0 ? "+" : "") + ch + (/discount|rate|pct|margin/i.test($("#wiLever").value) ? " pts" : "%");
      wiTimer = setTimeout(async () => {
        const box = $("#wiResult");
        box.classList.add("busy");
        try {
          const r = await post("/api/predict/whatif", { table: table || null, target: $("#wiTarget").value, lever: $("#wiLever").value, change: ch });
          if (r.error) { box.innerHTML = errBox(r.error); if (r.pending) setTimeout(run, 15000); return; }
          const up = r.delta >= 0;
          box.innerHTML = `<div class="wi-big ${up ? "good" : "bad"}"><span class="wi-delta" data-to="${r.delta}">${up ? "+" : ""}${esc(compact(r.delta))}</span>
              <span class="wi-pct">${r.delta_pct !== null ? `${up ? "+" : ""}${r.delta_pct}%` : ""}</span></div>
            <div class="muted small">predicted change in ${esc(pretty(r.target))} over the same history (${esc(compact(r.baseline))} → ${esc(compact(r.scenario))})</div>
            <div class="wi-bars"><div><span>Now</span><i style="--w:${Math.min(100, (Math.abs(r.baseline) / Math.max(Math.abs(r.baseline), Math.abs(r.scenario))) * 100)}%"></i></div>
              <div><span>Scenario</span><i class="${up ? "good" : "bad"}" style="--w:${Math.min(100, (Math.abs(r.scenario) / Math.max(Math.abs(r.baseline), Math.abs(r.scenario))) * 100)}%"></i></div></div>
            <p class="hint">${esc(r.findings[1])} Model: ${esc(r.model.name)}, R² ${r.model.score} (${esc(r.model.quality)}).</p>`;
        } catch (e) { box.innerHTML = errBox(e.message); }
        finally { box.classList.remove("busy"); }
      }, 350);
    };
    ["wiTarget", "wiLever"].forEach((id) => ($("#" + id).onchange = run));
    $("#wiChange").oninput = run;
    run();
  }

  /* ---------------- growth */
  async function loadGrowth() {
    const body = $("#grBody");
    body.innerHTML = skel(240);
    let r;
    try { r = await api("/api/predict/growth" + qs()); } catch (e) { body.innerHTML = errBox(e.message); return; }
    if (r.error) { body.innerHTML = errBox(r.error); retryLater(loadGrowth, r); return; }
    $("#grMeta").textContent = r.period;
    const c = r.comparisons[0];
    body.innerHTML = `<p class="pred-text">${md(r.findings[0] || "")}</p><div class="chart-slot"></div>
      ${c && c.movers ? `<div class="movers"><div class="muted small">By ${esc(pretty(c.by))} vs ${esc(c.vs)}</div>${c.movers.slice().reverse().slice(0, 6).map((m) =>
        `<span class="mover ${m.change >= 0 ? "up" : "down"}">${esc(m.name)} <b>${m.change >= 0 ? "+" : ""}${esc(compact(m.change))}</b></span>`).join("")}</div>` : ""}
      ${r.findings[1] ? `<p class="pred-text muted">${md(r.findings[1])}</p>` : ""}`;
    if (r.charts[0]) $(".chart-slot", body).appendChild(chartCard(r.charts[0]));
  }

  /* ---------------- profit leaks */
  async function loadLeaks() {
    const body = $("#lkBody");
    body.innerHTML = skel(240);
    let r;
    try { r = await api("/api/predict/leaks" + qs()); } catch (e) { body.innerHTML = errBox(e.message); return; }
    if (r.error) { body.innerHTML = errBox(r.error); retryLater(loadLeaks, r); return; }
    const worst = Math.max(1, ...r.segments.map((s) => -s.loss));
    body.innerHTML = `<div class="kpis tight"><div class="kpi bad"><div class="label">Lost on loss-making records</div><div class="value">${esc(compact(-r.loss_from_losing_records))}</div>
        <div class="sub">${r.losing_share_pct}% of records</div></div>
        <div class="kpi"><div class="label">Total ${esc(pretty(r.profit))}</div><div class="value">${esc(compact(r.total_profit))}</div></div></div>
      ${r.findings[1] ? `<p class="pred-text">${md(r.findings[1])}</p>` : ""}
      <div class="leak-list">${r.segments.slice(0, 6).map((s) => `<div class="leak"><span>${esc(s.segment)}</span>
        <span class="lbar"><i style="--w:${(-s.loss / worst) * 100}%"></i></span><b>${esc(compact(s.loss))}</b></div>`).join("") || `<div class="pred-empty">No segment loses money overall.</div>`}</div>
      <div class="chart-slot"></div>`;
    if (r.charts[0]) $(".chart-slot", body).appendChild(chartCard(r.charts[0]));
  }

  function loadAll() {
    loadedFor = table;
    loadForecasts(); loadCustomers(); loadWhatIf(); loadGrowth(); loadLeaks();
  }

  window.initPredictView = async function () {
    const sel = $("#predTable");
    if (!sel.options.length) {
      try {
        const t = await api("/api/predict/tables");
        sel.innerHTML = t.tables.map((n) => `<option ${n === t.main ? "selected" : ""}>${esc(n)}</option>`).join("");
        table = t.main || "";
      } catch {}
      sel.onchange = () => { table = sel.value; loadAll(); };
    }
    if (loadedFor !== table || !$("#fcGrid").children.length) loadAll();
  };
})();
