"""Persistent app state: saved connections, uploaded files, library, schedules, share links, ratings.

Uses SQLAlchemy so it runs on SQLite (default: data/app.db) or any server database via DATABASE_URL
(e.g. a Render / Neon / Supabase Postgres) — set DATABASE_URL to keep state across redeploys.
Credentials are encrypted at rest with Fernet; set IE_SECRET_KEY so the key survives restarts.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
import uuid

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import (Boolean, Column, Float, Integer, LargeBinary, MetaData, String, Table, Text, create_engine,
                        delete, insert, select, update)

DATA_DIR = os.environ.get("IE_DATA_DIR", os.path.join(os.path.dirname(__file__), "..", "data"))
os.makedirs(DATA_DIR, exist_ok=True)


def _db_url() -> str:
    url = (os.environ.get("DATABASE_URL") or "").strip()
    m = re.search(r"(?:postgres|postgresql)://[^\s'\"]+", url)      # also accepts a pasted  psql 'postgresql://…'
    if m:                                                          # Neon / Supabase / Render style: name the driver we install
        return "postgresql+psycopg2://" + m.group(0).split("://", 1)[1]
    url = url or f"sqlite:///{os.path.abspath(os.path.join(DATA_DIR, 'app.db'))}"
    return url


engine = create_engine(_db_url(), pool_pre_ping=True, future=True)
md = MetaData()

connections = Table(
    "ie_connections", md,
    Column("id", String(40), primary_key=True), Column("name", String(200)), Column("type", String(40)),
    Column("kind", String(10), default="single"), Column("config_enc", Text), Column("objects", Text),
    Column("rules", Text), Column("members", Text), Column("use_for_chat", Boolean, default=True),
    Column("created_by", String(200)), Column("created_at", Float), Column("updated_at", Float), Column("space", String(80), index=True),
)
blobs = Table(
    "ie_blobs", md,
    Column("id", String(40), primary_key=True), Column("conn_id", String(40), index=True),
    Column("filename", String(400)), Column("data", LargeBinary), Column("created_at", Float),
)
library = Table(
    "ie_library", md,
    Column("id", String(40), primary_key=True), Column("title", String(300)), Column("question", Text),
    Column("table_name", String(300)), Column("scope", Text), Column("result", Text),
    Column("created_by", String(200)), Column("created_at", Float), Column("space", String(80), index=True),
)
schedules = Table(
    "ie_schedules", md,
    Column("id", String(40), primary_key=True), Column("title", String(300)), Column("question", Text),
    Column("table_name", String(300)), Column("scope", Text), Column("freq", String(10)),
    Column("hour", Integer), Column("minute", Integer), Column("weekday", Integer), Column("monthday", Integer),
    Column("tz", String(60)), Column("recipients", Text), Column("active", Boolean, default=True),
    Column("created_by", String(200)), Column("created_at", Float), Column("next_run", Float),
    Column("last_run", Float), Column("last_status", Text), Column("last_result", Text),
    Column("space", String(80), index=True), Column("owner", String(80)),
)
shares = Table(
    "ie_shares", md,
    Column("id", String(40), primary_key=True), Column("title", String(300)), Column("question", Text),
    Column("result", Text), Column("created_by", String(200)), Column("created_at", Float),
)
ratings = Table(
    "ie_ratings", md,
    Column("id", String(40), primary_key=True), Column("question", Text), Column("masked", Text),
    Column("intent", String(40)), Column("rating", Integer), Column("created_by", String(200)), Column("created_at", Float),
)
md.create_all(engine)


def _upgrade():
    """Databases made before private spaces existed get the new columns; what they hold belongs to the admin's workspace."""
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    for t in (connections, library, schedules):
        have = {c["name"] for c in insp.get_columns(t.name)}
        for col in ("space", "owner"):
            if col in t.c and col not in have:
                with engine.begin() as cx:
                    cx.execute(text(f"ALTER TABLE {t.name} ADD COLUMN {col} VARCHAR(80)"))
        with engine.begin() as cx:
            if t is connections:
                cx.execute(update(t).where(t.c.space.is_(None), t.c.created_by == "system").values(space="*"))
            cx.execute(update(t).where(t.c.space.is_(None)).values(space="org"))


_upgrade()


# ------------------------------------------------------------------ crypto
def app_secret() -> bytes:
    """Key for signing browser cookies; derived from the same secret that encrypts saved credentials."""
    _fernet()                                 # creates the secret file on first use
    secret = os.environ.get("IE_SECRET_KEY") or open(os.path.join(DATA_DIR, "secret.key")).read().strip()
    return hashlib.sha256(b"sign:" + secret.encode()).digest()


def _fernet() -> Fernet:
    secret = os.environ.get("IE_SECRET_KEY")
    if not secret:
        p = os.path.join(DATA_DIR, "secret.key")
        if not os.path.exists(p):
            with open(p, "w") as f:
                f.write(base64.urlsafe_b64encode(os.urandom(32)).decode())
        secret = open(p).read().strip()
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)


def encrypt(obj: dict) -> str:
    return _fernet().encrypt(json.dumps(obj).encode()).decode()


def decrypt(tok: str | None) -> dict:
    if not tok:
        return {}
    try:
        return json.loads(_fernet().decrypt(tok.encode()))
    except (InvalidToken, ValueError):
        return {}


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:12]


def _j(v):
    return json.dumps(v, default=str) if v is not None else None


def _uj(v, default=None):
    if v is None:
        return default
    try:
        return json.loads(v)
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------ connections
def conn_row_to_dict(r, with_config=False) -> dict:
    d = dict(r._mapping)
    cfg = decrypt(d.pop("config_enc", None))
    out = {**d, "objects": _uj(d["objects"], []), "rules": _uj(d["rules"], {}), "members": _uj(d["members"], [])}
    out["config_public"] = {k: v for k, v in cfg.items() if k not in SECRET_FIELDS}
    if with_config:
        out["config"] = cfg
    return out


SECRET_FIELDS = {"password", "token_secret", "client_secret", "security_token", "access_token", "auth", "oauth_ref"}


def save_connection(d: dict) -> dict:
    now = time.time()
    cid = d.get("id") or new_id("c_")
    row = {"id": cid, "name": d["name"], "type": d["type"], "kind": d.get("kind", "single"),
           "config_enc": encrypt(d.get("config") or {}), "objects": _j(d.get("objects") or []),
           "rules": _j(d.get("rules") or {}), "members": _j(d.get("members") or []),
           "use_for_chat": bool(d.get("use_for_chat", True)), "created_by": d.get("created_by") or "anonymous",
           "created_at": d.get("created_at") or now, "updated_at": now, "space": d.get("space")}
    with engine.begin() as cx:
        if cx.execute(select(connections.c.id).where(connections.c.id == cid)).first():
            row.pop("created_at")
            row.pop("created_by")
            row.pop("space")                      # an edit never moves a connection
            cx.execute(update(connections).where(connections.c.id == cid).values(**row))
        else:
            cx.execute(insert(connections).values(**row))
    return get_connection(cid)


def get_connection(cid: str, with_config=False) -> dict | None:
    with engine.connect() as cx:
        r = cx.execute(select(connections).where(connections.c.id == cid)).first()
    return conn_row_to_dict(r, with_config) if r else None


def list_connections(with_config=False, spaces: list[str] | None = None) -> list[dict]:
    """Every saved connection, or those of the given spaces. Requests must go through spaces.connections()."""
    q = select(connections).order_by(connections.c.created_at.desc())
    if spaces is not None:
        q = q.where(connections.c.space.in_(spaces))
    with engine.connect() as cx:
        rows = cx.execute(q).fetchall()
    return [conn_row_to_dict(r, with_config) for r in rows]


def set_use_for_chat(cid: str, on: bool):
    with engine.begin() as cx:
        cx.execute(update(connections).where(connections.c.id == cid).values(use_for_chat=on, updated_at=time.time()))


def delete_connection(cid: str):
    with engine.begin() as cx:
        cx.execute(delete(connections).where(connections.c.id == cid))
        cx.execute(delete(blobs).where(blobs.c.conn_id == cid))


# ------------------------------------------------------------------ blobs (uploaded files)
def save_blob(conn_id: str, filename: str, data: bytes) -> str:
    bid = new_id("b_")
    with engine.begin() as cx:
        cx.execute(insert(blobs).values(id=bid, conn_id=conn_id, filename=filename, data=data, created_at=time.time()))
    return bid


def get_blobs(conn_id: str) -> list[tuple[str, bytes]]:
    with engine.connect() as cx:
        rows = cx.execute(select(blobs.c.filename, blobs.c.data).where(blobs.c.conn_id == conn_id)).fetchall()
    return [(r[0], bytes(r[1])) for r in rows]


def move_blobs(from_id: str, to_id: str):
    with engine.begin() as cx:
        cx.execute(delete(blobs).where(blobs.c.conn_id == to_id))
        cx.execute(update(blobs).where(blobs.c.conn_id == from_id).values(conn_id=to_id))


# ------------------------------------------------------------------ generic simple tables
def _insert(table, **row):
    row.setdefault("id", new_id())
    row.setdefault("created_at", time.time())
    with engine.begin() as cx:
        cx.execute(insert(table).values(**row))
    return row["id"]


def _rows(table, order="created_at", where=None):
    q = select(table).order_by(getattr(table.c, order).desc())
    if where is not None:
        q = q.where(where)
    with engine.connect() as cx:
        return [dict(r._mapping) for r in cx.execute(q).fetchall()]


def _get(table, rid):
    with engine.connect() as cx:
        r = cx.execute(select(table).where(table.c.id == rid)).first()
    return dict(r._mapping) if r else None


def _delete(table, rid):
    with engine.begin() as cx:
        cx.execute(delete(table).where(table.c.id == rid))


def _update(table, rid, **vals):
    with engine.begin() as cx:
        cx.execute(update(table).where(table.c.id == rid).values(**vals))


def add_library(title, question, table_name, scope, result, user, space=None):
    return _insert(library, title=title, question=question, table_name=table_name, scope=_j(scope),
                   result=_j(result), created_by=user, space=space)


def list_library(space):
    return [{**r, "scope": _uj(r["scope"], []), "result": None} for r in _rows(library, where=library.c.space == space)]


def get_library(rid):
    r = _get(library, rid)
    return {**r, "scope": _uj(r["scope"], []), "result": _uj(r["result"])} if r else None


def update_library_result(rid, result):
    _update(library, rid, result=_j(result))


def delete_library(rid):
    _delete(library, rid)


def add_schedule(**s):
    s["scope"] = _j(s.get("scope"))
    s["recipients"] = _j(s.get("recipients") or [])
    return _insert(schedules, **s)


def list_schedules(space=None):
    """All schedules (for the scheduler), or one space's."""
    out = []
    for r in _rows(schedules, where=None if space is None else schedules.c.space == space):
        out.append({**r, "scope": _uj(r["scope"], []), "recipients": _uj(r["recipients"], []),
                    "last_result": None, "has_result": bool(r["last_result"])})
    return out


def get_schedule(rid):
    r = _get(schedules, rid)
    if not r:
        return None
    return {**r, "scope": _uj(r["scope"], []), "recipients": _uj(r["recipients"], []), "last_result": _uj(r["last_result"])}


def update_schedule(rid, **vals):
    if "last_result" in vals:
        vals["last_result"] = _j(vals["last_result"])
    if "recipients" in vals:
        vals["recipients"] = _j(vals["recipients"])
    _update(schedules, rid, **vals)


def delete_schedule(rid):
    _delete(schedules, rid)


def add_share(title, question, result, user):
    return _insert(shares, id=new_id("s_"), title=title, question=question, result=_j(result), created_by=user)


def get_share(rid):
    r = _get(shares, rid)
    return {**r, "result": _uj(r["result"])} if r else None


def add_rating(question, masked, intent, rating, user):
    return _insert(ratings, question=question, masked=masked, intent=intent, rating=rating, created_by=user)
