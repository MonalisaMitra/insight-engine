"""Who sees what: private spaces and shared workspaces.

Every connection, saved answer and schedule lives in exactly one space:
  <person id>   a private space. Nobody else can see it.
  w_...         a workspace somebody created. Its members share everything in it.
  org           (only when an admin has switched on accounts) the admin's workspace; roles and data access apply.
  *             the built-in demo data: visible to everyone, and each space can switch it off or remove it for itself.

A person is the signed-in account, or, while accounts are off, a browser profile: a random secret kept in an http-only
cookie, combined with the e-mail typed under "Your profile". Typing somebody else's e-mail in another browser therefore
opens an empty space, never theirs.

Code that runs outside a request has no space and sees nothing; background work must say on whose behalf it runs (acting_as).
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import hmac
import secrets
import time

from sqlalchemy import Boolean, Column, Float, String, Table, delete, insert, select, update

from . import auth, store

ORG, SHARED = "org", "*"
PROFILE_COOKIE, WHO_COOKIE, SPACE_COOKIE = "ie_profile", "ie_who", "ie_space"
INVITE_DAYS = 7
ROLES = ("viewer", "editor")

PERSON: contextvars.ContextVar = contextvars.ContextVar("ie_person", default=None)
LABEL: contextvars.ContextVar = contextvars.ContextVar("ie_label", default="")
SPACE: contextvars.ContextVar = contextvars.ContextVar("ie_space", default=None)

workspaces = Table(
    "ie_workspaces", store.md,
    Column("id", String(40), primary_key=True), Column("name", String(200)), Column("owner", String(80)), Column("created_at", Float),
)
members = Table(
    "ie_workspace_members", store.md,
    Column("id", String(130), primary_key=True), Column("workspace", String(40), index=True), Column("person", String(80), index=True),
    Column("label", String(320)), Column("role", String(10)), Column("added_at", Float),
)
invites = Table(
    "ie_workspace_invites", store.md,
    Column("id", String(80), primary_key=True), Column("workspace", String(40), index=True), Column("role", String(10)), Column("expires", Float),
)
prefs = Table(                                    # a space's own choices about the shared demo data
    "ie_space_prefs", store.md,
    Column("id", String(130), primary_key=True), Column("space", String(80), index=True), Column("conn", String(40)),
    Column("use_for_chat", Boolean, default=True), Column("hidden", Boolean, default=False),
)
store.md.create_all(store.engine)


# ------------------------------------------------------------------ browser profiles (accounts off)
def _sign(v: str) -> str:
    return hmac.new(store.app_secret(), b"profile:" + v.encode(), hashlib.sha256).hexdigest()[:32]


def new_browser() -> str:
    v = secrets.token_urlsafe(24)
    return f"{v}.{_sign(v)}"


def browser_ok(cookie: str | None) -> bool:
    v, _, sig = (cookie or "").partition(".")
    return bool(v) and hmac.compare_digest(sig.encode(), _sign(v).encode())


def profile_id(cookie: str, who: str | None) -> str:
    name = " ".join((who or "").lower().split())[:320]
    return "p_" + hmac.new(store.app_secret(), f"{cookie.partition('.')[0]}|{name}".encode(), hashlib.sha256).hexdigest()[:32]


# ------------------------------------------------------------------ the current person and space
def person() -> str | None:
    u = auth.current()
    return u["id"] if u else PERSON.get()


def label() -> str:
    u = auth.current()
    return (u["name"] or u["email"]) if u else (LABEL.get() or "Someone")


def home() -> str | None:
    """Where a person starts: the admin's workspace when accounts are on, otherwise their private space."""
    return ORG if auth.current() else person()


def current() -> str | None:
    return SPACE.get()


def choose(wanted: str | None) -> str | None:
    """The space this request works in; falls back to home when the wanted one isn't (or is no longer) allowed."""
    me = person()
    if not me:
        return None
    if wanted == "personal":
        return me
    if wanted and wanted.startswith("w_") and role_in(wanted, me):
        return wanted
    return home()


def role_in(ws: str, who: str | None = None) -> str | None:
    who = who or person()
    if not who:
        return None
    with store.engine.connect() as cx:
        r = cx.execute(select(members.c.role).where(members.c.id == f"{ws}|{who}")).first()
    return r.role if r else None


def rank() -> int | None:
    """Role limits inside a workspace (None: no extra limit)."""
    sp = current()
    if not sp or not sp.startswith("w_"):
        return None
    return {"owner": 3, "editor": 2, "viewer": 1}.get(role_in(sp) or "", 0)


@contextlib.contextmanager
def acting_as(who: str | None, space: str | None, user: dict | None = None):
    """Run background work (a schedule, start-up) with exactly one person's view of the data."""
    toks = [(PERSON, PERSON.set(who)), (SPACE, SPACE.set(space)), (auth.CURRENT, auth.CURRENT.set(user))]
    try:
        yield
    finally:
        for var, t in reversed(toks):
            var.reset(t)


# ------------------------------------------------------------------ connections
def _prefs(space: str) -> dict:
    with store.engine.connect() as cx:
        return {r.conn: r for r in cx.execute(select(prefs).where(prefs.c.space == space)).fetchall()}


def _set_pref(conn: str, **vals):
    space = current()
    key = f"{space}|{conn}"
    with store.engine.begin() as cx:
        if cx.execute(select(prefs.c.id).where(prefs.c.id == key)).first():
            cx.execute(update(prefs).where(prefs.c.id == key).values(**vals))
        else:
            cx.execute(insert(prefs).values(**{"id": key, "space": space, "conn": conn, "use_for_chat": True, "hidden": False, **vals}))


def connections(with_config: bool = False) -> list[dict]:
    """The connections of the current space that this person may use."""
    space = current()
    if not space:
        return []
    rows = store.list_connections(with_config=with_config, spaces=[space, SHARED])
    if space != SHARED:
        pr = _prefs(space)
        rows = [{**c, "use_for_chat": pr[c["id"]].use_for_chat} if c["space"] == SHARED and c["id"] in pr else c
                for c in rows if not (c["space"] == SHARED and c["id"] in pr and pr[c["id"]].hidden)]
    if space == ORG:
        allowed = auth.allowed_connections()
        if allowed is not None:
            rows = [c for c in rows if c["id"] in allowed]
    return rows


def connection(cid: str | None, with_config: bool = False) -> dict | None:
    return next((c for c in connections(with_config) if c["id"] == cid), None) if cid else None


def set_use(c: dict, on: bool):
    if c["space"] == SHARED and current() != SHARED:
        _set_pref(c["id"], use_for_chat=on)
    else:
        store.set_use_for_chat(c["id"], on)


def hide(cid: str):
    _set_pref(cid, hidden=True, use_for_chat=False)


# ------------------------------------------------------------------ workspaces
def _ws(ws: str) -> dict | None:
    with store.engine.connect() as cx:
        r = cx.execute(select(workspaces).where(workspaces.c.id == ws)).first()
    return dict(r._mapping) if r else None


def mine() -> list[dict]:
    me = person()
    with store.engine.connect() as cx:
        rows = cx.execute(select(workspaces, members.c.role).join(members, members.c.workspace == workspaces.c.id)
                          .where(members.c.person == me).order_by(workspaces.c.created_at)).fetchall()
        n = {}
        for r in cx.execute(select(members.c.workspace).where(members.c.workspace.in_([r.id for r in rows] or [""]))).fetchall():
            n[r.workspace] = n.get(r.workspace, 0) + 1
    return [{"id": r.id, "name": r.name, "role": r.role, "members": n.get(r.id, 0)} for r in rows]


def create(name: str) -> dict:
    name = " ".join((name or "").split())[:200]
    if not name:
        raise ValueError("Give the workspace a name.")
    if sum(1 for w in mine() if w["role"] == "owner") >= 20:
        raise ValueError("You already own 20 workspaces. Delete one first.")
    ws = store.new_id("w_")
    with store.engine.begin() as cx:
        cx.execute(insert(workspaces).values(id=ws, name=name, owner=person(), created_at=time.time()))
    _add(ws, person(), label(), "owner")
    return _ws(ws)


def _add(ws: str, who: str, lab: str, role: str):
    key = f"{ws}|{who}"
    with store.engine.begin() as cx:
        if not cx.execute(select(members.c.id).where(members.c.id == key)).first():
            cx.execute(insert(members).values(id=key, workspace=ws, person=who, label=(lab or "Someone")[:320], role=role, added_at=time.time()))


def need(ws: str, owner: bool = False) -> dict:
    r, w = role_in(ws), _ws(ws)
    if not r or not w:
        raise KeyError("You are not in this workspace.")
    if owner and r != "owner":
        raise PermissionError("Only the workspace owner can do this.")
    return {**w, "role": r}


def people(ws: str) -> list[dict]:
    me = person()
    with store.engine.connect() as cx:
        rows = cx.execute(select(members).where(members.c.workspace == ws).order_by(members.c.added_at)).fetchall()
    # the full person id is a private value, so members are addressed by a short fingerprint
    return [{"key": _key(r.person), "name": r.label, "role": r.role, "you": r.person == me} for r in rows]


def _key(who: str) -> str:
    return hashlib.sha256(who.encode()).hexdigest()[:16]


def _member(ws: str, key: str) -> str:
    with store.engine.connect() as cx:
        for r in cx.execute(select(members.c.person).where(members.c.workspace == ws)).fetchall():
            if _key(r.person) == key:
                return r.person
    raise KeyError("That person is not in this workspace.")


def invite(ws: str, role: str) -> str:
    need(ws, owner=True)
    if role not in ROLES:
        raise ValueError("Role must be editor or viewer.")
    tok = secrets.token_urlsafe(24)
    with store.engine.begin() as cx:
        cx.execute(delete(invites).where(invites.c.expires < time.time()))
        cx.execute(insert(invites).values(id=hashlib.sha256(tok.encode()).hexdigest(), workspace=ws, role=role, expires=time.time() + INVITE_DAYS * 86400))
    return tok


def look_up(tok: str) -> dict:
    with store.engine.connect() as cx:
        r = cx.execute(select(invites).where(invites.c.id == hashlib.sha256((tok or "").encode()).hexdigest())).first()
    w = _ws(r.workspace) if r and r.expires > time.time() else None
    if not w:
        raise ValueError("This invite has expired or was already used. Ask for a new one.")
    boss = next((p["name"] for p in people(w["id"]) if p["role"] == "owner"), "Someone")
    return {"workspace": w["id"], "name": w["name"], "role": r.role, "from": boss}


def join(tok: str) -> dict:
    inv = look_up(tok)
    if role_in(inv["workspace"]):
        return inv                                   # already a member: keep the link for the person it was meant for
    with store.engine.begin() as cx:                 # works once: only whoever deletes the row joins
        if not cx.execute(delete(invites).where(invites.c.id == hashlib.sha256(tok.encode()).hexdigest())).rowcount:
            raise ValueError("This invite was already used. Ask for a new one.")
    _add(inv["workspace"], person(), label(), inv["role"])
    return inv


def add_user(ws: str, uid: str, role: str):
    need(ws, owner=True)
    u = auth.get_user(uid)
    if role not in ROLES or not u or u["status"] not in ("active", "invited"):
        raise ValueError("Pick a person and a role.")
    _add(ws, uid, u["name"] or u["email"], role)


def set_role(ws: str, key: str, role: str):
    need(ws, owner=True)
    who = _member(ws, key)
    if role not in ROLES or role_in(ws, who) == "owner":
        raise ValueError("Role must be editor or viewer, and the owner stays the owner.")
    with store.engine.begin() as cx:
        cx.execute(update(members).where(members.c.id == f"{ws}|{who}").values(role=role))


def remove(ws: str, key: str):
    who = _member(ws, key)
    need(ws, owner=who != person())
    if role_in(ws, who) == "owner":
        raise ValueError("The owner can't leave. Delete the workspace instead.")
    with store.engine.begin() as cx:
        cx.execute(delete(members).where(members.c.id == f"{ws}|{who}"))


def erase(ws: str):
    """Removes the workspace itself; the caller has already deleted its connections."""
    with store.engine.begin() as cx:
        for t, col in ((members, members.c.workspace), (invites, invites.c.workspace), (prefs, prefs.c.space),
                       (store.library, store.library.c.space), (store.schedules, store.schedules.c.space)):
            cx.execute(delete(t).where(col == ws))
        cx.execute(delete(workspaces).where(workspaces.c.id == ws))


def move(src: str, dst: str, who: str | None = None):
    """Moves everything in one space to another (a private space into a new workspace, or a profile into an account)."""
    if not src or not dst or src == dst or src in (ORG, SHARED):
        return
    with store.engine.begin() as cx:
        for t in (store.connections, store.library, store.schedules):
            cx.execute(update(t).where(t.c.space == src).values(space=dst))
    if who:
        become(src, who)


def become(old: str, new: str):
    """A profile that changed its e-mail, or turned into an account, stays the same person in workspaces, sign-ins and schedules."""
    from . import oauth_connect
    with store.engine.begin() as cx:
        cx.execute(update(store.schedules).where(store.schedules.c.owner == old).values(owner=new))
        cx.execute(update(oauth_connect.tokens).where(oauth_connect.tokens.c.owner == old).values(owner=new))
        cx.execute(update(workspaces).where(workspaces.c.owner == old).values(owner=new))
        for r in cx.execute(select(members).where(members.c.person == old)).fetchall():
            if not cx.execute(select(members.c.id).where(members.c.id == f"{r.workspace}|{new}")).first():
                cx.execute(update(members).where(members.c.id == r.id).values(id=f"{r.workspace}|{new}", person=new))
