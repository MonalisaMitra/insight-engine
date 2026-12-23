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

from . import sources, spaces, store, unified
from .catalog import ScopedCatalog, catalog

log = logging.getLogger("insight-engine")
STATUS: dict[str, dict] = {}     # connection id -> {state, message, tables, loaded_at}
_SLOTS = threading.Semaphore(int(os.environ.get("IE_LOADERS", 2)))      # loads at the same time, over all users
_space_locks: dict = {}
_guard = threading.Lock()


def _set(cid, **kw):
    if kw.get("state") == "queued" and STATUS.get(cid, {}).get("state") == "ready":
        return                                       # a reload keeps the current data usable while it waits
    STATUS[cid] = {**STATUS.get(cid, {}), **kw}


def _space_lock(space):
    with _guard:
        return _space_locks.setdefault(space, threading.Lock())


def _give_back_memory():
    """Loading needs several times the memory of the finished table; hand it back to the system afterwards."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):         # not Linux
        pass


def load_connection(conn: dict) -> dict:
    """One load per space at a time and two over all users: nobody waits long for somebody else, and memory stays in bounds."""
    _set(conn["id"], state="queued")
    with _space_lock(conn.get("space")), _SLOTS:
        try:
            make_room(conn.get("space"))
            st = _load_connection(conn)
            if st.get("state") == "ready" and conn["kind"] == "single":
                _refresh_dependents(conn["id"])
            return st
        except MemoryFull as e:
            _set(conn["id"], state="error", message=str(e))
            return STATUS[conn["id"]]
        finally:
            _give_back_memory()


# ------------------------------------------------------------------ memory: spaces nobody is using make way
class MemoryFull(RuntimeError):
    pass


LAST_USED: dict[str, float] = {}      # space -> when somebody last worked in it
IDLE = 10 * 60


def _memory_limit() -> int:
    """Bytes this server may use (IE_MEMORY_MB, else the container's limit); 0 = unknown."""
    if os.environ.get("IE_MEMORY_MB"):
        return int(os.environ["IE_MEMORY_MB"]) * 2 ** 20
    for p in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            v = open(p).read().strip()
            if v.isdigit() and int(v) < 2 ** 40:
                return int(v)
        except OSError:
            pass
    return 0


def _memory_used() -> int:
    try:
        return int(open("/proc/self/statm").read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError):
        return 0


def make_room(space: str | None):
    """Before a load: unload spaces idle for ten minutes (they reload when their owner returns). Refuse rather than crash for everyone."""
    limit = _memory_limit()
    if not limit or _memory_used() < 0.7 * limit:
        return
    keep = {space, spaces.SHARED}
    idle = sorted((sp for sp in {x.space for x in catalog.sources.values()} - keep if time.time() - LAST_USED.get(sp, 0) > IDLE),
                  key=lambda sp: LAST_USED.get(sp, 0))
    for sp in idle:
        for cid in [k for k, x in list(catalog.sources.items()) if x.space == sp]:
            unload(cid)
        _give_back_memory()
        log.info("unloaded an idle space to free memory")
        if _memory_used() < 0.7 * limit:
            return
    _give_back_memory()
    if _memory_used() > 0.88 * limit:
        raise MemoryFull("This server's memory is full, so the data was not loaded. Delete connections you no longer need, choose fewer "
                         "objects, or move the app to a larger Render plan.")


# ------------------------------------------------------------------ loading a space when somebody opens it
_checked: dict[str, float] = {}


def _order(c: dict) -> int:
    return {"single": 0, "multi": 1}.get(c["kind"], 2)          # members first, unified sources last


def missing(space: str) -> list[dict]:
    return [c for c in store.list_connections(spaces=[space]) if c["id"] not in catalog.sources
            and STATUS.get(c["id"], {}).get("state") not in ("loading", "queued", "error")]


def touch(space: str | None):
    """Called on every request: notes that the space is in use and loads whatever isn't in memory yet, in the background."""
    if not space:
        return
    now = time.time()
    LAST_USED[space] = now
    if now - _checked.get(space, 0) < 3:
        return
    _checked[space] = now
    if len(_checked) > 5000:
        _checked.clear()
    if missing(space):
        for c in missing(space):
            _set(c["id"], state="queued", message="")
        threading.Thread(target=load_space, args=(space,), daemon=True).start()


def load_space(space: str):
    """Loads everything a space holds that isn't in memory (in the background when somebody opens it, and before a schedule runs)."""
    for c in sorted(store.list_connections(with_config=True, spaces=[space]), key=_order):
        if c["id"] not in catalog.sources and STATUS.get(c["id"], {}).get("state") != "error":
            load_connection(c)


def _refresh_dependents(cid: str):
    """Combined and unified sources built from this connection are rebuilt, so they never show old rows."""
    me = store.get_connection(cid)
    for c in sorted(store.list_connections(with_config=True, spaces=[me["space"]]) if me else [], key=_order):
        if c["kind"] != "single" and cid in c["members"] and (c["id"] in catalog.sources or STATUS.get(c["id"], {}).get("state") == "error"):
            _load_connection(c)


def _load_connection(conn: dict) -> dict:
    """conn must include 'config' (decrypted). Loads (or reloads) it into the catalog."""
    cid = conn["id"]
    _set(cid, state="loading", message="", started=time.time())
    try:
        if conn["kind"] == "multi":
            return build_multi(conn)
        if conn["kind"] == "unified":
            return build_unified(conn)
        files = store.get_blobs(cid)
        frames, warns = sources.load(conn["type"], conn["config"], conn["objects"], files)
        frames, w2 = sources.apply_rules(frames, conn["rules"])
        details = {k: v for k, v in conn.get("config_public", {}).items() if k in ("host", "database", "server_url", "site", "site_url")}
        src = catalog.add_source(conn["name"], conn["type"], frames, details, warns + w2, source_id=cid, rules=conn["rules"], space=conn.get("space") or "")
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
            _load_connection(m)
    by_name: dict[str, list] = {}
    for m in members:
        src = catalog.sources.get(m["id"])
        if not src:
            continue
        label = m["name"].split("—")[-1].strip() if "—" in m["name"] else m["name"]
        for tname in src.tables:
            t = catalog.table(m["id"], tname)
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
                             source_id=cid, rules=conn.get("rules"), space=conn.get("space") or "")
    _set(cid, state="ready", tables=len(src.tables), loaded_at=time.time(),
         message=f"{len(members)} sources" + (f", {len(frames)} combined table(s)" if frames else ""))
    return STATUS[cid]


def finder(connection_ids: set[str]):
    """Looks tables up for a unified source, but only inside the given connections."""
    return lambda ref: catalog.find(*ref) if ref[0] in connection_ids else None


def build_unified(conn: dict) -> dict:
    cid, rules = conn["id"], conn.get("rules") or {}
    here = {c["id"]: c for c in store.list_connections(with_config=True, spaces=[conn["space"], spaces.SHARED])}
    for m in sorted((here[i] for i in conn["members"] if i in here), key=_order):
        if m["id"] not in catalog.sources:
            _load_connection(m)
    gone = [t for c, t in unified.tables_of(rules.get("joins") or []) if c not in here]
    if gone:
        raise ValueError(f"The connection that holds '{gone[0]}' was deleted. Edit this unified source and choose another table.")
    r = unified.build(rules.get("joins"), finder(set(here)), rules.get("safe", True))
    df = r["df"]
    df.attrs["ie_synonyms"] = r["synonyms"]
    merged = {**rules, "directions": [{"column": c, "direction": "lower" if d < 0 else "higher"} for c, d in r["directions"].items()]
              + list(rules.get("directions") or [])}
    src = catalog.add_source(conn["name"], "unified", [(conn["name"], df, conn["name"], "unified")], {"tables": [t for _, t in unified.tables_of(rules["joins"])]},
                             list(r["notes"]), source_id=cid, rules=merged, space=conn["space"])
    _set(cid, state="ready", tables=len(src.tables), loaded_at=time.time(), message=" ".join(r["notes"][:3]))
    return STATUS[cid]


def unload(cid: str):
    catalog.remove_source(cid)
    STATUS.pop(cid, None)


def scope_ids(selected: list[str] | None = None) -> set[str]:
    """Ids of the connections a question may read: only from the current space, and only what this person may use."""
    conns = spaces.connections()
    by_id = {c["id"]: c for c in conns}
    chosen = [by_id[i] for i in (selected or []) if i in by_id] or [c for c in conns if c["use_for_chat"]]
    ids: set[str] = set()
    for c in chosen:
        ids.add(c["id"])
        if c["kind"] == "multi":
            ids.update(m for m in c["members"] if m in by_id)
    return ids


def scoped(selected: list[str] | None = None) -> ScopedCatalog:
    return ScopedCatalog(catalog, scope_ids(selected))


def seed_demo():
    """First run: register the demo retail database as a normal saved connection."""
    if store.list_connections(spaces=[spaces.SHARED]) or os.environ.get("IE_LOAD_DEMO", "1") != "1":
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
                           "use_for_chat": True, "created_by": "system", "space": spaces.SHARED})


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
                                      "rules": {}, "use_for_chat": True, "created_by": "env:salesforce", "space": spaces.ORG})
        log.info("Salesforce auto-connected from .env: %s (%d objects)", conn["name"], len(names))
        return conn
    except Exception as e:  # noqa: BLE001
        log.warning("Salesforce auto-connect from .env failed: %s", e)
        return None


def load_all_background():
    """At start-up only the shared demo data is loaded; each space loads when somebody opens it."""
    threading.Thread(target=seed_salesforce_from_env, daemon=True).start()
    touch(spaces.SHARED)
