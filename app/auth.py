"""Accounts, roles, data access and sharing between users.

Roles
    admin   everything, plus the Admin panel (users, access, sharing settings, activity)
    editor  ask, analyse, add/edit connections they can access, schedules, public links (if allowed)
    viewer  ask and analyse the data they were given access to, save to their library, share with people

Data access: per user, "all" connections or a selected list (enforced in connmgr.scope_ids and the
connection endpoints).

Sign-in is switched on as soon as the first account is active. Until then the app is open (demo mode) and the
Admin panel offers "Secure this workspace":
  1. The person setting up asks the app for a setup code. The app generates a fresh 8-digit code that works once,
     expires after 15 minutes and allows 5 tries. It is e-mailed only to an owner address configured on the
     server (IE_ADMIN_EMAILS, e-mail addresses or @domains); otherwise it is written to the server log. Either
     way, receiving it proves you control the deployment, so nobody can claim an unsecured app from its URL.
  2. With the code, they name the first admin. The admin gets a one-time link and creates their own password,
     which activates the account and turns sign-in on. Setup again before that replaces the pending admin.

Passwords: at least 12 characters, mixed case and a number, not a common password; hashed with scrypt at
OWASP-recommended cost (older hashes are upgraded at the next sign-in). Sign-in is rate limited per e-mail
and per e-mail + address, and an unknown e-mail costs the same time as a wrong password. Sessions are random
tokens stored hashed, sent as an HttpOnly, SameSite cookie.
"""
from __future__ import annotations

import contextvars
import hashlib
import hmac
import logging
import os
import re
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
SETUP_TTL = 15 * 60          # a setup code works for 15 minutes
SETUP_TRIES = 5              # and for 5 attempts
SETUP_RESEND = 60            # one new code per e-mail per minute
SETUP_KEY = "_setup_codes"   # stored in the settings table (shared by every server process), never returned by get_settings
DEFAULT_SETTINGS = {"public_links": "editors", "viewers_can_share": "1"}


# ------------------------------------------------------------------ helpers
def now() -> float:
    return time.time()


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


# OWASP's scrypt setting for 16 MiB of memory (N=2^14, r=8, p=5); older hashes used p=1
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 5}


def _scrypt(pw: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(pw.encode(), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=64 * 1024 * 1024)


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = _scrypt(pw, salt, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${salt.hex()}${h.hex()}"


def _parse_hash(stored: str | None):
    parts = (stored or "").split("$")
    if len(parts) == 3:                                   # first format: fixed N=2^14, r=8, p=1
        return 2 ** 14, 8, 1, parts[1], parts[2]
    if len(parts) == 6:
        return int(parts[1]), int(parts[2]), int(parts[3]), parts[4], parts[5]
    raise ValueError("unknown hash")


def check_password(pw: str, stored: str | None) -> bool:
    try:
        n, r, p, salt, h = _parse_hash(stored)
        return hmac.compare_digest(_scrypt(pw or "", bytes.fromhex(salt), n, r, p).hex(), h)
    except (ValueError, TypeError):
        return False


def needs_rehash(stored: str | None) -> bool:
    try:
        n, r, p, *_ = _parse_hash(stored)
        return (n, r, p) != (SCRYPT["n"], SCRYPT["r"], SCRYPT["p"])
    except ValueError:
        return False


_DUMMY_HASH = None


def _burn_time(pw: str):
    """Spend the same time as a real check, so a missing account can't be told apart by timing."""
    global _DUMMY_HASH
    _DUMMY_HASH = _DUMMY_HASH or hash_password(secrets.token_urlsafe(12))
    check_password(pw, _DUMMY_HASH)


COMMON_PASSWORDS = {
    "password1234", "password12345", "password123!", "passw0rd1234", "qwerty123456", "qwertyuiop12", "123456789abc",
    "welcome12345", "welcome2024!", "welcome2025!", "welcome2026!", "letmein12345", "iloveyou1234", "administrator1",
    "admin1234567", "changeme1234", "football1234", "monkey123456", "dragon123456", "sunshine1234", "princess1234",
    "abc123456789", "trustno11234", "summer2025!!", "winter2025!!", "company12345", "p@ssw0rd1234", "password2024",
    "password2025", "password2026", "qwerty12345!", "1q2w3e4r5t6y", "zaq12wsxcde3",
}


def password_problem(pw: str, email: str | None = None) -> str | None:
    pw = pw or ""
    if len(pw) < 12:
        return "Use at least 12 characters."
    if len(pw) > 200:
        return "Use at most 200 characters."
    if pw.lower() == pw or pw.upper() == pw or not any(c.isdigit() for c in pw):
        return "Mix upper- and lower-case letters and at least one number."
    low = pw.lower()
    if low in COMMON_PASSWORDS or low.rstrip("!0123456789") in {"password", "qwerty", "welcome", "letmein", "admin", "changeme"}:
        return "That password is too common. Choose something harder to guess."
    local = _norm_email(email or "").split("@")[0]
    if len(local) >= 4 and local in low:
        return "Don't use your e-mail name in your password."
    if len(set(pw)) < 5:
        return "Use more different characters."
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
            n = len(cx.execute(select(users.c.id).where(users.c.status == "active")).fetchall())
        _COUNT.update(at=now(), n=n)
    return _COUNT["n"]


def enabled() -> bool:
    """Sign-in is required once the first account is active (has set its password)."""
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


def pending_admin() -> dict | None:
    """The first admin named at setup who has not created a password yet (only while sign-in is off)."""
    if enabled():
        return None
    with store.engine.connect() as cx:
        r = cx.execute(select(users).where(users.c.role == "admin", users.c.status == "invited")
                       .order_by(users.c.created_at.desc())).first()
    return _row(r)


def start_setup(email: str, name: str) -> tuple[dict, str]:
    """Name the first admin without a password; returns the user and the one-time link token."""
    with store.engine.begin() as cx:                 # a new setup replaces any earlier, unfinished one
        cx.execute(delete(users).where(users.c.status == "invited"))
    return create_user(email, name, "admin", invited_by="setup")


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
_FAILS_LOCK = threading.Lock()


def throttled(key: str, limit: int = 6, window: int = 600) -> bool:
    with _FAILS_LOCK:
        recent = [t for t in _FAILS.get(key, []) if now() - t < window]
        _FAILS[key] = recent
        return len(recent) >= limit


def note_failure(key: str):
    with _FAILS_LOCK:
        _FAILS.setdefault(key, []).append(now())
        if len(_FAILS) > 20000:                       # keep memory bounded under a flood of random keys
            for k in list(_FAILS)[:5000]:
                _FAILS.pop(k, None)


def login(email: str, password: str, ip: str = "") -> dict:
    em = _norm_email(email)
    pair, acct = f"login|{em}|{ip}", f"login|{em}"
    # 6 misses from one address, or 20 from anywhere, lock that e-mail for 15 minutes
    if throttled(pair, 6, 900) or throttled(acct, 20, 900):
        raise PermissionError("Too many attempts. Wait 15 minutes and try again, or ask your admin for a reset link.")
    u = get_by_email(em)
    if not u or u["status"] != "active" or not u.get("password"):
        _burn_time(password)
        ok = False
    else:
        ok = check_password(password, u.get("password"))
    if not ok:
        note_failure(pair)
        note_failure(acct)
        raise PermissionError("Wrong e-mail or password.")
    with _FAILS_LOCK:
        _FAILS.pop(pair, None)
    vals = {"last_login": now()}
    if needs_rehash(u.get("password")):
        vals["password"] = hash_password(password)    # upgrade an older hash now that we have the password
    with store.engine.begin() as cx:
        cx.execute(update(users).where(users.c.id == u["id"]).values(**vals))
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
    from . import spaces
    u = current()
    have = 3 if not enabled() else RANK.get(u["role"], 0) if u else 0
    limit = spaces.rank()                              # inside a workspace, the role the owner gave applies as well
    return min(have, 3 if limit is None else limit) >= RANK[role]


def allowed_connections() -> set[str] | None:
    """None = all connections; otherwise the ids this user may use."""
    u = current()
    if not enabled() or not u or u["role"] == "admin" or u.get("data_access") != "selected":
        return None
    return set(u.get("connections") or [])


def grant_connection(cid: str):
    """A user who creates a connection can always use it."""
    from . import spaces
    u = current()
    if u and spaces.current() == spaces.ORG and u.get("data_access") == "selected" and cid not in (u.get("connections") or []):
        update_user(u["id"], connections=(u.get("connections") or []) + [cid])


def actor_label() -> str | None:
    u = current()
    return u["email"] if u else None


# ------------------------------------------------------------------ settings
def get_settings() -> dict:
    with store.engine.connect() as cx:
        rows = {r.id: r.value for r in cx.execute(select(settings)).fetchall()}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in rows.items() if k in DEFAULT_SETTINGS}}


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
        log.warning("No admin yet. To secure this workspace, open Admin → Secure this workspace in the app and "
                    "generate a setup code%s.", " (it will be e-mailed to " + ", ".join(owner_emails()) + ")"
                    if owner_emails() and email_ready() else " (it will appear here in the log)")


# ------------------------------------------------------------------ setup codes (first admin)
def owner_emails() -> list[str]:
    """Who may receive a setup code by e-mail: addresses or @domains from IE_ADMIN_EMAILS."""
    return [x.strip().lower() for x in re.split(r"[,;\s]+", os.environ.get("IE_ADMIN_EMAILS", "")) if x.strip()]


def email_ready() -> bool:
    return bool(os.environ.get("SMTP_HOST"))


def is_owner_email(email: str) -> bool:
    e = _norm_email(email)
    return any(e == o or (o.startswith("@") and e.endswith(o)) for o in owner_emails())


def _codes() -> dict:
    with store.engine.connect() as cx:
        r = cx.execute(select(settings.c.value).where(settings.c.id == SETUP_KEY)).first()
    d = store._uj(r.value, {}) if r else {}
    return {k: v for k, v in (d or {}).items() if v.get("expires", 0) > now()}


def _save_codes(d: dict):
    with store.engine.begin() as cx:
        cx.execute(delete(settings).where(settings.c.id == SETUP_KEY))
        if d:
            cx.execute(insert(settings).values(id=SETUP_KEY, value=store._j(d)))


def _code_hash(code: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{code}".encode()).hexdigest()


def new_setup_code(email: str, name: str) -> str:
    """A fresh one-time code for naming this person as the first admin. Returns the code (the caller delivers it)."""
    if enabled():
        raise ValueError("This workspace already has an admin. Sign in instead.")
    em = _norm_email(email)
    if "@" not in em or "." not in em.split("@")[-1]:
        raise ValueError("Enter a valid e-mail address.")
    with _LOCK:
        d = _codes()
        if em in d and now() - d[em].get("sent", 0) < SETUP_RESEND:
            raise PermissionError("A code was just sent. Wait a minute before asking for another.")
        if len(d) >= 10:
            raise PermissionError("Too many setup codes are waiting. Wait 15 minutes and try again.")
        code, salt = f"{secrets.randbelow(10 ** 8):08d}", secrets.token_hex(8)
        d[em] = {"hash": _code_hash(code, salt), "salt": salt, "name": (name or "").strip()[:200],
                 "expires": now() + SETUP_TTL, "tries": 0, "sent": now()}
        _save_codes(d)
    return code


def use_setup_code(email: str, code: str) -> dict:
    """Checks and spends a setup code. Returns what was stored with it (the name); raises on any problem."""
    em = _norm_email(email)
    code = re.sub(r"\D", "", code or "")
    with _LOCK:
        d = _codes()
        e = d.get(em)
        if not e:
            raise PermissionError("There's no valid setup code for this e-mail. Generate a new one.")
        e["tries"] = e.get("tries", 0) + 1
        ok = len(code) == 8 and hmac.compare_digest(_code_hash(code, e["salt"]), e["hash"])
        if ok or e["tries"] >= SETUP_TRIES:
            d.pop(em)                                      # used, or too many wrong tries: the code is gone
        _save_codes(d)
    if not ok:
        left = SETUP_TRIES - e["tries"]
        raise PermissionError(f"That code isn't right. {left} {'try' if left == 1 else 'tries'} left." if left > 0
                              else "Too many wrong tries, so that code was cancelled. Generate a new one.")
    return e
