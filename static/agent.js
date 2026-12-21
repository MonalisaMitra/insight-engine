/* Insights Agent view: start an investigation, show each model as it runs, render the decision brief. */
(function () {
  const LAST = "halsa.agent.last";
  let started = false;
  let polling = null;

  const EMPTY = `<div class="agent-empty">
    <div><svg viewBox="0 0 24 24"><path d="M3 17l5-5 4 3 8-9M15 6h5v5"/></svg><b>Forecasts</b>
      <p>Several time-series models compete on your own history; the most accurate one forecasts the next periods with an 80% range.</p></div>
    <div><svg viewBox="0 0 24 24"><path d="M4 20h16M7 16V9M12 16V4M17 16v-5"/></svg><b>Key drivers</b>
      <p>Linear, random forest and gradient boosting models are tested on held-out data to find what really moves profit, revenue or win rate.</p></div>
    <div><svg viewBox="0 0 24 24"><circle cx="7" cy="8" r="3"/><circle cx="17" cy="7" r="2"/><circle cx="15" cy="17" r="4"/></svg><b>Segments</b>
      <p>Customers, accounts or products are clustered by recency, frequency and value, so you can see who matters and who is slipping away.</p></div>
    <div><svg viewBox="0 0 24 24"><path d="M3 12h4l2-5 3 10 2-5h7"/></svg><b>Anomalies</b>
      <p>Unusual periods and records are flagged against a robust baseline before they distort a decision.</p></div></div>`;

  function chipToAsk(text) {
    const b = document.createElement("button");
    b.className = "chip"; b.type = "button"; b.textContent = text;
    b.onclick = () => { switchView("ask"); if (!current()) newChat(); ask(text); };
    return b;
  }

  async function meta() {
    const m = $("#agentMeta");
    let s = null;
    try { s = await api("/api/scope"); } catch {}
    const scope = s ? `Looks at ${s.tables} table${s.tables === 1 ? "" : "s"} from ${s.connections.length} connection${s.connections.length === 1 ? "" : "s"} switched on for chat.` : "";
    const who = aiInfo.enabled && !aiInfo.blocked
      ? `Claude (${esc((aiInfo.models || {}).agent || aiInfo.model)}) plans the investigation and writes the brief.`
      : `Claude isn't connected, so the built-in models write the brief. Add <code>ANTHROPIC_API_KEY</code> in Render to switch Claude on.`;
    m.innerHTML = `${who} ${scope}`;
  }

  function trailItem(s) {
    const li = document.createElement("li");
    li.className = s.state;
    li.innerHTML = `<span class="tdot" aria-hidden="true"></span><div class="tlabel">${esc(s.label)}</div>
      ${s.summary ? `<div class="tsum">${md(s.summary)}</div>` : ""}<div class="ttime">${s.t}s</div>`;
    return li;
  }

  function paintTrail(steps, running) {
    const ol = $("#agentTrail");
    ol.classList.remove("hidden");
    const items = steps.map(trailItem);
    if (running) {
      const wait = trailItem({ state: "running", label: steps.length ? "Deciding the next step" : "Reading the data model", summary: "", t: "…" });
      if (!steps.length || steps[steps.length - 1].state !== "running") items.push(wait);
    }
    // keep existing nodes so finished steps don't re-animate
    items.forEach((li, i) => {
      const old = ol.children[i];
      if (!old) ol.appendChild(li);
      else if (old.className !== li.className || old.innerHTML !== li.innerHTML) old.replaceWith(li);
    });
    while (ol.children.length > items.length) ol.lastChild.remove();
  }

  function showBrief(brief, question) {
    const res = { agent_brief: brief, headline: brief.headline, ai_answer: brief.executive_summary, suggestions: [] };
    const card = answerCard(res, question || "Business insights brief", null);
    const nq = $(".nq", card);
    if (nq) { nq.innerHTML = ""; (brief.next_questions || []).forEach((q) => nq.appendChild(chipToAsk(q))); }
    $("[data-act=schedule]", card)?.remove();
    $$("[data-act=up], [data-act=down]", card).forEach((b) => b.remove());
    const box = $("#agentResult");
    box.innerHTML = "";
    box.appendChild(card);
  }

  async function run(e) {
    e && e.preventDefault();
    if (polling) return;
    const question = $("#agentQ").value.trim();
    const btn = $("#agentRun");
    btn.disabled = true; btn.textContent = "Investigating…";
    $("#agentForm").classList.add("running");
    $("#agentResult").innerHTML = "";
    $("#agentTrail").innerHTML = "";
    paintTrail([], true);
    try {
      const { job_id } = await post("/api/agent/run", { question });
      polling = setInterval(async () => {
        let j;
        try { j = await api(`/api/agent/jobs/${job_id}`); } catch (err) { stop(); fail(err.message); return; }
        paintTrail(j.steps || [], j.status === "running");
        if (j.status === "done") {
          stop();
          showBrief(j.result, question);
          lsSet(LAST, { brief: j.result, question, steps: j.steps, at: Date.now() });
          $("#agentResult").scrollIntoView({ behavior: "smooth", block: "start" });
        } else if (j.status === "error") { stop(); fail(j.error); }
      }, 900);
    } catch (err) { stop(); fail(err.message); }
  }

  function stop() {
    clearInterval(polling); polling = null;
    const btn = $("#agentRun");
    btn.disabled = false; btn.textContent = "Run investigation";
    $("#agentForm").classList.remove("running");
  }

  function fail(msg) {
    $("#agentResult").innerHTML = `<div class="answer error-card"><div class="headline">The investigation stopped: ${esc(msg)}</div>
      <div class="muted">Check that a connection is switched on for chat under Data, then run it again.</div></div>`;
  }

  window.initAgentView = function () {
    meta();
    if (started) return;
    started = true;
    $("#agentForm").onsubmit = run;
    const last = lsGet(LAST, null);
    if (last && last.brief) {
      $("#agentQ").value = last.question || "";
      paintTrail(last.steps || [], false);
      showBrief(last.brief, last.question);
    } else {
      $("#agentResult").innerHTML = EMPTY;
    }
  };
})();
