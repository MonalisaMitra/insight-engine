"""Accounts, roles, data access and sharing between users.

Roles
    admin   everything, plus the Admin panel (users, access, sharing settings, activity)
    editor  ask, analyse, add/edit connections they can access, schedules, public links (if allowed)
    viewer  ask and analyse the data they were given access to, save to their library, share with people

Data access: per user, "all" connections or a selected list (enforced in connmgr.scope_ids and the
connection endpoints).

Sign-in is switched on as soon as the first admin exists. Until then the app is open (demo mode) and the
Admin panel offers "Secure this workspace": claiming the first admin needs the one-time setup code that is
printed in the server log at start-up (or IE_ADMIN_SETUP_CODE), so nobody else can claim an unsecured
deployment. Passwords are hashed with scrypt; sessions are random tokens stored hashed, sent as an
HttpOnly cookie.
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import logging
import os
import secrets
import threading
import time

from sqlalchemy import Column, Float, String, Table, Text, delete, insert, select, update

from . import store

log = logging.getLogger("insight-engine.auth")
ROLES = ("admin", "editor", "viewer")
RANK = {"viewer": 1, "editor": 2, "admin": 3}
COOKIE = "ie_session"
SESSION_DAYS = 14
INVITE_DAYS = 7

users = Table(
    "ie_users", store.md,
    Column("id", String(40), primary_key=True), Column("email", String(320), unique=True, index=True),
    Column("name", String(200)), Column("role", String(10)), Column("status", String(10)),
    Column("password", String(300)), Column("data_access", String(10), default="all"), Column("connections", Text),
    Column("invite_hash", String(80)), Column("invite_expires", Float), Column("invited_by", String(320)),
    Column("created_at", Float), Column("last_login", Float),
)
sessions = Table(
    "ie_sessions", store.md,
    Column("id", String(80), primary_key=True), Column("user_id", String(40), index=True),
    Column("created_at", Float), Column("expires", Float),
)
inbox = Table(
    "ie_inbox", store.md,
    Column("id", String(40), primary_key=True), Column("to_user", String(40), index=True),
    Column("from_user", String(40)), Column("from_name", String(200)), Column("title", String(300)),
    Column("question", Text), Column("result", Text), Column("message", Text),
    Column("created_at", Float), Column("read_at", Float),
)
audit = Table(
    "ie_audit", store.md,
    Column("id", String(40), primary_key=True), Column("at", Float, index=True), Column("actor", String(320)),
    Column("action", String(60)), Column("detail", Text),
)
settings = Table(
    "ie_settings", store.md,
    Column("id", String(60), primary_key=True), Column("value", Text),
)
store.md.create_all(store.engine)

CURRENT: contextvars.ContextVar = contextvars.ContextVar("ie_user", default=None)
SETUP_CODE = (os.environ.get("IE_ADMIN_SETUP_CODE") or "").strip() or f"{secrets.randbelow(10**8):08d}"
DEFAULT_SETTINGS = {"public_links": "editors", "viewers_can_share": "1"}


# ------------------------------------------------------------------ helpers
def now() -> float:
    return time.time()


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def check_password(pw: str, stored: str | None) -> bool:
    try:
        _, salt, h = (stored or "").split("$")
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(got.hex(), h)
    except (ValueError, TypeError):
        return False


def password_problem(pw: str) -> str | None:
    if len(pw or "") < 10:
        return "Use at least 10 characters."
    if pw.lower() == pw or pw.upper() == pw or not any(c.isdigit() for c in pw):
        return "Mix upper- and lower-case letters and at least one number."
    return None


def _norm_email(e: str) -> str:
    return (e or "").strip().lower()


def _row(r) -> dict | None:
    if not r:
        return None
    d = dict(r._mapping)
    d["connections"] = store._uj(d.get("connections"), []) or []
    return d


def public(u: dict | None) -> dict | None:
    if not u:
        return None
    return {k: u.get(k) for k in ("id", "email", "name", "role", "status", "data_access", "connections",
                                  "created_at", "last_login", "invited_by")}


def log_event(action: str, detail: str = "", actor: str | None = None):
    u = CURRENT.get()
    try:
        with store.engine.begin() as cx:
            cx.execute(insert(audit).values(id=store.new_id("a_"), at=now(), actor=actor or (u["email"] if u else "system"),
                                            action=action, detail=detail[:1000]))
    except Exception:  # noqa: BLE001
        log.warning("audit write failed", exc_info=True)


# ------------------------------------------------------------------ users
_COUNT = {"at": 0.0, "n": 0}
_LOCK = threading.Lock()


def user_count(fresh: bool = False) -> int:
    if fresh or now() - _COUNT["at"] > 20:
        with store.engine.connect() as cx:
            n = len(cx.execute(select(users.c.id).where(users.c.status != "removed")).fetchall())
        _COUNT.update(at=now(), n=n)
    return _COUNT["n"]


def enabled() -> bool:
    """Sign-in is required once the first account exists."""
    return user_count() > 0


def persistent() -> bool:
    return bool(os.environ.get("DATABASE_URL"))


def get_user(uid: str) -> dict | None:
    with store.engine.connect() as cx:
        return _row(cx.execute(select(users).where(users.c.id == uid)).first())


def get_by_email(email: str) -> dict | None:
    with store.engine.connect() as cx:
        return _row(cx.execute(select(users).where(users.c.email == _norm_email(email))).first())


def list_users() -> list[dict]:
    with store.engine.connect() as cx:
        rows = cx.execute(select(users).order_by(users.c.created_at)).fetchall()
    return [public(_row(r)) for r in rows]


def admins() -> list[dict]:
    return [u for u in list_users() if u["role"] == "admin" and u["status"] == "active"]


def create_user(email: str, name: str, role: str, data_access: str = "all", connections=None,
                password: str | None = None, invited_by: str | None = None) -> tuple[dict, str | None]:
    email = _norm_email(email)
    if "@" not in email or "." not in email.split("@")[-1]:
        raise ValueError("Enter a valid e-mail address.")
    if role not in ROLES:
        raise ValueError("Role must be admin, editor or viewer.")
    if get_by_email(email):
        raise ValueError("A user with this e-mail already exists.")
    token = None if password else secrets.token_urlsafe(24)
    row = {"id": store.new_id("u_"), "email": email, "name": (name or email.split("@")[0]).strip()[:200], "role": role,
           "status": "active" if password else "invited", "password": hash_password(password) if password else None,
           "data_access": "selected" if data_access == "selected" else "all", "connections": store._j(list(connections or [])),
           "invite_hash": _sha(token) if token else None, "invite_expires": now() + INVITE_DAYS * 86400 if token else None,
           "invited_by": invited_by, "created_at": now(), "last_login": None}
    with store.engine.begin() as cx:
        cx.execute(insert(users).values(**row))
    user_count(fresh=True)
    return get_user(row["id"]), token


def update_user(uid: str, **vals) -> dict:
    u = get_user(uid)
    if not u:
        raise KeyError("No such user.")
    if "role" in vals and vals["role"] not in ROLES:
        raise ValueError("Role must be admin, editor or viewer.")
    losing_admin = u["role"] == "admin" and u["status"] == "active" and (
        vals.get("role", "admin") != "admin" or vals.get("status", "active") != "active")
    if losing_admin and len(admins()) <= 1:
        raise ValueError("Keep at least one active admin.")
    if "connections" in vals:
        vals["connections"] = store._j(list(vals["connections"] or []))
    if "data_access" in vals:
        vals["data_access"] = "selected" if vals["data_access"] == "selected" else "all"
    if "password" in vals:
        vals["password"] = hash_password(vals["password"])
    with store.engine.begin() as cx:
        cx.execute(update(users).where(users.c.id == uid).values(**vals))
        if vals.get("status") in ("disabled", "removed") or "password" in vals:
            cx.execute(delete(sessions).where(sessions.c.user_id == uid))
    user_count(fresh=True)
    return get_user(uid)


def delete_user(uid: str):
    u = get_user(uid)
    if not u:
        return
    if u["role"] == "admin" and u["status"] == "active" and len(admins()) <= 1:
        raise ValueError("Keep at least one active admin.")
    with store.engine.begin() as cx:
        cx.execute(delete(users).where(users.c.id == uid))
        cx.execute(delete(sessions).where(sessions.c.user_id == uid))
        cx.execute(delete(inbox).where(inbox.c.to_user == uid))
    user_count(fresh=True)


def new_invite(uid: str) -> str:
    token = secrets.token_urlsafe(24)
    with store.engine.begin() as cx:
        cx.execute(update(users).where(users.c.id == uid).values(invite_hash=_sha(token),
                                                                 invite_expires=now() + INVITE_DAYS * 86400))
    return token


def user_for_invite(token: str) -> dict | None:
    if not token:
        return None
    with store.engine.connect() as cx:
        u = _row(cx.execute(select(users).where(users.c.invite_hash == _sha(token))).first())
    if not u or (u.get("invite_expires") or 0) < now() or u["status"] == "disabled":
        return None
    return u


def accept_invite(token: str, password: str, name: str | None = None) -> dict:
    u = user_for_invite(token)
    if not u:
        raise ValueError("This invite link is invalid or has expired. Ask your admin for a new one.")
    vals = {"status": "active", "invite_hash": None, "invite_expires": None, "password": password}
    if name:
        vals["name"] = name.strip()[:200]
    return update_user(u["id"], **vals)


# ------------------------------------------------------------------ sessions & login
_FAILS: dict[str, list[float]] = {}


def throttled(key: str) -> bool:
    recent = [t for t in _FAILS.get(key, []) if now() - t < 600]
    _FAILS[key] = recent
    return len(recent) >= 6


def note_failure(key: str):
    _FAILS.setdefault(key, []).append(now())


def login(email: str, password: str, ip: str = "") -> dict:
    key = f"{_norm_email(email)}|{ip}"
    if throttled(key):
        raise PermissionError("Too many attempts. Wait 10 minutes and try again.")
    u = get_by_email(email)
    if not u or u["status"] != "active" or not check_password(password, u.get("password")):
        note_failure(key)
        raise PermissionError("Wrong e-mail or password.")
    _FAILS.pop(key, None)
    with store.engine.begin() as cx:
        cx.execute(update(users).where(users.c.id == u["id"]).values(last_login=now()))
    return u


def new_session(uid: str) -> str:
    token = secrets.token_urlsafe(32)
    with store.engine.begin() as cx:
        cx.execute(insert(sessions).values(id=_sha(token), user_id=uid, created_at=now(), expires=now() + SESSION_DAYS * 86400))
        cx.execute(delete(sessions).where(sessions.c.expires < now()))
    return token


def end_session(token: str | None):
    if token:
        with store.engine.begin() as cx:
            cx.execute(delete(sessions).where(sessions.c.id == _sha(token)))


def user_from_token(token: str | None) -> dict | None:
    if not token:
        return None
    with store.engine.connect() as cx:
        s = cx.execute(select(sessions).where(sessions.c.id == _sha(token))).first()
        if not s or s.expires < now():
            return None
        u = _row(cx.execute(select(users).where(users.c.id == s.user_id)).first())
    return u if u and u["status"] == "active" else None


# ------------------------------------------------------------------ permissions
def current() -> dict | None:
    return CURRENT.get()


def can(role: str) -> bool:
    """Open mode (no accounts yet) allows everything."""
    if not enabled():
        return True
    u = current()
    return bool(u) and RANK.get(u["role"], 0) >= RANK[role]


def allowed_connections() -> set[str] | None:
    """None = all connections; otherwise the ids this user may use."""
    u = current()
    if not enabled() or not u or u["role"] == "admin" or u.get("data_access") != "selected":
        return None
    return set(u.get("connections") or [])


def grant_connection(cid: str):
    """A user who creates a connection can always use it."""
    u = current()
    if u and u.get("data_access") == "selected" and cid not in (u.get("connections") or []):
        update_user(u["id"], connections=(u.get("connections") or []) + [cid])


def actor_label() -> str | None:
    u = current()
    return u["email"] if u else None


# ------------------------------------------------------------------ settings
def get_settings() -> dict:
    with store.engine.connect() as cx:
        rows = {r.id: r.value for r in cx.execute(select(settings)).fetchall()}
    return {**DEFAULT_SETTINGS, **rows}


def set_settings(**vals):
    with store.engine.begin() as cx:
        for k, v in vals.items():
            if k not in DEFAULT_SETTINGS:
                continue
            cx.execute(delete(settings).where(settings.c.id == k))
            cx.execute(insert(settings).values(id=k, value=str(v)))


def can_public_link() -> bool:
    mode = get_settings()["public_links"]
    return mode == "everyone" or (mode == "editors" and can("editor")) or (mode == "off" and not enabled())


def can_share_people() -> bool:
    return can("editor") or get_settings()["viewers_can_share"] == "1"


# ------------------------------------------------------------------ inbox (insights shared with people)
def share_with(to_ids: list[str], title: str, question: str, result: dict, message: str = "") -> int:
    u = current()
    n = 0
    with store.engine.begin() as cx:
        for uid in dict.fromkeys(to_ids):
            if u and uid == u["id"]:
                continue
            cx.execute(insert(inbox).values(id=store.new_id("i_"), to_user=uid, from_user=u["id"] if u else None,
                                            from_name=(u["name"] if u else "Someone"), title=title[:300], question=question,
                                            result=store._j(result), message=(message or "")[:1000], created_at=now(), read_at=None))
            n += 1
    return n


def my_inbox() -> list[dict]:
    u = current()
    if not u:
        return []
    with store.engine.connect() as cx:
        rows = cx.execute(select(inbox).where(inbox.c.to_user == u["id"]).order_by(inbox.c.created_at.desc())).fetchall()
    return [{**{k: v for k, v in dict(r._mapping).items() if k != "result"}} for r in rows]


def inbox_item(iid: str) -> dict | None:
    u = current()
    with store.engine.connect() as cx:
        r = cx.execute(select(inbox).where(inbox.c.id == iid)).first()
    if not r or not u or r.to_user != u["id"]:
        return None
    d = dict(r._mapping)
    d["result"] = store._uj(d["result"])
    return d


def mark_read(iid: str):
    u = current()
    if u:
        with store.engine.begin() as cx:
            cx.execute(update(inbox).where((inbox.c.id == iid) & (inbox.c.to_user == u["id"])).values(read_at=now()))


def delete_inbox(iid: str):
    u = current()
    if u:
        with store.engine.begin() as cx:
            cx.execute(delete(inbox).where((inbox.c.id == iid) & (inbox.c.to_user == u["id"])))


def recent_audit(limit: int = 200) -> list[dict]:
    with store.engine.connect() as cx:
        rows = cx.execute(select(audit).order_by(audit.c.at.desc()).limit(limit)).fetchall()
    return [dict(r._mapping) for r in rows]


def announce_setup_code():
    if user_count(fresh=True) == 0:
        log.warning("No admin yet. To secure this workspace, open Admin in the app and use setup code %s", SETUP_CODE)
