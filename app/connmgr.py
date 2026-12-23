"""Keeps the in-memory catalog in sync with saved connections (load, reload, combine, scope)."""
from __future__ import annotations

import ctypes
import gc
import logging
import os
import threading
import time
import traceback

import pandas as pd

from . import sources, store
from .catalog import ScopedCatalog, catalog

log = logging.getLogger("insight-engine")
STATUS: dict[str, dict] = {}     # connection id -> {state, message, tables, loaded_at}
_lock = threading.RLock()


def _set(cid, **kw):
    STATUS[cid] = {**STATUS.get(cid, {}), **kw}


def _give_back_memory():
    """Loading needs several times the memory of the finished table; hand it back to the system afterwards."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):         # not Linux
        pass


def load_connection(conn: dict) -> dict:
    """One at a time: two big loads together could exceed a small server's memory."""
    with _lock:
        try:
            return _load_connection(conn)
        finally:
            _give_back_memory()


def _load_connection(conn: dict) -> dict:
    """conn must include 'config' (decrypted). Loads (or reloads) it into the catalog."""
    cid = conn["id"]
    _set(cid, state="loading", message="", started=time.time())
    try:
        if conn["kind"] == "multi":
            return build_multi(conn)
        files = store.get_blobs(cid)
        frames, warns = sources.load(conn["type"], conn["config"], conn["objects"], files)
        frames, w2 = sources.apply_rules(frames, conn["rules"])
        details = {k: v for k, v in conn.get("config_public", {}).items() if k in ("host", "database", "server_url", "site", "site_url")}
        src = catalog.add_source(conn["name"], conn["type"], frames, details, warns + w2, source_id=cid, rules=conn["rules"])
        _set(cid, state="ready", tables=len(src.tables), loaded_at=time.time(),
             message="; ".join(src.warnings[:3]))
    except Exception as e:  # noqa: BLE001
        log.warning("load %s failed: %s", cid, traceback.format_exc())
        _set(cid, state="error", message=str(e)[:400])
    return STATUS[cid]


def build_multi(conn: dict) -> dict:
    """A multi-DB connection = its member connections + 'combined' tables that stack same-named tables."""
    cid = conn["id"]
    members = [store.get_connection(m, with_config=True) for m in conn["members"]]
    members = [m for m in members if m]
    for m in members:
        if m["id"] not in catalog.sources:
            load_connection(m)
    by_name: dict[str, list] = {}
    for m in members:
        src = catalog.sources.get(m["id"])
        if not src:
            continue
        label = m["name"].split("—")[-1].strip() if "—" in m["name"] else m["name"]
        for tname in src.tables:
            t = catalog.get(tname)
            short = tname.split(".")[-1].split(" / ")[-1].lower()
            by_name.setdefault(short, []).append((label, t))
    frames = []
    if (conn.get("rules") or {}).get("combine", True):
        for short, parts in by_name.items():
            if len(parts) < 2:
                continue
            cols = [list(t.df.columns) for _, t in parts]
            common = [c for c in cols[0] if all(c in cc for cc in cols[1:])]
            # stack when the tables share most of their columns (extra calculated fields are fine)
            if len(common) >= 2 and all(len(common) >= 0.6 * len(cc) for cc in cols):
                stacked = pd.concat([t.df[common].assign(source_database=name) for name, t in parts], ignore_index=True)
                frames.append((f"{short} (all sources)", stacked, conn["name"], "combined"))
    src = catalog.add_source(conn["name"], "multi", frames, {"members": [m["name"] for m in members]}, [],
                             source_id=cid, rules=conn.get("rules"))
    _set(cid, state="ready", tables=len(src.tables), loaded_at=time.time(),
         message=f"{len(members)} sources" + (f", {len(frames)} combined table(s)" if frames else ""))
    return STATUS[cid]


def unload(cid: str):
    catalog.remove_source(cid)
    STATUS.pop(cid, None)


def scope_ids(selected: list[str] | None = None) -> set[str]:
    from . import auth
    conns = store.list_connections()
    allowed = auth.allowed_connections()
    if allowed is not None:            # users limited to selected connections never see the others
        conns = [c for c in conns if c["id"] in allowed]
    by_id = {c["id"]: c for c in conns}
    chosen = [by_id[i] for i in (selected or []) if i in by_id] or [c for c in conns if c["use_for_chat"]]
    ids: set[str] = set()
    for c in chosen:
        ids.add(c["id"])
        if c["kind"] == "multi":
            ids.update(c["members"])
    return ids


def scoped(selected: list[str] | None = None) -> ScopedCatalog:
    return ScopedCatalog(catalog, scope_ids(selected))


def seed_demo():
    """First run: register the demo retail database as a normal saved connection."""
    if store.list_connections() or os.environ.get("IE_LOAD_DEMO", "1") != "1":
        return
    from .demo_data import build_demo_db
    path = build_demo_db(os.path.join(store.DATA_DIR, "demo_retail.db"))
    cid = store.new_id("c_")
    with open(path, "rb") as f:
        store.save_blob(cid, "demo_retail.db", f.read())
    store.save_connection({"id": cid, "name": "Demo Retail DB", "type": "sqlite", "config": {},
                           "objects": [{"name": n, "kind": "table"} for n in ("orders", "marketing_spend", "regional_targets")],
                           "rules": {"synonyms": [{"term": "revenue", "column": "sales"}, {"term": "money", "column": "profit"}],
                                     "directions": [{"column": "discount", "direction": "lower"}],
                                     "notes": "Demo data: orders Jan 2023 – Nov 2025."},
                           "use_for_chat": True, "created_by": "system"})


def seed_salesforce_from_env():
    """If SF_* settings exist in the environment/.env, register (once) a Salesforce connection that signs in with them.
    Secrets stay in the environment — the saved connection only says 'use server .env settings'."""
    from . import salesforce
    if not salesforce.env_configured() or os.environ.get("SF_AUTO_CONNECT", "1") == "0":
        return None
    if any(c["created_by"] == "env:salesforce" for c in store.list_connections()):
        return None
    try:
        cfg = {"auth_mode": "Use server .env settings"}
        objs, info = salesforce.list_objects(cfg)
        names = salesforce.default_objects(cfg)
        by = {o["name"]: o for o in objs}
        conn = store.save_connection({"name": f"Salesforce — {info.get('org_name') or info['instance']}", "type": "salesforce", "config": cfg,
                                      "objects": [{k: by[n][k] for k in ("name", "kind", "detail")} for n in names],
                                      "rules": {}, "use_for_chat": True, "created_by": "env:salesforce"})
        log.info("Salesforce auto-connected from .env: %s (%d objects)", conn["name"], len(names))
        return conn
    except Exception as e:  # noqa: BLE001
        log.warning("Salesforce auto-connect from .env failed: %s", e)
        return None


def load_all_background():
    def run():
        seed_salesforce_from_env()
        conns = store.list_connections(with_config=True)
        for c in sorted(conns, key=lambda c: c["kind"] == "multi"):   # members before multi connections
            if c["id"] not in catalog.sources:
                load_connection(c)
    for c in store.list_connections():
        _set(c["id"], state="queued")
    threading.Thread(target=run, daemon=True).start()
