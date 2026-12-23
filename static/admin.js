/* Accounts: sign-in, invites, admin panel, sharing with people, "Shared with me". */
(function () {
  const ROLE_INFO = {
    admin: "Everything, plus this admin panel: people, data access, sharing settings and activity.",
    editor: "Ask and analyse, add and edit connections they can access, schedules, public links when allowed.",
    viewer: "Ask and analyse only the data they were given, save to their own library, share with people.",
  };
  const ROLE_LABEL = { admin: "Admin", editor: "Editor", viewer: "Viewer" };
  const LOGO = `<svg viewBox="0 0 48 48" width="52" height="52" aria-hidden="true"><rect width="48" height="48" rx="12" fill="#13756E"/>
    <path d="M13 11v26M35 11v26" stroke="#fff" stroke-width="5" stroke-linecap="round"/>
    <path d="M13 27h6.5l4.5-11 4.5 11H35" fill="none" stroke="#fff" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>
    <circle cx="24" cy="12.5" r="3.2" fill="#F2B14C"/></svg>`;
  const initials = (u) => ((u.name || u.email || "?").trim().split(/\s+/).map((w) => w[0]).slice(0, 2).join("") || "?").toUpperCase();
  const ago = (ts) => {
    if (!ts) return "never";
    const s = Date.now() / 1000 - ts;
    return s < 90 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : s < 86400 ? `${Math.round(s / 3600)} h ago` : fmtDate(ts);
  };

  /* ---------------------------------------------------------------- session */
  window.loadSession = async function () {
    const invite = new URLSearchParams(location.search).get("invite");
    try { SESSION = await api("/api/auth/me"); } catch { return true; }
    document.body.dataset.role = SESSION.enabled ? (SESSION.user?.role || "") : "open";
    applyRoleUi();
    if (invite) { showAuthScreen("invite", invite); return false; }
    if (SESSION.enabled && !SESSION.user) { showAuthScreen("login"); return false; }
    if (SESSION.enabled) { pollInbox(); setInterval(pollInbox, 60000); }
    return true;
  };

  function applyRoleUi() {
    const c = SESSION.can || {};
    document.body.classList.toggle("can-edit", !!c.edit);
    document.body.classList.toggle("is-admin", !!c.admin || !SESSION.enabled);
    $("#inboxBtn").classList.toggle("hidden", !SESSION.enabled);
  }

  /* ---------------------------------------------------------------- sign-in / invite screens */
  window.showAuthScreen = async function (mode, token) {
    const box = $("#authScreen");
    box.classList.remove("hidden");
    let invite = null;
    if (mode === "invite") {
      try { invite = await api(`/api/auth/invite/${encodeURIComponent(token)}`); }
      catch (e) { mode = "login"; box.dataset.note = e.message; }
    }
    const note = box.dataset.note ? `<div class="auth-note">${esc(box.dataset.note)}</div>` : "";
    delete box.dataset.note;
    const title = mode === "invite" ? (invite.status === "invited" ? `Welcome, ${esc(invite.name)}` : "Set a new password") : "Sign in";
    const sub = mode === "invite"
      ? (invite.status === "invited" ? `You've been invited as <b>${esc(ROLE_LABEL[invite.role])}</b>. Choose a password for <b>${esc(invite.email)}</b>.`
        : `Choose a new password for <b>${esc(invite.email)}</b>.`)
      : "Use the e-mail and password your admin set up for you.";
    box.innerHTML = `<div class="auth-card">
      <div class="auth-brand">${LOGO}<div><b>Data Insights</b><span>powered by Halsa</span></div></div>
      <h1>${title}</h1><p class="sub">${sub}</p>${note}
      <form class="form" id="authForm" autocomplete="on">
        ${mode === "login" ? `<label>Work e-mail<input name="email" type="email" required autocomplete="username"></label>` : ""}
        ${mode === "invite" && invite.status === "invited" ? `<label>Your name<input name="name" value="${esc(invite.name)}" autocomplete="name"></label>` : ""}
        <label>Password<input name="password" type="password" required autocomplete="${mode === "login" ? "current-password" : "new-password"}"></label>
        ${mode === "invite" ? `<p class="hint">At least 12 characters, with upper- and lower-case letters and a number. Avoid common passwords.</p>` : ""}
        <div class="auth-err" id="authErr" role="alert"></div>
        <button class="btn primary full" type="submit">${mode === "login" ? "Sign in" : "Save password and continue"}</button>
      </form>
      ${mode === "login" ? `<p class="hint">Forgot your password? Ask your admin for a reset link.</p>` : ""}
    </div>`;
    $("#authForm", box).onsubmit = async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target));
      const btn = $("button[type=submit]", box);
      btn.disabled = true;
      try {
        if (mode === "login") await post("/api/auth/login", { email: fd.email, password: fd.password });
        else await post("/api/auth/accept", { token, password: fd.password, name: fd.name || "" });
        history.replaceState(null, "", location.pathname);
        location.reload();
      } catch (err) { $("#authErr", box).textContent = err.message; btn.disabled = false; }
    };
    setTimeout(() => $("input", box)?.focus(), 50);
  };

  /* ---------------------------------------------------------------- account menu */
  window.accountMenu = function () {
    const u = SESSION.user;
    const pop = $("#avatarPop");
    pop.innerHTML = `<div class="pop-head"><b>${esc(u.name)}</b><div class="muted">${esc(u.email)}</div>
        <span class="role-pill ${u.role}">${ROLE_LABEL[u.role]}</span></div>
      ${spaceMenuHtml()}
      ${u.role === "admin" ? `<button type="button" data-m="admin">Admin panel</button>` : ""}
      <button type="button" data-m="pw">Change password</button><button type="button" data-m="out">Sign out</button>`;
    pop.classList.toggle("hidden");
    bindSpaceMenu();
    $("#scopePop").classList.add("hidden");
    $$("[data-m]", pop).forEach((b) => (b.onclick = async () => {
      pop.classList.add("hidden");
      if (b.dataset.m === "admin") switchView("admin");
      if (b.dataset.m === "out") { await post("/api/auth/logout", {}); location.reload(); }
      if (b.dataset.m === "pw") changePassword();
    }));
  };

  function changePassword() {
    openModal(`<h2>Change password</h2><form class="form" id="pwForm">
      <label>Current password<input name="current" type="password" required autocomplete="current-password"></label>
      <label>New password<input name="new" type="password" required autocomplete="new-password"></label>
      <p class="hint">At least 12 characters, with upper- and lower-case letters and a number. Avoid common passwords. You'll sign in again afterwards.</p>
      <div class="auth-err" id="pwErr"></div>
      <div class="modal-actions"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary">Change password</button></div></form>`, (box) => {
      $("#pwForm", box).onsubmit = async (e) => {
        e.preventDefault();
        try { await post("/api/auth/password", Object.fromEntries(new FormData(e.target))); location.reload(); }
        catch (err) { $("#pwErr", box).textContent = err.message; }
      };
    });
  }

  /* ---------------------------------------------------------------- inbox */
  async function pollInbox() {
    try {
      const r = await api("/api/inbox");
      const c = $("#inboxCount");
      c.textContent = r.unread > 9 ? "9+" : r.unread;
      c.classList.toggle("hidden", !r.unread);
    } catch {}
  }
  $("#inboxBtn").onclick = () => { switchView("library"); };

  window.renderSharedWithMe = async function (list) {
    if (!SESSION.enabled) return;
    let r;
    try { r = await api("/api/inbox"); } catch { return; }
    if (!r.items.length) return;
    const sec = document.createElement("section");
    sec.className = "shared-sec";
    sec.innerHTML = `<div class="sec-head"><h2>Shared with me</h2><span class="muted small">${r.unread ? `${r.unread} new` : ""}</span></div><div class="lib-grid"></div>`;
    const grid = $(".lib-grid", sec);
    r.items.forEach((it) => {
      const el = document.createElement("div");
      el.className = "lib-card shared" + (it.read_at ? "" : " unread");
      el.innerHTML = `<div class="from"><span class="avatar-sm">${esc(initials({ name: it.from_name }))}</span><span>${esc(it.from_name)} shared</span>
          ${it.read_at ? "" : `<span class="new-dot">New</span>`}</div>
        <div class="lib-title">${esc(it.title)}</div>${it.message ? `<div class="share-msg">“${esc(it.message)}”</div>` : ""}
        <div class="lib-meta"><span>${ago(it.created_at)}</span></div>
        <div class="lib-actions"><button class="btn sm primary" type="button" data-a="open">Open</button>
          <button class="icon trash" type="button" data-a="del" title="Remove">🗑</button></div>`;
      el.onclick = async (e) => {
        if (e.target.closest("[data-a=del]")) {
          e.stopPropagation(); await api(`/api/inbox/${it.id}`, { method: "DELETE" }); loadLibrary(); pollInbox(); return;
        }
        const full = await api(`/api/inbox/${it.id}`);
        pollInbox();
        const box = $("#libraryDetail");
        $("#libraryList").classList.add("hidden");
        box.classList.remove("hidden");
        box.innerHTML = `<div class="detail-bar"><button class="btn back" type="button">← Library</button>
          <span class="muted">Shared by <b>${esc(full.from_name)}</b> · ${ago(full.created_at)}</span></div>
          ${full.message ? `<div class="share-msg big">“${esc(full.message)}”</div>` : ""}`;
        $(".back", box).onclick = loadLibrary;
        box.appendChild(answerCard(full.result || {}, full.question || full.title, null));
      };
      grid.appendChild(el);
    });
    list.prepend(sec);
    if (list.querySelector(".empty.big")) list.querySelector(".empty.big").remove();
  };

  /* ---------------------------------------------------------------- share dialog */
  window.openShareDialog = async function (question, res) {
    const can = SESSION.can || {};
    let people = [];
    if (SESSION.enabled && can.share_people) { try { people = (await api("/api/users/directory")).users; } catch {} }
    const picked = new Set();
    openModal(`<h2>Share this insight</h2>
      ${SESSION.enabled ? (can.share_people ? `<p class="muted">People you pick will find it under <b>Shared with me</b>.</p>
        <div class="search tile-search"><span>⌕</span><input id="shSearch" placeholder="Search people by name or e-mail" aria-label="Search people"></div>
        <div class="people" id="shPeople"></div>
        <label class="field">Message (optional)<textarea id="shMsg" rows="2" placeholder="e.g. Worth a look before Monday's review"></textarea></label>
        <div class="modal-actions"><button class="btn primary" type="button" id="shSend" disabled>Share</button></div>`
        : `<p class="muted">Your admin has turned off sharing for your role.</p>`)
      : `<p class="muted">Sharing with named people needs accounts. An admin can set them up under <b>Admin</b>.</p>`}
      ${can.public_links ? `<div class="share-link"><div class="field-label">Or create a read-only link</div>
        <p class="hint">Anyone with the link can view this answer as a snapshot.</p>
        <div class="row"><input readonly id="shareUrl" placeholder="No link yet"><button class="btn" type="button" id="shLink">Create link</button></div></div>` : ""}
      <div class="modal-actions"><button class="btn" type="button" data-close>Done</button></div>`, (box) => {
      const draw = () => {
        const q = ($("#shSearch", box)?.value || "").toLowerCase();
        const list = people.filter((p) => !q || (p.name + " " + p.email).toLowerCase().includes(q));
        const el = $("#shPeople", box);
        if (!el) return;
        el.innerHTML = list.length ? list.map((p) => `<label class="person ${picked.has(p.id) ? "on" : ""}">
            <input type="checkbox" value="${p.id}" ${picked.has(p.id) ? "checked" : ""}><span class="avatar-sm">${esc(initials(p))}</span>
            <span><b>${esc(p.name)}</b><small>${esc(p.email)} · ${ROLE_LABEL[p.role]}${p.invited ? " · hasn't joined yet" : ""}</small></span></label>`).join("")
          : `<div class="empty">${people.length ? "No one matches." : "No one else has an account yet. Admins can invite people under Admin."}</div>`;
        $$("input", el).forEach((cb) => (cb.onchange = () => { cb.checked ? picked.add(cb.value) : picked.delete(cb.value); draw(); }));
        $("#shSend", box).disabled = !picked.size;
        $("#shSend", box).textContent = picked.size ? `Share with ${picked.size} ${picked.size === 1 ? "person" : "people"}` : "Share";
      };
      draw();
      $("#shSearch", box) && ($("#shSearch", box).oninput = draw);
      $("#shSend", box) && ($("#shSend", box).onclick = async () => {
        try {
          const r = await post("/api/share/people", { to: [...picked], title: question, question, result: res, message: $("#shMsg", box).value });
          toast(`Shared with ${r.shared} ${r.shared === 1 ? "person" : "people"}.`); closeModal();
        } catch (e) { toast(e.message); }
      });
      $("#shLink", box) && ($("#shLink", box).onclick = async () => {
        try {
          const s = await post("/api/share", { question, title: question, result: res });
          const url = location.origin + s.path;
          $("#shareUrl", box).value = url;
          try { await navigator.clipboard.writeText(url); toast("Link created and copied."); } catch { toast("Link created."); }
          $("#shLink", box).textContent = "Copy";
          $("#shLink", box).onclick = async () => { try { await navigator.clipboard.writeText(url); } catch {} toast("Link copied."); };
        } catch (e) { toast(e.message); }
      });
    });
  };

  /* ---------------------------------------------------------------- admin panel */
  let tab = "people";
  window.initAdminView = async function () {
    const page = $("#adminPage");
    if (!SESSION.enabled) return renderSetup(page);
    if (SESSION.user?.role !== "admin") {
      page.innerHTML = `<div class="empty big">Only admins can open this page.</div>`;
      return;
    }
    page.innerHTML = `<div class="page-head"><div><h1>Admin</h1><div class="sub">Manage who can use Data Insights, which data each person sees, and how insights are shared.</div></div>
        <div class="head-actions"><button class="btn primary" type="button" id="inviteBtn">Invite people</button></div></div>
      <div id="adminWarn"></div>
      <div class="tabs admin-tabs">${[["people", "People"], ["access", "Data access"], ["sharing", "Sharing"], ["activity", "Activity"]]
        .map(([k, v]) => `<button type="button" data-tab="${k}" class="${tab === k ? "active" : ""}">${v}</button>`).join("")}</div>
      <div id="adminBody"></div>`;
    $$(".admin-tabs [data-tab]", page).forEach((b) => (b.onclick = () => { tab = b.dataset.tab; initAdminView(); }));
    $("#inviteBtn").onclick = () => inviteDialog();
    const data = await api("/api/admin/users");
    if (!data.persistent) {
      $("#adminWarn").innerHTML = `<div class="admin-warn"><b>Accounts are not saved permanently yet.</b> This server keeps its data in a temporary file
        that is wiped whenever it restarts, including after it sleeps. Add a <code>DATABASE_URL</code> (a free Neon or Supabase Postgres) in Render → Environment
        so people, access and shared insights survive restarts.</div>`;
    }
    ({ people: renderPeople, access: renderAccess, sharing: renderSharing, activity: renderActivity })[tab]($("#adminBody"), data);
  };

  async function renderSetup(page) {
    const pend = SESSION.pending_admin;
    let info = { email_codes: false, restricted: false };
    try { info = await api("/api/auth/setup"); } catch { /* keep defaults */ }
    const where = info.email_codes
      ? "We'll e-mail it to the owner address set on the server."
      : "It appears in the server log: Render → your service → <b>Logs</b>, search for “SETUP CODE”.";
    page.innerHTML = `<div class="setup">
      <div class="setup-intro"><h1>Secure this workspace</h1>
        <p class="sub">Right now anyone with the link can use this app. Name the first admin to turn on sign-in, roles,
        per-person data access and sharing with people. They get a link to create their own password, and sign-in turns on
        as soon as they do.</p>
        <ul class="setup-list"><li><b>Admin</b> ${ROLE_INFO.admin}</li><li><b>Editor</b> ${ROLE_INFO.editor}</li><li><b>Viewer</b> ${ROLE_INFO.viewer}</li></ul></div>
      <div class="setup-card" id="setupCard">
      ${pend ? `<div class="setup-wait">Waiting for <b>${esc(pend.name)}</b> (${esc(pend.email)}) to open their link and create a password.
        Lost the link? Generate a new code to get a new link, or to choose someone else.</div>` : ""}
      <div class="setup-steps"><span class="on" id="st1">1 · Get a setup code</span><span id="st2">2 · Enter it</span></div>
      <form class="form" id="setupForm">
        <label>Admin's name<input name="name" required autocomplete="name" value="${esc(pend?.name || "")}"></label>
        <label>Admin's work e-mail<input name="email" type="email" required autocomplete="email" value="${esc(pend?.email || "")}"></label>
        <p class="hint">The app generates a one-time code that proves you run this server. ${where}
          It works once and expires in 15 minutes.${info.restricted ? " Only the owner's e-mail can be used here." : ""}</p>
        <div class="auth-err" id="setupErr" role="alert"></div>
        <button class="btn primary full" type="submit">Generate setup code</button>
      </form></div></div>`;
    const form = $("#setupForm");
    const err = (m) => { $("#setupErr").textContent = m || ""; };
    form.onsubmit = async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(form));
      const btn = $("button[type=submit]", form);
      btn.disabled = true; err("");
      try {
        const r = await post("/api/auth/setup/code", { name: fd.name, email: fd.email });
        codeStep(fd, r.sent_to);
      } catch (x) { err(x.message); btn.disabled = false; }
    };

    function codeStep(fd, sentTo) {
      $("#st1").classList.remove("on"); $("#st2").classList.add("on");
      form.innerHTML = `<p class="setup-sent">${sentTo === "email"
          ? `We e-mailed a setup code to <b>${esc(fd.email)}</b>.`
          : `Your setup code is in the server log: Render → your service → <b>Logs</b>, search for “SETUP CODE”.`}
        It works once and expires in 15 minutes.</p>
        <label>Setup code<input name="code" required inputmode="numeric" autocomplete="one-time-code" maxlength="9" placeholder="8 digits"></label>
        <div class="auth-err" id="setupErr" role="alert"></div>
        <button class="btn primary full" type="submit">Create admin and get sign-in link</button>
        <div class="setup-links"><button class="linkbtn" type="button" id="setupResend">Send a new code</button>
          <button class="linkbtn" type="button" id="setupBack">Change name or e-mail</button></div>`;
      setTimeout(() => $("input[name=code]", form)?.focus(), 50);
      $("#setupBack").onclick = () => renderSetup(page);
      $("#setupResend").onclick = async () => {
        try { const r = await post("/api/auth/setup/code", { name: fd.name, email: fd.email }); toast(r.sent_to === "email" ? "New code e-mailed." : "New code written to the server log."); }
        catch (x) { err(x.message); }
      };
      form.onsubmit = async (e) => {
        e.preventDefault();
        const btn = $("button[type=submit]", form);
        btn.disabled = true; err("");
        try {
          const r = await post("/api/auth/setup", { code: $("input[name=code]", form).value, email: fd.email, name: fd.name });
          done(r);
        } catch (x) { err(x.message); btn.disabled = false; }
      };
    }

    function done(r) {
      const u = r.user;
      $("#setupCard").innerHTML = `<h2>Admin created: ${esc(u.name)}</h2>
        <p class="muted">${r.emailed ? `We e-mailed a link to <b>${esc(u.email)}</b>. You can also send it yourself:`
          : `Send this link to <b>${esc(u.email)}</b>, or open it now if that's you.`}
        It works once and expires in 7 days. Sign-in turns on as soon as they create their password.</p>
        <div class="row"><input readonly value="${esc(r.invite_url)}" id="setupUrl"><button class="btn" type="button" id="setupCopy">Copy</button></div>
        <a class="btn primary full" href="${esc(r.invite_url)}">That's me: create my password</a>`;
      $("#setupCopy").onclick = async () => { $("#setupUrl").select(); try { await navigator.clipboard.writeText(r.invite_url); } catch { document.execCommand("copy"); } toast("Link copied."); };
      SESSION.pending_admin = { name: u.name, email: u.email };
    }
  }

  function accessLabel(u, conns) {
    if (u.role === "admin" || u.data_access !== "selected") return "All data";
    const names = (u.connections || []).map((id) => conns.find((c) => c.id === id)?.name).filter(Boolean);
    return names.length ? (names.length > 2 ? `${names.slice(0, 2).join(", ")} +${names.length - 2}` : names.join(", ")) : "No data yet";
  }

  function renderPeople(body, data) {
    const meId = SESSION.user.id;
    const counts = { admin: 0, editor: 0, viewer: 0 };
    data.users.forEach((u) => counts[u.role]++);
    body.innerHTML = `<div class="role-cards">${Object.keys(ROLE_INFO).map((r) => `<div class="role-card ${r}"><div><span class="role-pill ${r}">${ROLE_LABEL[r]}</span>
        <b>${counts[r]}</b></div><p>${ROLE_INFO[r]}</p></div>`).join("")}</div>
      <div class="table-card"><table class="conn-table people-table"><thead><tr><th>Person</th><th>Role</th><th>Data access</th><th>Status</th><th>Last active</th><th></th></tr></thead>
      <tbody>${data.users.map((u) => `<tr data-id="${u.id}">
        <td><div class="name-cell"><span class="avatar-sm big">${esc(initials(u))}</span><div><b>${esc(u.name)}</b>${u.id === meId ? ` <span class="muted small">(you)</span>` : ""}<div class="muted small">${esc(u.email)}</div></div></div></td>
        <td><select data-f="role" aria-label="Role" ${u.id === meId ? "disabled title='You can\\'t change your own role'" : ""}>${Object.keys(ROLE_LABEL).map((r) => `<option value="${r}" ${u.role === r ? "selected" : ""}>${ROLE_LABEL[r]}</option>`).join("")}</select></td>
        <td><button class="linkbtn" type="button" data-a="access">${esc(accessLabel(u, data.connections))}</button></td>
        <td><span class="status-pill ${u.status}">${u.status === "invited" ? "Invited" : u.status === "disabled" ? "Disabled" : "Active"}</span></td>
        <td class="muted">${u.status === "invited" ? "—" : ago(u.last_login)}</td>
        <td class="row-actions">
          <button class="btn sm" type="button" data-a="link">${u.status === "invited" ? "Invite link" : "Reset link"}</button>
          ${u.id === meId ? "" : `<button class="btn sm" type="button" data-a="toggle">${u.status === "disabled" ? "Enable" : "Disable"}</button>
          <button class="icon trash" type="button" data-a="del" title="Remove ${esc(u.name)}">🗑</button>`}</td></tr>`).join("")}</tbody></table></div>`;
    $$("tr[data-id]", body).forEach((tr) => {
      const u = data.users.find((x) => x.id === tr.dataset.id);
      $("[data-f=role]", tr).onchange = async (e) => {
        try { await post(`/api/admin/users/${u.id}`, { role: e.target.value }, "PATCH"); toast(`${u.name} is now ${ROLE_LABEL[e.target.value]}.`); initAdminView(); }
        catch (err) { toast(err.message); e.target.value = u.role; }
      };
      $$("[data-a]", tr).forEach((b) => (b.onclick = async () => {
        const a = b.dataset.a;
        if (a === "access") return accessDialog(u, data.connections);
        if (a === "link") {
          const r = await post(`/api/admin/users/${u.id}/link`, {});
          return linkDialog(u, r.url, r.kind, r.emailed);
        }
        if (a === "toggle") {
          const status = u.status === "disabled" ? "active" : "disabled";
          try { await post(`/api/admin/users/${u.id}`, { status }, "PATCH"); toast(status === "disabled" ? `${u.name} can no longer sign in.` : `${u.name} can sign in again.`); initAdminView(); }
          catch (err) { toast(err.message); }
        }
        if (a === "del" && confirm(`Remove ${u.name}? They lose access immediately and their shared inbox is deleted.`)) {
          try { await api(`/api/admin/users/${u.id}`, { method: "DELETE" }); toast(`${u.name} removed.`); initAdminView(); }
          catch (err) { toast(err.message); }
        }
      }));
    });
  }

  function connPicker(conns, chosen) {
    return conns.length ? `<div class="conn-pick">${conns.map((c) => `<label class="check"><input type="checkbox" value="${c.id}" ${chosen.includes(c.id) ? "checked" : ""}> ${esc(c.name)}</label>`).join("")}</div>`
      : `<p class="hint">No connections yet.</p>`;
  }

  function accessDialog(u, conns) {
    if (u.role === "admin") { toast("Admins always see all data."); return; }
    openModal(`<h2>Data access for ${esc(u.name)}</h2>
      <div class="seg2" id="accMode"><button type="button" data-v="all" class="${u.data_access !== "selected" ? "active" : ""}">All connections</button>
        <button type="button" data-v="selected" class="${u.data_access === "selected" ? "active" : ""}">Only selected</button></div>
      <div id="accList" class="${u.data_access === "selected" ? "" : "hidden"}" style="margin-top:14px">${connPicker(conns, u.connections || [])}</div>
      <p class="hint">Applies everywhere: questions, metrics, predictions and the agent. New connections this person creates are added automatically.</p>
      <div class="modal-actions"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary" type="button" id="accSave">Save access</button></div>`, (box) => {
      let mode = u.data_access === "selected" ? "selected" : "all";
      $$("#accMode button", box).forEach((b) => (b.onclick = () => {
        mode = b.dataset.v;
        $$("#accMode button", box).forEach((x) => x.classList.toggle("active", x === b));
        $("#accList", box).classList.toggle("hidden", mode !== "selected");
      }));
      $("#accSave", box).onclick = async () => {
        const connections = $$("#accList input:checked", box).map((x) => x.value);
        try { await post(`/api/admin/users/${u.id}`, { data_access: mode, connections }, "PATCH"); closeModal(); toast("Access updated."); initAdminView(); }
        catch (err) { toast(err.message); }
      };
    });
  }

  function linkDialog(u, url, kind, emailed) {
    openModal(`<h2>${kind === "invite" ? "Invite link" : "Password reset link"} for ${esc(u.name)}</h2>
      <p class="muted">${emailed ? `We e-mailed it to <b>${esc(u.email)}</b>. You can also send it yourself:` : `Send this link to <b>${esc(u.email)}</b> (e-mail, Teams or Slack).`}
      It works once and expires in 7 days.</p>
      <div class="row"><input readonly value="${esc(url)}" id="linkUrl"><button class="btn primary" type="button" id="linkCopy">Copy</button></div>
      <div class="modal-actions"><button class="btn" type="button" data-close>Done</button></div>`, (box) => {
      $("#linkCopy", box).onclick = async () => { $("#linkUrl", box).select(); try { await navigator.clipboard.writeText(url); } catch { document.execCommand("copy"); } toast("Link copied."); };
    });
  }

  async function inviteDialog() {
    const { connections } = await api("/api/admin/users");
    openModal(`<h2>Invite people</h2><form class="form" id="invForm">
      <div class="row"><label>Name<input name="name" autocomplete="off"></label><label>Work e-mail<input name="email" type="email" required autocomplete="off"></label></div>
      <div class="field">Role<div class="role-choose">${Object.keys(ROLE_LABEL).map((r) => `<label class="role-opt"><input type="radio" name="role" value="${r}" ${r === "viewer" ? "checked" : ""}>
        <span><b>${ROLE_LABEL[r]}</b><small>${ROLE_INFO[r]}</small></span></label>`).join("")}</div></div>
      <div class="field" id="invAccess">Data access
        <div class="seg2" id="invMode"><button type="button" data-v="all" class="active">All connections</button><button type="button" data-v="selected">Only selected</button></div>
        <div id="invList" class="hidden" style="margin-top:10px">${connPicker(connections, [])}</div></div>
      <div class="auth-err" id="invErr"></div>
      <div class="modal-actions"><button class="btn" type="button" data-close>Cancel</button><button class="btn primary">Create invite</button></div></form>`, (box) => {
      let mode = "all";
      $$("#invMode button", box).forEach((b) => (b.onclick = () => {
        mode = b.dataset.v;
        $$("#invMode button", box).forEach((x) => x.classList.toggle("active", x === b));
        $("#invList", box).classList.toggle("hidden", mode !== "selected");
      }));
      $$("input[name=role]", box).forEach((r) => (r.onchange = () => $("#invAccess", box).classList.toggle("hidden", r.value === "admin" && r.checked)));
      $("#invForm", box).onsubmit = async (e) => {
        e.preventDefault();
        const fd = Object.fromEntries(new FormData(e.target));
        try {
          const r = await post("/api/admin/users", { ...fd, data_access: mode, connections: $$("#invList input:checked", box).map((x) => x.value) });
          closeModal();
          initAdminView();
          linkDialog(r.user, r.invite_url, "invite", r.emailed);
        } catch (err) { $("#invErr", box).textContent = err.message; }
      };
    });
  }

  function renderAccess(body, data) {
    const people = data.users.filter((u) => u.role !== "admin");
    if (!data.connections.length) { body.innerHTML = `<div class="empty big">No connections yet.</div>`; return; }
    body.innerHTML = `<p class="sub" style="margin-bottom:14px">Tick which connections each person can use. Admins always see everything.</p>
      <div class="table-card"><table class="conn-table access-grid"><thead><tr><th>Person</th><th class="c">All data</th>
        ${data.connections.map((c) => `<th class="c">${esc(c.name)}</th>`).join("")}</tr></thead><tbody>
        ${people.map((u) => `<tr data-id="${u.id}"><td><b>${esc(u.name)}</b> <span class="role-pill ${u.role}">${ROLE_LABEL[u.role]}</span><div class="muted small">${esc(u.email)}</div></td>
          <td class="c"><input type="checkbox" class="cb" data-all ${u.data_access !== "selected" ? "checked" : ""} aria-label="All data for ${esc(u.name)}"></td>
          ${data.connections.map((c) => `<td class="c"><input type="checkbox" class="cb" data-c="${c.id}" ${u.data_access !== "selected" || (u.connections || []).includes(c.id) ? "checked" : ""}
            ${u.data_access !== "selected" ? "disabled" : ""} aria-label="${esc(c.name)} for ${esc(u.name)}"></td>`).join("")}</tr>`).join("")
          || `<tr><td colspan="${data.connections.length + 2}" class="muted">Invite editors or viewers to manage their access here.</td></tr>`}
      </tbody></table></div>`;
    $$("tr[data-id]", body).forEach((tr) => {
      const save = async () => {
        const all = $("[data-all]", tr).checked;
        $$("[data-c]", tr).forEach((cb) => { cb.disabled = all; if (all) cb.checked = true; });
        try {
          await post(`/api/admin/users/${tr.dataset.id}`, { data_access: all ? "all" : "selected", connections: $$("[data-c]:checked", tr).map((x) => x.dataset.c) }, "PATCH");
          toast("Access saved.");
        } catch (err) { toast(err.message); }
      };
      $$("input", tr).forEach((cb) => (cb.onchange = save));
    });
  }

  function renderSharing(body) {
    const st = SESSION.settings || { public_links: "editors", viewers_can_share: "1" };
    body.innerHTML = `<div class="settings-list">
      <div class="setting"><div><b>Public links</b><p>Read-only links that anyone with the link can open, even without an account.</p></div>
        <div class="seg3" id="plMode">${[["off", "Off"], ["editors", "Editors and admins"], ["everyone", "Everyone"]].map(([v, l]) =>
          `<button type="button" data-v="${v}" class="${st.public_links === v ? "active" : ""}">${l}</button>`).join("")}</div></div>
      <div class="setting"><div><b>Viewers can share with people</b><p>Let viewers send insights to colleagues in this workspace. Editors and admins always can.</p></div>
        <input type="checkbox" class="switch" id="vShare" ${st.viewers_can_share === "1" ? "checked" : ""} aria-label="Viewers can share"></div>
      </div>`;
    const save = async (vals) => {
      try { SESSION.settings = await post("/api/admin/settings", vals, "PUT"); toast("Sharing settings saved."); renderSharing(body); }
      catch (err) { toast(err.message); }
    };
    $$("#plMode button", body).forEach((b) => (b.onclick = () => save({ public_links: b.dataset.v })));
    $("#vShare", body).onchange = (e) => save({ viewers_can_share: e.target.checked });
  }

  const ACTION = {
    "workspace.secured": "secured the workspace", signin: "signed in", "user.invited": "invited", "user.updated": "updated",
    "user.removed": "removed", "user.link": "created a link for", "invite.accepted": "accepted the invite",
    "password.changed": "changed their password", "share.people": "shared", "share.link": "created a public link for",
    "settings.changed": "changed sharing settings", "connection.saved": "saved a connection",
  };
  async function renderActivity(body) {
    const { events } = await api("/api/admin/activity");
    body.innerHTML = events.length ? `<ol class="activity">${events.map((e) => `<li><span class="act-dot ${e.action.split(".")[0]}"></span>
        <div><b>${esc(e.actor)}</b> ${esc(ACTION[e.action] || e.action)} ${e.detail ? `<span class="muted">${esc(e.detail)}</span>` : ""}</div>
        <time>${ago(e.at)}</time></li>`).join("")}</ol>` : `<div class="empty big">No activity yet.</div>`;
  }
})();
