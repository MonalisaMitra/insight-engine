/* Private spaces, shared workspaces and unified sources (tables joined into one). Uses helpers from app.js. */

/* ================================================================ who is using this browser */
/* The server tells people sharing one browser apart by this name; privacy between browsers comes from an http-only cookie. */
function announceProfile() {
  const u = lsGet("ie.user", null) || {};
  document.cookie = `ie_who=${encodeURIComponent((u.email || u.name || "").toLowerCase().trim())}; path=/; max-age=34560000; SameSite=Lax${location.protocol === "https:" ? "; Secure" : ""}`;
}
const spaceKey = () => {
  const u = me() || {}, s = SESSION.space || {};
  return `${SESSION.enabled ? (SESSION.user || {}).id : (u.email || u.name || "")}|${s.id || "personal"}`.toLowerCase();
};

/* ================================================================ workspace menu (avatar) */
function spaceMenuHtml() {
  const s = SESSION.space || {};
  return `<button type="button" id="wsOpen">Workspaces<small class="ws-now">${esc(s.name || "My private space")}</small></button>`;
}
function bindSpaceMenu() { const b = $("#wsOpen"); if (b) b.onclick = () => { $("#avatarPop").classList.add("hidden"); openWorkspaces(); }; }

async function goToSpace(id) { await post("/api/workspaces/switch", { id }); location.reload(); }

async function openWorkspaces() {
  const r = await api("/api/workspaces");
  const row = (id, name, sub, on, manage) => `<div class="ws-row${on ? " on" : ""}"><div><b>${esc(name)}</b><small>${esc(sub)}</small></div>
    ${manage ? `<button type="button" class="btn sm" data-manage="${id}">People</button>` : ""}
    ${on ? `<span class="ws-here">You're here</span>` : `<button type="button" class="btn sm primary" data-go="${id}">Open</button>`}</div>`;
  openModal(`<h2>Workspaces</h2><p class="muted">Your private space is visible only to you. In a workspace, everyone you add sees the same connections, saved answers and schedules.</p>
    <div class="ws-list">
      ${r.accounts ? row("org", "Team workspace", "Set up by your admin", r.current.id === "org") : ""}
      ${row("personal", "My private space", "Only you", r.current.id === "personal")}
      ${r.items.map((w) => row(w.id, w.name, `${w.members} ${w.members === 1 ? "person" : "people"} · you are ${w.role === "owner" ? "the owner" : w.role === "editor" ? "an editor" : "a viewer"}`, r.current.id === w.id, true)).join("")}
    </div>
    <form class="form ws-new" id="wsForm"><label>Create a workspace<input name="name" required maxlength="200" placeholder="e.g. Sales analytics"></label>
      <label class="check"><input type="checkbox" name="bring"> Move everything from my private space into it. Everyone you add will see it.</label>
      <div class="auth-err" id="wsErr" role="alert"></div>
      <div class="modal-actions"><button class="btn" type="button" data-close>Close</button><button class="btn primary">Create workspace</button></div></form>`, (box) => {
    $$("[data-go]", box).forEach((b) => (b.onclick = () => goToSpace(b.dataset.go)));
    $$("[data-manage]", box).forEach((b) => (b.onclick = () => manageWorkspace(b.dataset.manage)));
    $("#wsForm", box).onsubmit = async (e) => {
      e.preventDefault();
      try {
        const w = await post("/api/workspaces", { name: e.target.name.value, bring: e.target.bring.checked });
        try { sessionStorage.setItem("ie.manage", w.workspace.id); } catch {}
        location.reload();
      } catch (err) { $("#wsErr", box).textContent = err.message; }
    };
  });
}

async function manageWorkspace(id) {
  const w = await api(`/api/workspaces/${id}`);
  const owner = w.role === "owner";
  let users = [];
  if (owner && SESSION.enabled) { try { users = (await api("/api/users/directory")).users; } catch {} }
  openModal(`<h2>${esc(w.name)}</h2><p class="muted">Everyone here sees this workspace's connections, saved answers and schedules. Editors can change them; viewers can only ask and analyse.</p>
    <div class="ws-list">${w.people.map((p) => `<div class="ws-row"><div><b>${esc(p.name)}${p.you ? " (you)" : ""}</b></div>
      ${owner && p.role !== "owner" ? `<select data-role="${p.key}" aria-label="Role of ${esc(p.name)}"><option value="editor" ${p.role === "editor" ? "selected" : ""}>Editor</option><option value="viewer" ${p.role === "viewer" ? "selected" : ""}>Viewer</option></select>
        <button type="button" class="btn sm" data-rm="${p.key}">Remove</button>` : `<span class="muted small">${p.role === "owner" ? "Owner" : p.role === "editor" ? "Editor" : "Viewer"}</span>${p.you && !owner ? `<button type="button" class="btn sm" data-rm="${p.key}">Leave</button>` : ""}`}</div>`).join("")}</div>
    ${owner ? `<div class="ws-add"><div class="field-label">Add someone</div><div class="row">
      ${users.length ? `<select id="wsUser"><option value="">With an invite link</option>${users.map((u) => `<option value="${u.id}">${esc(u.name)} · ${esc(u.email)}</option>`).join("")}</select>` : ""}
      <select id="wsRole" aria-label="Role"><option value="editor">as an editor</option><option value="viewer">as a viewer</option></select><button type="button" class="btn primary" id="wsAdd">${users.length ? "Add" : "Create invite link"}</button></div>
      <div class="row hidden" id="wsLinkRow"><input readonly id="wsLink" aria-label="Invite link"><button type="button" class="btn" id="wsCopy">Copy</button></div>
      <p class="hint">A link adds one person, works once and expires in 7 days. Create one for each person.</p></div>` : ""}
    <div class="modal-actions">${owner ? `<button class="btn danger" type="button" id="wsDelete">Delete workspace</button>` : ""}<button class="btn" type="button" data-close>Done</button></div>`, (box) => {
    const act = async (fn, again = true) => { try { await fn(); if (again) manageWorkspace(id); } catch (e) { toast(esc(e.message)); } };
    $$("[data-role]", box).forEach((s) => (s.onchange = () => act(() => post(`/api/workspaces/${id}/members/${s.dataset.role}`, { role: s.value }, "PATCH"))));
    $$("[data-rm]", box).forEach((b) => (b.onclick = () => {
      const self = w.people.find((p) => p.key === b.dataset.rm).you;
      if (!confirm(self ? "Leave this workspace? You will no longer see its data." : "Remove this person? They lose access right away.")) return;
      act(async () => { await api(`/api/workspaces/${id}/members/${b.dataset.rm}`, { method: "DELETE" }); if (self) location.reload(); }, !self);
    }));
    if (!owner) return;
    $("#wsAdd").onclick = () => act(async () => {
      const uid = $("#wsUser")?.value;
      if (uid) { await post(`/api/workspaces/${id}/members`, { user_id: uid, role: $("#wsRole").value }); manageWorkspace(id); return; }
      const r = await post(`/api/workspaces/${id}/invite`, { role: $("#wsRole").value });
      $("#wsLinkRow").classList.remove("hidden");
      $("#wsLink").value = r.url;
      try { await navigator.clipboard.writeText(r.url); toast("Invite link created and copied."); } catch { toast("Invite link created."); }
    }, false);
    $("#wsCopy").onclick = async () => { $("#wsLink").select(); try { await navigator.clipboard.writeText($("#wsLink").value); } catch { document.execCommand("copy"); } toast("Link copied."); };
    $("#wsDelete").onclick = () => {
      if (confirm(`Delete “${w.name}” with its connections, saved answers and schedules, for everyone? This can't be undone.`)) act(async () => { await api(`/api/workspaces/${id}`, { method: "DELETE" }); location.reload(); }, false);
    };
  });
}

/* Opened from an invite link, or right after creating a workspace */
async function resumeSpace() {
  const tok = new URLSearchParams(location.search).get("join") || sessionStorage.getItem("ie.join");
  if (tok) {
    sessionStorage.removeItem("ie.join");
    history.replaceState(null, "", "/");
    try {
      const w = await api(`/api/workspaces/invite/${encodeURIComponent(tok)}`);
      openModal(`<h2>Join “${esc(w.name)}”?</h2><p class="muted">${esc(w.from)} invited you as ${w.role === "editor" ? "an editor" : "a viewer"}. You will see this workspace's data. Your private space stays private.</p>
        <div class="modal-actions"><button class="btn" type="button" data-close>Not now</button><button class="btn primary" type="button" id="joinYes">Join workspace</button></div>`, (box) => {
        $("#joinYes", box).onclick = async () => { try { await post("/api/workspaces/join", { token: tok }); location.reload(); } catch (e) { toast(esc(e.message)); } };
      });
    } catch (e) { toast(esc(e.message), 5000); }
    return;
  }
  const m = sessionStorage.getItem("ie.manage");
  if (m) { sessionStorage.removeItem("ie.manage"); manageWorkspace(m).catch(() => {}); }
}
(() => { const t = new URLSearchParams(location.search).get("join"); if (t) try { sessionStorage.setItem("ie.join", t); } catch {} })();

/* ================================================================ unified source builder */
const HOWS = [["left", "All rows of the first table"], ["inner", "Matching rows only"], ["right", "All rows of the second table"], ["outer", "All rows of both tables"]];
const U = {};
async function openUnified(editId = null) {
  Object.assign(U, { id: editId, name: "Unified source", rows: [], safe: true, only: !editId, chat: true, tables: [], suggested: [], run: (U.run || 0) + 1 });
  openModal(`<h2>${editId ? "Edit unified source" : "Create a unified source"}</h2><div class="typing">Reading your tables</div>`);
  $("#modalBox").classList.add("wide");
  try {
    const [t, s, c] = await Promise.all([api("/api/unified/tables"), api("/api/unified/suggest"), editId ? api(`/api/connections/${editId}`) : null]);
    U.tables = t.tables; U.suggested = s.joins; U.loading = t.loading;
    if (c) {
      U.name = c.name; U.safe = c.rules.safe !== false; U.chat = c.use_for_chat;
      U.rows = c.rules.joins.flatMap((j) => j.on.map(([a, b]) => ({ l: `${j.left.c}|${j.left.t}`, lc: a, r: `${j.right.c}|${j.right.t}`, rc: b, how: j.how })));
    }
  } catch (e) { closeModal(); toast(esc(e.message)); return; }
  if (!U.rows.length) U.rows = [blankJoin()];
  drawUnified();
}
const blankJoin = () => ({ l: "", lc: "", r: "", rc: "", how: "left" });
const uTable = (k) => U.tables.find((t) => `${t.c}|${t.t}` === k);
function drawUnified() {
  const names = U.tables.map((t) => t.connection);
  const many = new Set(names).size > 1;
  const opt = (v) => `<option value="">Table…</option>${U.tables.map((t) => { const k = `${t.c}|${t.t}`; return `<option value="${esc(k)}" ${k === v ? "selected" : ""}>${esc(t.t)}${many ? ` · ${esc(t.connection)}` : ""}</option>`; }).join("")}`;
  const cols = (k, v) => { const t = uTable(k); return `<option value="">Column…</option>${(t ? t.columns : []).map((c) => `<option ${c.name === v ? "selected" : ""}>${esc(c.name)}</option>`).join("")}`; };
  const fresh = U.suggested.filter((s) => !U.rows.some((r) => [r.l, r.r].sort().join() === [`${s.left.c}|${s.left.t}`, `${s.right.c}|${s.right.t}`].sort().join()));
  if (U.tables.length < 2) {
    openModal(`<h2>Create a unified source</h2><p class="muted">${U.loading?.length ? `Still loading: ${esc(U.loading.join(", "))}. Try again in a moment.` : "You need at least two tables. Connect another source first, then join them here."}</p>
      <div class="modal-actions"><button class="btn primary" type="button" data-close>Close</button></div>`);
    return;
  }
  openModal(`<h2>${U.id ? "Edit unified source" : "Create a unified source"}</h2>
    <p class="muted">Match columns that hold the same values. The result is one table you can use in chat, metrics, predictions and the agent.</p>
    <label class="field">Name<input id="uName" value="${esc(U.name)}" maxlength="200"></label>
    ${fresh.length ? `<div class="field-label">Suggested relationships</div><div class="u-sugg">${fresh.slice(0, 6).map((s) => `<button type="button" class="chip sm" data-s="${U.suggested.indexOf(s)}">${esc(s.left.t)} › ${esc(s.on[0][0])} = ${esc(s.right.t)} › ${esc(s.on[0][1])}<small>${Math.round(s.match * 100)}% match</small></button>`).join("")}</div>` : ""}
    <div class="field-label">Relationships</div>
    <div class="u-rows">${U.rows.map((r, i) => `<div class="u-row" data-i="${i}">
      <select data-f="l" aria-label="First table">${opt(r.l)}</select><select data-f="lc" aria-label="Column in the first table">${cols(r.l, r.lc)}</select>
      <select data-f="how" class="u-how" aria-label="Rows to keep">${HOWS.map(([k, v]) => `<option value="${k}" ${r.how === k ? "selected" : ""}>${v}</option>`).join("")}</select>
      <select data-f="r" aria-label="Second table">${opt(r.r)}</select><select data-f="rc" aria-label="Column in the second table">${cols(r.r, r.rc)}</select>
      <button type="button" class="icon" data-del title="Remove relationship">✕</button></div>`).join("")}</div>
    <button type="button" class="btn sm" id="uAdd">＋ Add relationship</button>
    <label class="check u-opt"><input type="checkbox" id="uSafe" ${U.safe ? "checked" : ""}> Keep totals right: count an amount once when a row matches several others</label>
    <label class="check u-opt"><input type="checkbox" id="uChat" ${U.chat ? "checked" : ""}> Use it for chat and predictions right away</label>
    <label class="check u-opt"><input type="checkbox" id="uOnly" ${U.only ? "checked" : ""}> Answer from this source only (switches its original connections off for chat; you can turn them back on)</label>
    <div class="u-prev" id="uPrev"></div>
    <div class="modal-actions"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary" type="button" id="uSave" disabled>${U.id ? "Save changes" : "Create unified source"}</button></div>`, (box) => {
    box.classList.add("wide");
    $("#uName").oninput = (e) => (U.name = e.target.value);
    $("#uSafe").onchange = (e) => { U.safe = e.target.checked; previewUnified(); };
    $("#uChat").onchange = (e) => (U.chat = e.target.checked);
    $("#uOnly").onchange = (e) => (U.only = e.target.checked);
    $("#uAdd").onclick = () => { U.rows.push(blankJoin()); drawUnified(); };
    $$("[data-s]", box).forEach((b) => (b.onclick = () => {
      const s = U.suggested[Number(b.dataset.s)];
      U.rows = U.rows.filter((r) => r.l || r.r);
      U.rows.push({ l: `${s.left.c}|${s.left.t}`, lc: s.on[0][0], r: `${s.right.c}|${s.right.t}`, rc: s.on[0][1], how: s.how });
      drawUnified();
    }));
    $$(".u-row", box).forEach((el) => {
      const r = U.rows[Number(el.dataset.i)];
      $$("[data-f]", el).forEach((s) => (s.onchange = () => {
        r[s.dataset.f] = s.value;
        if (s.dataset.f === "l") r.lc = "";
        if (s.dataset.f === "r") r.rc = "";
        ["l", "r"].includes(s.dataset.f) ? drawUnified() : previewUnified();
      }));
      $("[data-del]", el).onclick = () => { U.rows.splice(Number(el.dataset.i), 1); if (!U.rows.length) U.rows.push(blankJoin()); drawUnified(); };
    });
    $("#uSave").onclick = saveUnified;
    previewUnified();
  });
}
function unifiedBody() {
  const side = (k) => { const t = uTable(k); return { c: t.c, t: t.t }; };
  return { id: U.id, name: U.name, safe: U.safe, use_for_chat: U.chat, only: U.only,
    joins: U.rows.filter((r) => uTable(r.l) && uTable(r.r) && r.lc && r.rc).map((r) => ({ left: side(r.l), right: side(r.r), on: [[r.lc, r.rc]], how: r.how })) };
}
async function previewUnified() {
  const box = $("#uPrev"), save = $("#uSave"), body = unifiedBody(), run = ++U.run;
  save.disabled = true;
  if (!body.joins.length || body.joins.length < U.rows.length) { box.innerHTML = `<div class="hint">Choose both tables and the matching columns to see a preview.</div>`; return; }
  box.innerHTML = `<div class="typing">Joining the tables</div>`;
  try {
    const p = await post("/api/unified/preview", body);
    if (run !== U.run || !$("#uPrev")) return;
    box.innerHTML = `<div class="u-sum"><b>${p.rows.toLocaleString()} rows · ${p.columns.length} columns</b>
      ${p.steps.map((s) => `<span class="${s.left_matched < 0.5 ? "low" : ""}">${Math.round(s.left_matched * 100)}% of ${esc(s.left)} rows found a match in ${esc(s.right)}</span>`).join("")}</div>
      ${p.notes.map((n) => `<div class="hint">${esc(n)}</div>`).join("")}
      <div class="u-table"><table><thead><tr>${p.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${p.sample.map((r) => `<tr>${r.map((v) => `<td>${esc(v === null ? "" : typeof v === "number" ? v.toLocaleString() : String(v).slice(0, 60))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
    save.disabled = false;
  } catch (e) { if (run === U.run && $("#uPrev")) box.innerHTML = `<div class="hint err">${esc(e.message)}</div>`; }
}
async function saveUnified() {
  const b = $("#uSave");
  b.disabled = true; b.textContent = "Saving…";
  try {
    const r = await post("/api/connections/unified", unifiedBody());
    if (r.status.state === "error") throw new Error(r.status.message);
    closeModal(); loadConnections(); refreshScope(); loadSources();
    toast(`“${esc(r.connection.name)}” is ready.`, 3500);
  } catch (e) { $("#uPrev").innerHTML = `<div class="hint err">${esc(e.message)}</div>`; b.disabled = false; b.textContent = U.id ? "Save changes" : "Create unified source"; }
}
