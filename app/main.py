"""Data Insights powered by Halsa — FastAPI backend.

Run:  uvicorn app.main:app --reload     then open http://localhost:8000
"""
from __future__ import annotations

import contextvars
import io
import logging
import json
import os
import re
import threading
import time
import traceback

import numpy as np
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import i18n, agent, auth, connmgr, llm, oauth_connect, scheduler, sources, spaces, store, unified
from .analytics import predict, pulse
from .analytics.common import Result, apply_filters, chart_caption, period_label, polarity_of
from .analytics.engine import run
from .catalog import catalog
from .nlu.intent_model import INTENTS, model
from .nlu.parser import parse
from .suggest import suggestions_for

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("insight-engine")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC = os.path.join(ROOT, "static")

app = FastAPI(title="Data Insights powered by Halsa", version="4.0")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
from fastapi.middleware.gzip import GZipMiddleware  # noqa: E402
app.add_middleware(GZipMiddleware, minimum_size=1200, compresslevel=5)   # large answers (tables, charts) travel compressed
SESSIONS: dict[str, dict] = {}

INTENT_LABELS = {
    "overview": "Summary & key insights", "aggregate": "Single number (KPI)", "breakdown": "Breakdown by category",
    "top_n": "Top / bottom ranking", "trend": "Trend over time", "compare": "Comparison",
    "distribution": "Distribution", "correlation": "Relationships & drivers", "anomaly": "Anomaly detection",
    "forecast": "Forecast", "show_rows": "Show records", "describe": "Describe table", "list_tables": "List data",
    "help": "Help",
}


def clean(o):
    """Make any nested structure JSON-safe (numpy types, NaN)."""
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if (np.isnan(f) or np.isinf(f)) else f
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def friendly(e: Exception) -> str:
    """Readable connection errors instead of raw driver dumps."""
    msg = str(getattr(e, "orig", None) or e)
    msg = re.sub(r"\(Background on this error at:.*?\)", "", msg)
    if re.match(r"^[\w ]+:\s*\n", msg):            # "Some Error: \n\n\t401001: summary\n\t\tdetail" — keep the detail
        msg = re.sub(r"\s+", " ", msg)
    msg = re.sub(r"^\([\w.]+\)\s*", "", msg).strip()
    low = msg.lower()
    hints = [("password authentication failed", "Wrong username or password."),
             ("access denied", "Wrong username or password, or this user has no access."),
             ("does not exist", None), ("could not translate host name", "Host not found — check the host name."),
             ("name or service not known", "Host not found — check the host name."),
             ("connection refused", "The server refused the connection — check host, port and firewall/allow-list."),
             ("timed out", "Connection timed out — the server may block outside IPs (add Render's outbound IPs to its allow-list)."),
             ("timeout", "Connection timed out — the server may block outside IPs (add Render's outbound IPs to its allow-list).")]
    for k, h in hints:
        if k in low:
            return (h + " " if h else "") + msg.split("\n")[0][:300]
    return msg.split("\n")[0][:400]


def user_of(x_user: str | None) -> str:
    u = auth.current()
    if u:
        return u["email"]
    return (x_user or "anonymous").strip()[:200] or "anonymous"


@app.on_event("startup")
def startup():
    threading.Thread(target=model.load_or_train, daemon=True).start()
    connmgr.seed_demo()
    connmgr.load_all_background()
    scheduler.start(run_question)
    if llm.enabled():
        threading.Thread(target=llm.ping, daemon=True).start()
    threading.Thread(target=warm_up, daemon=True).start()
    auth.announce_setup_code()


def warm_up():
    """Pre-compute the heavy models once the data has loaded, so the agent and Predict page answer in seconds."""
    for _ in range(120):
        with spaces.acting_as(None, spaces.SHARED):
            sc = connmgr.scoped()
        if sc.tables:
            break
        time.sleep(5)
    else:
        return
    t0 = time.time()
    try:
        predict.cached(("fc", 3) + predict.catalog_key(sc), lambda: predict.metric_forecasts(sc, 3))
        t = predict.main_table(sc)
        if t is not None:
            agent.warm(sc, t)
        log.info("warm-up done in %.1fs", time.time() - t0)
    except Exception:  # noqa: BLE001
        log.warning("warm-up failed: %s", traceback.format_exc())


_ASSET = {"key": None, "v": ""}


def _asset_version() -> str:
    """Changes whenever a .js or .css file changes, so browsers never keep a stale copy (even without a restart)."""
    import hashlib
    files = sorted(os.path.join(root, f) for root, _, fs in os.walk(STATIC) for f in fs if f.endswith((".js", ".css")))
    key = tuple((f, os.stat(f).st_mtime_ns, os.stat(f).st_size) for f in files)
    if key != _ASSET["key"]:
        h = hashlib.md5()
        for f in files:
            h.update(open(f, "rb").read())
        _ASSET.update(key=key, v=h.hexdigest()[:10])
    return _ASSET["v"]


def _versioned(name: str) -> HTMLResponse:
    html = open(os.path.join(STATIC, name), encoding="utf-8").read()
    for a in ("style.css", "render.js", "app.js", "connect.js", "spaces.js", "agent.js", "predict.js", "admin.js", "motion.js"):
        html = html.replace(f"/static/{a}\"", f"/static/{a}?v={_asset_version()}\"")
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


# ================================================================== access gate
PUBLIC_API = ("/api/auth/", "/api/health")
EDITOR_WRITES = ("/api/connections", "/api/wizard/", "/api/oauth/", "/api/schedules", "/api/model")
CONN_PATH = re.compile(r"^/api/connections/([^/]+)")


def _who(request) -> str:
    """The e-mail (or name) typed under Your profile. It only tells apart the people who share one browser."""
    from urllib.parse import unquote
    return unquote(request.cookies.get(spaces.WHO_COOKIE) or "")[:320]


def _deny(status: int, msg: str, **extra) -> JSONResponse:
    return JSONResponse({"detail": msg, **extra}, status_code=status)


@app.middleware("http")
async def access_gate(request, call_next):
    """Who is signed in, and may they do this? Open mode (no accounts yet) lets everything through."""
    if request.url.path.startswith("/static/"):
        return await call_next(request)
    user = auth.user_from_token(request.cookies.get(auth.COOKIE)) if auth.enabled() else None
    token = auth.CURRENT.set(user)
    fresh = None
    try:
        path, method = request.url.path, request.method
        # who is this, and in which space are they working?
        if auth.enabled():
            spaces.PERSON.set(None)
        else:
            browser = request.cookies.get(spaces.PROFILE_COOKIE)
            if not spaces.browser_ok(browser):
                browser = fresh = spaces.new_browser()
            spaces.PERSON.set(spaces.profile_id(browser, _who(request)))
            spaces.LABEL.set((request.headers.get("x-user") or _who(request) or "Someone").strip()[:200])
        spaces.SPACE.set(spaces.choose(request.cookies.get(spaces.SPACE_COOKIE)))
        if path.startswith("/api/") and auth.enabled() and not path.startswith(PUBLIC_API):
            public_share = method == "GET" and path.startswith("/api/share/") and auth.get_settings()["public_links"] != "off"
            if not user and not public_share:
                return _deny(401, "Sign in to continue.", auth=True)
            if user:
                if path.startswith("/api/admin/") and user["role"] != "admin":
                    return _deny(403, "Only admins can do this.")
        if path.startswith("/api/") and spaces.current():
            if method != "GET" and path.startswith(EDITOR_WRITES) and not auth.can("editor"):
                return _deny(403, "Your role can view and analyse data but not change connections or schedules. Ask an admin for Editor access.")
            m = CONN_PATH.match(path)
            if m and m.group(1) not in ("multi", "unified") and not spaces.connection(m.group(1)):
                return _deny(403, "You don't have access to this connection.")
            if not path.startswith(PUBLIC_API):
                connmgr.touch(spaces.SHARED)
                connmgr.touch(spaces.current())
        resp = await call_next(request)
        if fresh:
            resp.set_cookie(spaces.PROFILE_COOKIE, fresh, max_age=400 * 86400, httponly=True, samesite="lax", secure=_base(request).startswith("https://"))
        return resp
    finally:
        auth.CURRENT.reset(token)


def _same_origin(request) -> bool:
    """A write must come from this app's own pages: the browser's Origin (or Referer) must match our host."""
    src = request.headers.get("origin") or request.headers.get("referer")
    if not src:
        return True                      # not a browser cross-site request (curl, server-to-server, tests)
    from urllib.parse import urlsplit
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return urlsplit(src).netloc.lower() == host.lower()


@app.middleware("http")
async def protect(request, call_next):
    path = request.url.path
    if request.method not in ("GET", "HEAD", "OPTIONS") and path.startswith("/api/") and not _same_origin(request):
        return _deny(403, "This request came from another website, so it was blocked.")
    resp = await call_next(request)
    h = resp.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "same-origin")         # invite and reset links never leak to other sites
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if not path.startswith(("/s/", "/api/share/")):           # shared insights may be embedded; the app itself may not
        h.setdefault("X-Frame-Options", "SAMEORIGIN")
    if request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https":
        h.setdefault("Strict-Transport-Security", "max-age=31536000")
    if path.startswith("/api/auth/"):
        h["Cache-Control"] = "no-store"
    return resp


@app.middleware("http")
async def revalidate_static(request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable" if request.url.query.startswith("v=") else "no-cache"
    return resp


@app.get("/")
def index():
    return _versioned("index.html")


@app.get("/s/{share_id}")
def share_page(share_id: str):
    return _versioned("share.html")


@app.get("/api/health")
def health():
    return {"ok": True, "tables": len(catalog.tables), "model_ready": model.pipe is not None,
            "store": store.engine.dialect.name, "smtp": scheduler.smtp_configured(), "ai": llm.status()}


# ================================================================== browser sign-in for connectors
def _base(request: Request) -> str:
    """This app's own address as the browser sees it (Render terminates https in front of us)."""
    https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
    return f"{'https' if https else 'http'}://{request.headers.get('host') or request.url.netloc}"


@app.get("/oauth/client.json")
def oauth_client_document(request: Request):
    return JSONResponse(oauth_connect.client_document(_base(request)), headers={"Cache-Control": "public, max-age=300", "Vary": "Host"})


@app.get("/api/oauth/salesforce")
def oauth_salesforce_status(request: Request, domain: str = "login"):
    """Is 'Sign in with Salesforce' ready for this address, and what does the one-time setup need?"""
    out = {"callback_url": f"{_base(request)}/oauth/callback", "can_setup": oauth_connect.may_set_up()}
    try:
        host = oauth_connect.sf_host(domain)
    except ValueError as e:
        return {**out, "ready": False, "error": str(e)}
    app_ = oauth_connect.sf_app(host)
    return {**out, "ready": app_ is not None, "own": bool(app_ and app_.get("own")), "host": host}


class SfAppReq(BaseModel):
    domain: str = "login"
    client_id: str
    client_secret: str = ""


@app.post("/api/oauth/salesforce/app")
def oauth_salesforce_app(r: SfAppReq):
    try:
        host = oauth_connect.sf_host(r.domain)
        oauth_connect.save_sf_app(host, r.client_id, r.client_secret)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    auth.log_event("connector.setup", f"salesforce {host}")
    return {"ok": True}


class OAuthStart(BaseModel):
    domain: str | None = None
    popup: bool = True


@app.post("/api/oauth/{provider}/start")
def oauth_start(provider: str, r: OAuthStart, request: Request):
    base = _base(request)
    try:
        url, cookie = oauth_connect.start(provider, base, r.domain, r.popup)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    resp = JSONResponse({"url": url})
    resp.set_cookie(oauth_connect.COOKIE, cookie, max_age=oauth_connect.START_TTL, httponly=True, samesite="lax",
                    secure=base.startswith("https://"), path="/oauth")
    return resp


@app.get("/oauth/callback")
def oauth_callback(request: Request):
    cookie = request.cookies.get(oauth_connect.COOKIE)
    try:
        if not auth.can("editor"):
            raise oauth_connect.SignInError("Sign in to Data Insights as an editor first, then try again.")
        res = oauth_connect.finish(cookie, dict(request.query_params))
        auth.log_event("connector.signed_in", res["provider"])
    except ValueError as e:
        res = {"error": str(e), "popup": (store.decrypt(cookie) if cookie else {}).get("popup", True)}
    except Exception:  # noqa: BLE001
        log.warning("sign-in callback failed: %s", traceback.format_exc())
        res = {"error": "Something went wrong while signing in. Please try again."}
    resp = HTMLResponse(oauth_connect.callback_page(res), headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    resp.delete_cookie(oauth_connect.COOKIE, path="/oauth")
    return resp


# ================================================================== private spaces and shared workspaces
def _space_json() -> dict:
    sp = spaces.current()
    if sp and sp.startswith("w_"):
        w = spaces.need(sp)
        return {"id": sp, "kind": "workspace", "name": w["name"], "role": w["role"]}
    return {"id": "org", "kind": "org", "name": "Team workspace"} if sp == spaces.ORG else {"id": "personal", "kind": "personal", "name": "My private space"}


def _ws_call(fn, *a, **k):
    try:
        return fn(*a, **k)
    except PermissionError as e:
        raise HTTPException(403, str(e)) from e
    except KeyError as e:
        raise HTTPException(404, str(e).strip("'\"")) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _in_space(payload: dict, space: str, request: Request) -> JSONResponse:
    resp = JSONResponse(clean(payload))
    resp.set_cookie(spaces.SPACE_COOKIE, space, max_age=400 * 86400, httponly=True, samesite="lax", secure=_base(request).startswith("https://"))
    return resp


@app.get("/api/workspaces")
def workspace_list():
    return {"current": _space_json(), "accounts": auth.enabled(), "items": spaces.mine()}


class WorkspaceReq(BaseModel):
    name: str
    bring: bool = False          # move what is in my private space into the new workspace


@app.post("/api/workspaces")
def workspace_create(r: WorkspaceReq, request: Request):
    w = _ws_call(spaces.create, r.name)
    if r.bring:
        me = spaces.person()
        for c in store.list_connections(spaces=[me]):
            connmgr.unload(c["id"])                  # loaded again as part of the workspace
        spaces.move(me, w["id"])
    auth.log_event("workspace.created", w["name"])
    return _in_space({"workspace": {"id": w["id"], "name": w["name"]}}, w["id"], request)


class SwitchReq(BaseModel):
    id: str


@app.post("/api/workspaces/switch")
def workspace_switch(r: SwitchReq, request: Request):
    if r.id.startswith("w_"):
        _ws_call(spaces.need, r.id)
    elif r.id not in ("personal", "org"):
        raise HTTPException(404, "Unknown space")
    return _in_space({"ok": True}, r.id, request)


@app.get("/api/workspaces/invite/{token}")
def workspace_invite_info(token: str):
    return {k: v for k, v in _ws_call(spaces.look_up, token).items() if k != "workspace"}


class JoinReq(BaseModel):
    token: str


@app.post("/api/workspaces/join")
def workspace_join(r: JoinReq, request: Request):
    w = _ws_call(spaces.join, r.token)
    auth.log_event("workspace.joined", w["name"])
    return _in_space({"name": w["name"]}, w["workspace"], request)


@app.get("/api/workspaces/{ws}")
def workspace_get(ws: str):
    w = _ws_call(spaces.need, ws)
    return {"id": ws, "name": w["name"], "role": w["role"], "people": spaces.people(ws)}


class MemberReq(BaseModel):
    role: str = "editor"
    user_id: str | None = None


@app.post("/api/workspaces/{ws}/invite")
def workspace_invite(ws: str, r: MemberReq, request: Request):
    return {"url": f"{_base(request)}/?join={_ws_call(spaces.invite, ws, r.role)}", "days": spaces.INVITE_DAYS}


@app.post("/api/workspaces/{ws}/members")
def workspace_add(ws: str, r: MemberReq):
    _ws_call(spaces.add_user, ws, r.user_id or "", r.role)
    return workspace_get(ws)


@app.patch("/api/workspaces/{ws}/members/{key}")
def workspace_role(ws: str, key: str, r: MemberReq):
    _ws_call(spaces.set_role, ws, key, r.role)
    return workspace_get(ws)


@app.delete("/api/workspaces/{ws}/members/{key}")
def workspace_remove(ws: str, key: str):
    _ws_call(spaces.need, ws)
    _ws_call(spaces.remove, ws, key)
    return {"ok": True}


@app.delete("/api/workspaces/{ws}")
def workspace_delete(ws: str):
    _ws_call(spaces.need, ws, owner=True)
    for c in sorted(store.list_connections(spaces=[ws]), key=lambda c: c["kind"] == "single"):
        if store.get_connection(c["id"]):
            _delete_connection(c["id"])
    spaces.erase(ws)
    return {"ok": True}


class ProfileReq(BaseModel):
    email: str = ""


@app.post("/api/profile")
def profile_change(r: ProfileReq, request: Request):
    """Correcting the e-mail under Your profile keeps everything: it moves to the new profile of the same browser."""
    browser = request.cookies.get(spaces.PROFILE_COOKIE)
    if not auth.enabled() and spaces.browser_ok(browser):
        spaces.move(spaces.person(), spaces.profile_id(browser, r.email), spaces.profile_id(browser, r.email))
        for c in store.list_connections(spaces=[spaces.profile_id(browser, r.email)]):
            if c["id"] in catalog.sources:
                connmgr.unload(c["id"])
    return {"ok": True}


# ================================================================== unified sources (tables joined into one)
class UnifiedReq(BaseModel):
    id: str | None = None
    name: str = "Unified source"
    joins: list[dict] = []
    safe: bool = True
    use_for_chat: bool = True
    only: bool = False           # answer from the unified source alone: switch its member tables off for chat


def _my_finder():
    return connmgr.finder({c["id"] for c in spaces.connections()})


@app.get("/api/unified/tables")
def unified_tables():
    """Every loaded table of this space, with the columns that can be matched."""
    out, waiting = [], []
    for c in spaces.connections():
        src = catalog.sources.get(c["id"])
        if c["kind"] == "unified":
            continue
        if not src:
            if connmgr.STATUS.get(c["id"], {}).get("state") != "error":
                waiting.append(c["name"])
            continue
        for n in src.tables:
            t = catalog.table(c["id"], n)
            out.append({"c": c["id"], "t": t.origin, "name": t.name, "connection": c["name"], "type": c["type"], "rows": len(t.df),
                        "columns": [{"name": k, "role": i["role"]} for k, i in t.profile["columns"].items()]})
    return clean({"tables": out, "loading": waiting})


@app.get("/api/unified/suggest")
def unified_suggest():
    pairs = [((c["id"], t.origin), t) for c in spaces.connections() if c["kind"] == "single" and c["id"] in catalog.sources
             for t in (catalog.table(c["id"], n) for n in catalog.sources[c["id"]].tables) if t]
    return clean({"joins": unified.suggest(pairs)})


@app.post("/api/unified/preview")
def unified_preview(r: UnifiedReq):
    try:
        res = unified.build(r.joins, _my_finder(), r.safe)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    df = res["df"]
    head = df.head(8).astype(object).where(df.head(8).notna(), None)
    return clean({"rows": len(df), "columns": list(df.columns), "steps": res["steps"], "notes": res["notes"],
                  "sample": [[v.strftime("%Y-%m-%d") if hasattr(v, "strftime") else v for v in row] for row in head.values.tolist()]})


@app.post("/api/connections/unified")
def save_unified(r: UnifiedReq, x_user: str | None = Header(default=None)):
    mine = {c["id"]: c for c in spaces.connections()}
    if r.id and mine.get(r.id, {}).get("kind") != "unified":
        raise HTTPException(404, "Unknown unified source")
    try:
        joins = unified.check(r.joins)
        used = list(dict.fromkeys(c for c, _ in unified.tables_of(joins)))
        if any(c not in mine or mine[c]["kind"] == "unified" for c in used):
            raise ValueError("Choose tables from connections in this space.")
        unified.build(joins, _my_finder(), r.safe)       # nothing is saved unless it really joins
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    rules = {**(mine[r.id]["rules"] if r.id else {}), "joins": joins, "safe": r.safe}
    c = store.save_connection({"id": r.id, "name": " ".join(r.name.split())[:200] or "Unified source", "type": "unified", "kind": "unified", "members": used,
                               "objects": [], "rules": rules, "use_for_chat": r.use_for_chat, "created_by": user_of(x_user), "space": spaces.current()})
    auth.grant_connection(c["id"])
    st = connmgr.load_connection(store.get_connection(c["id"], with_config=True))
    if r.only and r.use_for_chat and st["state"] == "ready":
        for cid in used:
            spaces.set_use(mine[cid], False)
    auth.log_event("connection.saved", f"{c['id']} unified")
    return clean({"connection": _conn_json(store.get_connection(c["id"])), "status": st})


# ================================================================== data connection wizard
@app.get("/api/source-types")
def source_types():
    return {"types": sources.public_types(include_hidden=True)}


@app.post("/api/wizard/upload")
async def wizard_upload(files: list[UploadFile] = File(...)):
    upload_id = store.new_id("tmp_")
    names = []
    for f in files:
        data = await f.read()
        if len(data) > 60 * 1024 * 1024:
            raise HTTPException(400, f"{f.filename} is larger than 60 MB.")
        store.save_blob(upload_id, f.filename, data)
        names.append(f.filename)
    return {"upload_id": upload_id, "files": names}


class WizardReq(BaseModel):
    type: str
    config: dict = {}
    upload_id: str | None = None
    copy_from: str | None = None        # "Copy from a saved connection"
    connection_id: str | None = None    # editing an existing connection
    objects: list | None = None


def _resolve(r: WizardReq) -> tuple[dict, list]:
    """Merge secrets from the saved connection being copied/edited; collect files."""
    cfg = {k: v for k, v in (r.config or {}).items() if v not in (None, "")}
    if cfg.get("oauth_ref"):
        try:
            oauth_connect.check_ref(cfg["oauth_ref"])
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    for ref in (r.copy_from, r.connection_id):
        if ref:
            saved = spaces.connection(ref, with_config=True)      # only connections this person can use
            if not saved:
                raise HTTPException(403, "You don't have access to this connection.")
            cfg = {**saved["config"], **cfg}
    if str(cfg.get("auth_mode") or "").startswith("Use server") and not auth.enabled():
        raise HTTPException(400, "The server's own Salesforce settings can only be used once an admin has switched on sign-in.")
    files = store.get_blobs(r.upload_id) if r.upload_id else []
    if not files and r.connection_id:
        files = store.get_blobs(r.connection_id)
    if not files and r.copy_from:
        files = store.get_blobs(r.copy_from)
    return cfg, files


@app.post("/api/wizard/test")
def wizard_test(r: WizardReq):
    cfg, files = _resolve(r)
    t0 = time.time()
    try:
        objects, info = sources.list_objects(r.type, cfg, files)
    except Exception as e:  # noqa: BLE001
        log.info("test failed: %s", e)
        raise HTTPException(400, f"Connection failed: {friendly(e)}") from e
    return clean({"ok": True, "objects": objects, "info": info, "ms": int((time.time() - t0) * 1000)})


@app.post("/api/wizard/discover")
def wizard_discover(r: WizardReq):
    cfg, _ = _resolve(r)
    try:
        return {"databases": sources.discover_databases(r.type, cfg)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Could not list databases: {friendly(e)}") from e


@app.post("/api/wizard/columns")
def wizard_columns(r: WizardReq):
    """Columns of the selected objects, for the Rules step dropdowns."""
    cfg, files = _resolve(r)
    try:
        frames, _ = sources.load(r.type, cfg, r.objects or [], files, limit=500)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    from .analytics.profiler import clean_dataframe, profile_table
    out = {}
    for name, df, _, _ in frames:
        df = clean_dataframe(df)
        prof = profile_table(df)
        out[name] = [{"name": c, "role": i["role"]} for c, i in prof["columns"].items()]
    return {"columns": out}


class ConnectionReq(WizardReq):
    id: str | None = None
    name: str
    objects: list = []
    rules: dict = {}
    use_for_chat: bool = True


@app.post("/api/connections")
def save_connection(r: ConnectionReq, x_user: str | None = Header(default=None)):
    if r.type not in sources.SOURCE_TYPES:
        raise HTTPException(400, "Unknown source type")
    if not r.objects:
        raise HTTPException(400, "Select at least one object.")
    if r.type != "tableau" and any(isinstance(o, dict) and {"datasource_id", "view_id"} & set(o.get("ref") or {}) for o in r.objects):
        raise HTTPException(400, "These objects belong to Tableau, not this source. Go back and choose the source again.")
    cfg, files = _resolve(WizardReq(type=r.type, config=r.config, upload_id=r.upload_id, copy_from=r.copy_from,
                                    connection_id=r.id or r.connection_id))
    demo = r.id and spaces.connection(r.id)["space"] == spaces.SHARED
    if demo:                                     # editing the shared demo data gives this space its own copy
        r.copy_from, old, r.id = r.id, r.id, None
    conn = store.save_connection({"id": r.id, "space": spaces.current(), "name": r.name.strip() or sources.SOURCE_TYPES[r.type]["label"],
                                  "type": r.type, "config": cfg, "objects": r.objects, "rules": r.rules,
                                  "use_for_chat": r.use_for_chat, "created_by": user_of(x_user)})
    auth.grant_connection(conn["id"])
    if demo:
        spaces.hide(old)
    auth.log_event("connection.saved", f"{conn['id']} {r.type}")
    if r.upload_id:
        store.move_blobs(r.upload_id, conn["id"])
    elif r.copy_from and not store.get_blobs(conn["id"]):
        for fn, data in store.get_blobs(r.copy_from):
            store.save_blob(conn["id"], fn, data)
    st = connmgr.load_connection(store.get_connection(conn["id"], with_config=True))
    return clean({"connection": _conn_json(store.get_connection(conn["id"])), "status": st})


def _conn_json(c: dict) -> dict:
    st = connmgr.STATUS.get(c["id"], {"state": "not loaded"})
    src = catalog.sources.get(c["id"])
    return {"id": c["id"], "name": c["name"], "type": c["type"], "kind": c["kind"],
            "type_label": "Multi DB" if c["kind"] == "multi" else "Unified source" if c["kind"] == "unified" else sources.SOURCE_TYPES.get(c["type"], {}).get("label", c["type"]),
            "group": sources.SOURCE_TYPES.get(c["type"], {}).get("group", "databases"),
            "objects": c["objects"], "object_count": len(c["members"]) if c["kind"] == "multi" else len(unified.tables_of(c["rules"].get("joins") or [])) if c["kind"] == "unified" else len(c["objects"]),
            "members": c["members"], "rules": c["rules"], "config_public": c["config_public"],
            "use_for_chat": c["use_for_chat"], "created_by": c["created_by"], "created_at": c["created_at"],
            "updated_at": c["updated_at"], "status": st, "tables": list(src.tables) if src else [],
            "warnings": src.warnings if src else []}


@app.get("/api/connections")
def list_connections(search: str = "", type: str = "", date_from: float | None = None, date_to: float | None = None):
    out = []
    for c in spaces.connections():
        if search and search.lower() not in (c["name"] + " " + c["created_by"] + " " + c["type"]).lower():
            continue
        if type and type not in (c["type"], c["kind"]):
            continue
        if date_from and c["created_at"] < date_from:
            continue
        if date_to and c["created_at"] > date_to:
            continue
        out.append(_conn_json(c))
    return clean({"connections": out})


@app.get("/api/connections/{cid}")
def get_connection(cid: str):
    c = spaces.connection(cid)
    if not c:
        raise HTTPException(404, "Unknown connection")
    return clean(_conn_json(c))


class UseReq(BaseModel):
    use_for_chat: bool


@app.patch("/api/connections/{cid}/use")
def set_use(cid: str, r: UseReq):
    c = spaces.connection(cid, with_config=True)
    spaces.set_use(c, r.use_for_chat)
    if r.use_for_chat and cid not in catalog.sources:
        connmgr.load_connection(c)
    return {"ok": True}


@app.post("/api/connections/{cid}/reload")
def reload_connection(cid: str):
    c = spaces.connection(cid, with_config=True)
    if not c:
        raise HTTPException(404, "Unknown connection")
    return clean({"status": connmgr.load_connection(c)})


@app.delete("/api/connections/{cid}")
def delete_connection(cid: str):
    if spaces.connection(cid)["space"] == spaces.SHARED:
        spaces.hide(cid)                         # the demo data disappears for this space only
        return {"ok": True}
    _delete_connection(cid)
    return {"ok": True}


def _delete_connection(cid: str):
    space = store.get_connection(cid)["space"]
    for c in store.list_connections(spaces=[space]):
        if c["kind"] == "multi" and cid in c["members"]:
            members = [m for m in c["members"] if m != cid]
            if len(members) < 2:
                store.delete_connection(c["id"])
                connmgr.unload(c["id"])
            else:
                store.save_connection({**store.get_connection(c["id"], with_config=True), "members": members})
                connmgr.load_connection(store.get_connection(c["id"], with_config=True))
    gone = store.get_connection(cid, with_config=True)
    store.delete_connection(cid)
    connmgr.unload(cid)
    if gone:
        oauth_connect.forget(gone["config"].get("oauth_ref"))
    for c in store.list_connections(with_config=True, spaces=[space]):
        if c["kind"] == "unified" and cid in c["members"]:
            connmgr.load_connection(c)           # shows which table is missing instead of keeping stale rows


class MultiReq(BaseModel):
    name: str
    members: list[str]
    combine: bool = True
    use_for_chat: bool = True


@app.post("/api/connections/multi")
def create_multi(r: MultiReq, x_user: str | None = Header(default=None)):
    seen = {c["id"]: c for c in spaces.connections()}
    members = [m for m in dict.fromkeys(r.members) if m in seen]
    if len(members) < 2:
        raise HTTPException(400, "Select at least 2 connections to combine.")
    if any(seen[m]["kind"] != "single" for m in members):
        raise HTTPException(400, "A Multi DB connection can't include another combined or unified source.")
    c = store.save_connection({"name": r.name or "Multi DB connection", "type": "multi", "kind": "multi", "space": spaces.current(),
                               "members": members, "objects": [], "rules": {"combine": r.combine},
                               "use_for_chat": r.use_for_chat, "created_by": user_of(x_user)})
    auth.grant_connection(c["id"])
    st = connmgr.load_connection(store.get_connection(c["id"], with_config=True))
    return clean({"connection": _conn_json(store.get_connection(c["id"])), "status": st})


@app.get("/api/scope")
def scope():
    visible = spaces.connections()
    conns = [c for c in visible if c["use_for_chat"]]
    sc = connmgr.scoped()
    return {"connections": [{"id": c["id"], "name": c["name"], "type": c["type"], "kind": c["kind"]} for c in conns],
            "tables": len(sc.tables), "all": len(visible), "space": _space_json()}


@app.get("/api/sources")
def sources_json():
    return clean({"sources": connmgr.scoped().to_json()})


@app.get("/api/suggestions")
def suggestions(table: str | None = None, session_id: str | None = None):
    sc = connmgr.scoped()
    t = sc.get(table) if table else (max(sc.tables.values(), key=lambda x: len(x.df)) if sc.tables else None)
    if not t:
        return {"suggestions": ["what data do you have?"]}
    lp = SESSIONS.get(_sess(session_id), {}).get("last_plan")
    return {"table": t.name, "suggestions": suggestions_for(t, lp)}


# ================================================================== ask
class AskReq(BaseModel):
    question: str
    session_id: str = "default"
    table: str | None = None
    force_intent: str | None = None
    scope: list[str] | None = None
    mode: str = "auto"          # auto: engine + AI fallback when unsure · ai: AI chat · deep: AI deep analysis · engine: no AI
    ai_model: str | None = None  # a model picked in the app; empty = the best model for each task


def _me() -> tuple:
    return spaces.person(), spaces.current()


def _sess(session_id: str | None) -> str:
    """Conversation memory belongs to one person in one space, whatever id the browser sends."""
    return f"{spaces.current()}|{spaces.person()}|{session_id or ''}"


def _empty(msg: str, t0: float) -> dict:
    return {"headline": msg, "insights": [], "kpis": [], "charts": [], "table": None, "notes": [], "suggestions": [],
            "elapsed_ms": int((time.time() - t0) * 1000)}


def _needs_ai_fallback(plan, question: str) -> bool:
    return plan.confidence < 0.30 or (plan.intent == "help" and len(question.split()) > 4)


def run_question(question: str, table_hint: str | None = None, scope_sel: list | None = None,
                 session_id: str | None = None, force_intent: str | None = None, mode: str = "auto",
                 ai_model: str | None = None) -> dict:
    t0 = time.time()
    if model.pipe is None:
        model.load_or_train()
    sc = connmgr.scoped(scope_sel)
    if not sc.tables:
        loading = [c for c in spaces.connections() if connmgr.STATUS.get(c["id"], {"state": "queued"}).get("state") in ("loading", "queued")]
        return _empty("Your data is still loading — try again in a few seconds." if loading else
                      "No data is selected for chat. Open **Connections** and add a connection or switch on **Use for chat**.", t0)
    if len(SESSIONS) > 3000:
        for k in list(SESSIONS)[:500]:
            SESSIONS.pop(k, None)
    sess = SESSIONS.setdefault(_sess(session_id), {}) if session_id else {}
    history = list(sess.get("history", []))
    if session_id:
        sess["history"] = (history + [question])[-6:]
    use_ai = llm.enabled() and mode != "engine" and not force_intent

    if use_ai and mode in ("ai", "deep"):
        out = _ai_chat_answer(question, sc, table_hint, scope_sel, history, t0, ai_model, deep=mode == "deep")
        if out:
            return out

    ctx = {"last_plan": sess.get("last_plan"), "pinned_table": table_hint if table_hint in sc.tables else None}
    plan = parse(question, sc, ctx, force_intent=force_intent if force_intent in INTENTS else None)
    ai_note = None
    if use_ai and mode == "auto" and _needs_ai_fallback(plan, question):
        try:
            r = llm.route(question, sc, history)
        except llm.AIError as e:
            log.warning("AI fallback unavailable: %s", e)
            r = None
        if r and r["action"] == "chat":
            out = _ai_chat_answer(question, sc, table_hint, scope_sel, history, t0, ai_model)
            if out:
                return out
        elif r and r["question"].strip().lower() != question.strip().lower():
            plan2 = parse(r["question"], sc, ctx)
            if plan2.confidence >= plan.confidence:
                plan2.question = question
                plan = plan2
                ai_note = f"AI rephrased your question as “{r['question']}”."
    table = sc.get(plan.table) if plan.table else None
    try:
        result = run(plan, table, sc)
    except Exception as e:  # noqa: BLE001
        log.error("analysis failed: %s", traceback.format_exc())
        result = Result(headline=f"I understood the question but the analysis failed: {e}",
                        notes=["Try rephrasing, or pick a specific table in the sidebar."])
    if session_id is not None and plan.intent not in ("help", "list_tables"):
        sess["last_plan"] = plan
    out = result.to_json()
    out["notes"] = ([ai_note] if ai_note else []) + plan.notes + out["notes"]
    interp = plan.to_json()
    interp["intent_label"] = INTENT_LABELS.get(plan.intent, plan.intent)
    interp["alternatives"] = [{"intent": i, "label": INTENT_LABELS.get(i, i), "p": p} for i, p in plan.alternatives]
    if ai_note:
        interp["ai_rewrite"] = True
    if table is not None:
        interp["source"] = catalog.sources.get(table.source_id).name if table.source_id in catalog.sources else None
    out["interpretation"] = interp
    # every chart gets a written reading of it, coloured by whether the change is good for this measure
    pol = polarity_of((plan.measures or [None])[0], table)
    out["higher_is_better"] = pol > 0
    for ch in out.get("charts") or []:
        if not ch.get("caption"):
            try:
                ch["caption"] = chart_caption(ch, pol)
            except Exception:  # noqa: BLE001
                ch["caption"] = ""
    try:
        p = pulse_for_answer(plan, table, question)
        if p:
            out["pulse"] = {k: p[k] for k in ("metric", "value_fmt", "delta_fmt", "pct_fmt", "sentiment", "period_label",
                                              "compare_label", "spark", "summary", "cards", "grain_name")}
    except Exception:  # noqa: BLE001
        log.warning("pulse failed: %s", traceback.format_exc())
    out["suggestions"] = suggestions_for(table, plan) if table else []
    out["elapsed_ms"] = int((time.time() - t0) * 1000)
    return clean(out)


def _ai_chat_answer(question: str, sc, table_hint, scope_sel, history: list, t0: float,
                    ai_model: str | None = None, deep: bool = False) -> dict | None:
    """Open-ended answer from the AI model. Numbers come from the engine through the run_analysis tool."""
    def tool(q: str) -> dict:
        return run_question(q, table_hint, scope_sel, session_id=None, mode="engine")
    try:
        r = llm.ai_chat(question, sc, tool, history, model=llm.allowed_model(ai_model), deep=deep)
    except llm.AIError as e:
        log.warning("AI chat unavailable: %s", e)
        return None
    analyses = r["analyses"]
    out = _empty("", t0)
    out["ai_answer"] = r["answer"] or "I couldn't produce an answer. Try rephrasing the question."
    out["ai_analyses"] = [{"question": q, "headline": res.get("headline", "")} for q, res in analyses]
    visual = next((res for _, res in reversed(analyses) if res.get("charts") or res.get("table")), None)
    if visual:
        out["charts"] = (visual.get("charts") or [])[:2]
        out["table"] = visual.get("table")
        out["kpis"] = (visual.get("kpis") or [])[:4]
        out["interpretation"] = None
    out["suggestions"] = [q for q, _ in analyses][:3] or (visual or {}).get("suggestions", [])[:3]
    out["ai"] = {"model": r.get("model") or llm.model_name(), "mode": "deep" if deep else "chat"}
    out["elapsed_ms"] = int((time.time() - t0) * 1000)
    return clean(out)


@app.post("/api/ask")
def ask(r: AskReq):
    q = r.question.strip()
    if not q:
        raise HTTPException(400, "Empty question")
    mode = r.mode if r.mode in ("auto", "ai", "deep", "engine") else "auto"
    return run_question(q, r.table, r.scope, r.session_id, r.force_intent, mode, r.ai_model)


# ================================================================== AI layer (Claude)
@app.get("/api/ai/status")
def ai_status(check: bool = False):
    return llm.ping() if check else llm.status()


@app.get("/api/ai/models")
def ai_models(refresh: bool = False):
    """Models the AI provider offers (with tool-calling / reasoning / vision flags) and which one each task uses."""
    if not llm.enabled():
        return {"enabled": False, "models": [], "tasks": {}}
    return {"enabled": True, "provider": llm.provider(), "models": llm.list_models(refresh),
            "tasks": {t: llm.task_model(t) for t in llm.TASKS}, "fallbacks": llm.fallbacks()}


class SummaryReq(BaseModel):
    question: str
    result: dict
    ai_model: str | None = None


@app.post("/api/ai/summary")
def ai_summary(r: SummaryReq):
    if not llm.enabled():
        raise HTTPException(400, "AI is not configured. Set ANTHROPIC_API_KEY.")
    try:
        return llm.business_insight(r.question, r.result, model=llm.allowed_model(r.ai_model))
    except llm.AIError as e:
        # 503 = the AI account is unusable right now (bad key / no credits): the app stops asking until it's fixed
        raise HTTPException(503 if e.status in llm.ACCOUNT_ERRORS else 502, str(e)) from e


class TranslateReq(BaseModel):
    texts: list[str]
    lang: str
    ai_model: str | None = None


@app.post("/api/translate")
def translate_texts(r: TranslateReq):
    """Insight text in Bengali or Hindi.

    The built-in translator (app/i18n.py) covers every sentence the analysis engine writes and needs no AI. Text it has
    no pattern for, mostly what Claude itself wrote, goes to Claude when Claude is configured and otherwise stays in
    English. Every translation, from either source, must keep each figure and good/bad colour unchanged."""
    if r.lang not in i18n.LANGS:
        raise HTTPException(400, "Choose Bengali (bn) or Hindi (hi).")
    texts = [str(t)[:2000] for t in r.texts[:200]]
    if sum(len(t) for t in texts) > 60000:
        raise HTTPException(413, "Too much text to translate at once.")
    built, _ = i18n.translate(texts, r.lang)
    out = [b if b is not None and llm._faithful(t, b) else None for t, b in zip(texts, built)]
    left = [i for i, t in enumerate(out) if t is None and texts[i].strip()]
    used_ai = None
    if left and llm.enabled():
        try:
            ai = llm.translate([texts[i] for i in left], r.lang, model=llm.allowed_model(r.ai_model))
            for i, t in zip(left, ai["texts"]):
                if t != texts[i]:
                    out[i] = t
            used_ai = ai.get("model")
        except llm.AIError as e:                       # Claude unavailable: those sentences simply stay in English
            log.warning("translation by Claude failed: %s", e)
    kept = sum(1 for i, t in enumerate(out) if t is None and texts[i].strip())
    return {"texts": [t if t is not None else texts[i] for i, t in enumerate(out)], "lang": r.lang,
            "kept_english": kept, "built_in": len(texts) - len(left), "ai_model": used_ai}


# ================================================================== streaming (Server-Sent Events)
def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(clean(data), default=str)}\n\n"


def _stream(work, on_event=None):
    """Runs `work()` in a worker thread with llm.EMIT set; yields SSE chunks as events arrive, then the result.
    The connection stays open with a heartbeat so proxies don't close it while Claude is thinking."""
    import contextvars
    import queue
    q: queue.Queue = queue.Queue()

    def emit(ev):
        q.put(("ev", ev))

    def run():
        llm.EMIT.set(emit)
        try:
            q.put(("done", work()))
        except HTTPException as e:
            q.put(("error", {"detail": e.detail, "status": e.status_code}))
        except Exception as e:  # noqa: BLE001
            log.warning("stream failed: %s", traceback.format_exc())
            q.put(("error", {"detail": str(e)[:300], "status": 500}))
    ctx = contextvars.copy_context()
    threading.Thread(target=lambda: ctx.run(run), daemon=True).start()

    def gen():
        yield ": stream open\n\n"
        while True:
            try:
                kind, payload = q.get(timeout=10)
            except Exception:  # noqa: BLE001  (queue.Empty)
                yield ": keep-alive\n\n"
                continue
            if kind == "ev":
                out = on_event(payload) if on_event else (payload.get("type"), payload)
                if out:
                    yield _sse(*out)
                continue
            yield _sse(kind, payload)
            return
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _slim_analysis(res: dict) -> dict:
    return {k: res.get(k) for k in ("headline", "kpis", "charts") if res.get(k)} | {"charts": (res.get("charts") or [])[:1]}


@app.post("/api/ask/stream")
def ask_stream(r: AskReq):
    """Same as /api/ask, sent in pieces: Claude's words as they are written, each analysis as soon as it is ready."""
    q = r.question.strip()
    if not q:
        raise HTTPException(400, "Empty question")
    mode = r.mode if r.mode in ("auto", "ai", "deep", "engine") else "auto"

    def on_event(ev):
        if ev["type"] == "text":
            return "token", {"text": ev["text"]}
        if ev["type"] == "step":
            return "step", {"question": ev["question"]}
        if ev["type"] == "analysis":
            return "analysis", {"question": ev["question"], "result": _slim_analysis(ev["result"])}
        return None
    return _stream(lambda: run_question(q, r.table, r.scope, r.session_id, r.force_intent, mode, r.ai_model), on_event)


@app.post("/api/ai/summary/stream")
def ai_summary_stream(r: SummaryReq):
    """The insight panel, sent in pieces: the headline first, then each insight card as it is completed."""
    if not llm.enabled():
        raise HTTPException(400, "AI is not configured. Set ANTHROPIC_API_KEY.")
    last = {"t": 0.0, "sig": None}

    def on_event(ev):
        if ev["type"] != "tool_json":
            return None
        now = time.time()
        if now - last["t"] < 0.15:
            return None
        d = llm.partial_json(ev["partial"])
        if not d:
            return None
        shaped = llm._normalise_insight(d)
        sig = (shaped["summary"][:400], len(shaped["insights"]), tuple(len(x.get("detail", "")) for x in shaped["insights"]),
               len(shaped["recommendations"]), len(shaped["risks"]))
        if sig == last["sig"]:
            return None
        last.update(t=now, sig=sig)
        return "partial", shaped

    def work():
        try:
            return llm.business_insight(r.question, r.result, model=llm.allowed_model(r.ai_model))
        except llm.AIError as e:
            raise HTTPException(503 if e.status in llm.ACCOUNT_ERRORS else 502, str(e)) from e
    return _stream(work, on_event)


# ================================================================== Insights Agent
class AgentReq(BaseModel):
    question: str = ""
    scope: list[str] | None = None
    ai_model: str | None = None


@app.post("/api/agent/run")
def agent_run(r: AgentReq):
    sc = connmgr.scoped(r.scope)
    if not sc.tables:
        raise HTTPException(400, "No data is selected. Add a connection and switch on Use for chat.")

    ctx = contextvars.copy_context()             # the agent works in its own threads: it keeps this person's access

    def tool(q: str) -> dict:
        return ctx.copy().run(run_question, q, None, r.scope, None, None, "engine")
    jid = agent.start(sc, tool, r.question.strip()[:500], llm.allowed_model(r.ai_model), _me())
    return {"job_id": jid, "ai": agent.JOBS[jid]["ai"]}


@app.get("/api/agent/jobs/{jid}")
def agent_job(jid: str):
    j = agent.get(jid, _me())
    if not j:
        raise HTTPException(404, "Unknown or expired agent run.")
    return clean({k: v for k, v in j.items() if k not in ("started", "owner")} | {"elapsed_s": round(time.time() - j["started"], 1)})


# ================================================================== predictions & business insights
def _ptable(table: str | None):
    sc = connmgr.scoped()
    t = sc.get(table) if table else predict.main_table(sc)
    if t is None:
        raise HTTPException(400, "No data is selected. Add a connection and switch on Use for chat.")
    return sc, t


PENDING_MSG = "Still computing on the server (it has a small CPU). This section refreshes itself in a few seconds."


def _safe(fn):
    try:
        return clean(fn())
    except predict.Pending:
        return {"error": PENDING_MSG, "pending": True}
    except Exception as e:  # noqa: BLE001
        log.warning("prediction failed: %s", traceback.format_exc())
        return {"error": f"Couldn't compute this: {e}"[:300]}


@app.get("/api/predict/tables")
def predict_tables():
    sc = connmgr.scoped()
    main = predict.main_table(sc)
    return {"main": main.name if main else None,
            "tables": [t.name for t in sc.tables.values() if t.profile.get("measures")]}


@app.get("/api/predict/forecasts")
def predict_forecasts(periods: int = 3):
    sc = connmgr.scoped()
    key = ("fc", periods) + predict.catalog_key(sc)
    return {"forecasts": _safe(lambda: predict.cached(key, lambda: predict.metric_forecasts(sc, max(1, min(periods, 12))), timeout=40))}


@app.get("/api/predict/customers")
def predict_customers(table: str | None = None):
    _, t = _ptable(table)
    return _safe(lambda: predict.cached_call("predict_customers", t, lambda: predict.customer_outlook(t), timeout=40))


@app.get("/api/predict/growth")
def predict_growth(table: str | None = None):
    _, t = _ptable(table)
    return _safe(lambda: predict.cached_call("growth_breakdown", t, lambda: predict.growth_breakdown(t), timeout=40))


@app.get("/api/predict/leaks")
def predict_leaks(table: str | None = None):
    _, t = _ptable(table)
    return _safe(lambda: predict.cached_call("profit_leaks", t, lambda: predict.profit_leaks(t), timeout=40))


@app.get("/api/predict/whatif")
def predict_whatif_options(table: str | None = None):
    _, t = _ptable(table)
    return clean(predict.whatif_options(t))


class WhatIfReq(BaseModel):
    table: str | None = None
    target: str | None = None
    lever: str
    change: float


@app.post("/api/predict/whatif")
def predict_whatif(r: WhatIfReq):
    _, t = _ptable(r.table)
    ch = max(-90.0, min(r.change, 200.0))
    return _safe(lambda: predict.cached_call("what_if", t, lambda: predict.what_if(t, r.target, r.lever, ch), timeout=40,
                                             target=r.target, lever=r.lever, change=ch))


# ================================================================== pulse-style metrics
PULSE_INTENTS = {"aggregate", "trend", "overview", "breakdown", "top_n"}


def _metric_followups(m: pulse.Metric) -> list[str]:
    meas = (m.measure or "records").replace("_", " ")
    out = [f"what drives {meas}?" if m.measure else f"number of records by {m.dims[0]}" if m.dims else "summarize"]
    if m.dims:
        out.append(f"{meas} by {m.dims[0].replace('_', ' ')}")
    out += [f"forecast {meas} for next 6 months", f"any anomalies in {meas}?"]
    if len(m.dims) > 1:
        out.append(f"top 5 {m.dims[1].replace('_', ' ')} by {meas}")
    return out


@app.get("/api/metrics")
def metrics(grain: str | None = None, compare: str = "prev"):
    sc = connmgr.scoped()
    out = []
    for m in pulse.define_metrics(sc):
        t = sc.get(m.table)
        try:
            a = pulse.analyze(t.df, m, grain, compare)
        except Exception:  # noqa: BLE001
            log.warning("metric %s failed: %s", m.id, traceback.format_exc())
            continue
        if not a:
            continue
        out.append({k: a[k] for k in ("metric", "value_fmt", "delta_fmt", "pct_fmt", "sentiment", "period_label",
                                      "compare_label", "spark", "headline", "grain", "allowed_grains", "complete", "pct")}
                   | {"top_insight": next((c for c in a["cards"] if c["type"] != "pop"), None),
                      "story": next((c["text"] for c in a["cards"] if c["type"] == "pop"), a.get("headline", ""))})
    return clean({"metrics": out})


@app.get("/api/metrics/{metric_id}")
def metric_detail(metric_id: str, grain: str | None = None, compare: str = "prev"):
    sc = connmgr.scoped()
    m = next((x for x in pulse.define_metrics(sc) if x.id == metric_id), None)
    if not m:
        raise HTTPException(404, "Unknown metric")
    t = sc.get(m.table)
    a = pulse.analyze(t.df, m, grain, compare)
    s = pulse._series(t.df.dropna(subset=[m.date_col]), m, a["grain"])
    a["history"] = {"type": "line", "title": f"{m.name} by {a['grain_name']}",
                    "labels": [period_label(i, a["grain"]) for i in s.index],
                    "series": [{"name": m.name, "data": [None if v != v else float(v) for v in s.values]}],
                    "format": "percent" if (m.measure and pulse.is_pct_col(m.measure, t.df[m.measure])) else "number"}
    a["followups"] = _metric_followups(m)
    return clean(a)


def pulse_for_answer(plan, table, question: str) -> dict | None:
    if plan.intent not in PULSE_INTENTS or plan.group or not table or not table.profile["dates"]:
        return None
    prof = table.profile
    measure = plan.measures[0] if plan.measures else (None if plan.agg == "count" else prof["primary_measure"])
    m = pulse.make_metric(table, measure, plan.agg if plan.measures else None, plan.date_col, plan.dimensions)
    if not m:
        return None
    df, _ = apply_filters(table.df, plan, prof)
    if df[m.date_col].notna().sum() < 3:
        return None
    compare = "yoy" if re.search(r"\b(yoy|year over year|same period|vs last year|than last year)\b", question, re.I) else "prev"
    a = pulse.analyze(df, m, plan.grain, compare, dims_priority=plan.dimensions)
    return a or None


# ================================================================== library
class LibraryReq(BaseModel):
    question: str
    title: str | None = None
    table: str | None = None
    result: dict


@app.post("/api/library")
def library_add(r: LibraryReq, x_user: str | None = Header(default=None)):
    rid = store.add_library(r.title or r.question, r.question, r.table, [], r.result, user_of(x_user), spaces.current())
    return {"id": rid}


def _mine(item: dict) -> bool:
    """Library items of the current space. In the admin's workspace each person sees their own."""
    if item.get("space") != spaces.current():
        return False
    u = auth.current()
    if not u or spaces.current() != spaces.ORG:
        return True
    owner = item.get("created_by") or ""
    return owner == u["email"] or "@" not in owner or u["role"] == "admin" and not auth.get_by_email(owner)


@app.get("/api/library")
def library_list():
    return clean({"items": [i for i in store.list_library(spaces.current()) if _mine(i)]})


@app.get("/api/library/{rid}")
def library_get(rid: str):
    it = store.get_library(rid)
    if not it or not _mine(it):
        raise HTTPException(404, "Not found")
    return clean(it)


@app.post("/api/library/{rid}/refresh")
def library_refresh(rid: str):
    it = store.get_library(rid)
    if not it or not _mine(it):
        raise HTTPException(404, "Not found")
    res = run_question(it["question"], it["table_name"])
    store.update_library_result(rid, res)
    return clean({**it, "result": res})


@app.delete("/api/library/{rid}")
def library_delete(rid: str):
    it = store.get_library(rid)
    if not it or not _mine(it):
        raise HTTPException(404, "Not found")
    store.delete_library(rid)
    return {"ok": True}


# ================================================================== schedules
class ScheduleReq(BaseModel):
    question: str
    title: str | None = None
    table: str | None = None
    freq: str = "daily"           # hourly | daily | weekly | monthly
    hour: int = 9
    minute: int = 0
    weekday: int = 0
    monthday: int = 1
    tz: str = "Asia/Kolkata"
    recipients: list[str] = []


@app.post("/api/schedules")
def schedule_add(r: ScheduleReq, x_user: str | None = Header(default=None)):
    if r.freq not in ("hourly", "daily", "weekly", "monthly"):
        raise HTTPException(400, "Frequency must be hourly, daily, weekly or monthly")
    s = r.model_dump()
    s["table_name"] = s.pop("table")
    s["title"] = r.title or r.question
    nxt = scheduler.next_run(s)
    rid = store.add_schedule(**s, active=True, created_by=user_of(x_user), next_run=nxt, space=spaces.current(), owner=spaces.person())
    return {"id": rid, "next_run": nxt, "email_enabled": scheduler.smtp_configured()}


def _my_schedule(rid: str) -> dict:
    s = store.get_schedule(rid)
    if not s or not _schedule_visible(s):
        raise HTTPException(404, "Not found")
    return s


def _schedule_visible(s: dict) -> bool:
    """Schedules of the current space; in the admin's workspace, people with limited data see only their own."""
    if s.get("space") != spaces.current():
        return False
    return spaces.current() != spaces.ORG or auth.allowed_connections() is None or s.get("owner") == spaces.person()


@app.get("/api/schedules")
def schedule_list():
    return clean({"items": [s for s in store.list_schedules(spaces.current()) if _schedule_visible(s)], "email_enabled": scheduler.smtp_configured()})


@app.get("/api/schedules/{rid}")
def schedule_get(rid: str):
    return clean(_my_schedule(rid))


class ActiveReq(BaseModel):
    active: bool


@app.patch("/api/schedules/{rid}")
def schedule_toggle(rid: str, r: ActiveReq):
    s = _my_schedule(rid)
    store.update_schedule(rid, active=r.active, **({"next_run": scheduler.next_run(s)} if r.active else {}))
    return {"ok": True}


@app.post("/api/schedules/{rid}/run")
def schedule_run(rid: str):
    _my_schedule(rid)
    return scheduler.run_schedule(rid, run_question)


@app.delete("/api/schedules/{rid}")
def schedule_delete(rid: str):
    _my_schedule(rid)
    store.delete_schedule(rid)
    return {"ok": True}


# ================================================================== share, export, rating
class ShareReq(BaseModel):
    question: str
    title: str | None = None
    result: dict


@app.post("/api/share")
def share_add(r: ShareReq, x_user: str | None = Header(default=None)):
    if not auth.can_public_link():
        raise HTTPException(403, "Public links are turned off for your role. Share it with people in the workspace instead.")
    sid = store.add_share(r.title or r.question, r.question, r.result, user_of(x_user))
    auth.log_event("share.link", r.title or r.question)
    return {"id": sid, "path": f"/s/{sid}"}


class SharePeopleReq(BaseModel):
    to: list[str]
    title: str = ""
    question: str = ""
    result: dict
    message: str = ""


@app.post("/api/share/people")
def share_people(r: SharePeopleReq):
    if not auth.enabled():
        raise HTTPException(400, "Sharing with people needs accounts. An admin can set them up under Admin.")
    if not auth.can_share_people():
        raise HTTPException(403, "Your admin has turned off sharing for viewers.")
    valid = {u["id"] for u in auth.list_users() if u["status"] in ("active", "invited")}
    to = [i for i in r.to if i in valid]
    if not to:
        raise HTTPException(400, "Pick at least one person.")
    n = auth.share_with(to, r.title or r.question, r.question, r.result, r.message)
    auth.log_event("share.people", f"{r.title or r.question} → {n} people")
    return {"shared": n}


@app.get("/api/inbox")
def inbox_list():
    items = auth.my_inbox()
    return clean({"items": items, "unread": sum(1 for i in items if not i["read_at"])})


@app.get("/api/inbox/{iid}")
def inbox_get(iid: str):
    it = auth.inbox_item(iid)
    if not it:
        raise HTTPException(404, "Not found")
    auth.mark_read(iid)
    return clean(it)


@app.delete("/api/inbox/{iid}")
def inbox_delete(iid: str):
    auth.delete_inbox(iid)
    return {"ok": True}


@app.get("/api/users/directory")
def directory():
    me = auth.current()
    return {"users": [{"id": u["id"], "name": u["name"], "email": u["email"], "role": u["role"], "invited": u["status"] == "invited"}
                      for u in auth.list_users() if u["status"] in ("active", "invited") and (not me or u["id"] != me["id"])]}


# ================================================================== accounts
class LoginReq(BaseModel):
    email: str
    password: str


class SetupReq(BaseModel):
    code: str
    email: str
    name: str = ""


class SetupCodeReq(BaseModel):
    email: str
    name: str = ""


class AcceptReq(BaseModel):
    token: str
    password: str
    name: str = ""


class PasswordReq(BaseModel):
    current: str
    new: str


def _with_session(payload: dict, uid: str, request: Request) -> JSONResponse:
    resp = JSONResponse(payload)
    resp.set_cookie(auth.COOKIE, auth.new_session(uid), max_age=auth.SESSION_DAYS * 86400, httponly=True,
                    samesite="lax", secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https")
    return resp


@app.get("/api/auth/me")
def auth_me():
    u = auth.current()
    st = auth.get_settings()
    pend = auth.pending_admin()
    return {"enabled": auth.enabled(), "user": auth.public(u), "setup_needed": not auth.enabled(),
            "pending_admin": {"name": pend["name"], "email": pend["email"]} if pend else None,
            "persistent": auth.persistent(),
            "space": _space_json(),
            "can": {"edit": auth.can("editor"), "admin": bool(u) and u["role"] == "admin",
                    "public_links": auth.can_public_link(), "share_people": auth.enabled() and auth.can_share_people()},
            "settings": st if (u and u["role"] == "admin") else None}


def _ip(request: Request) -> str:
    return request.client.host if request.client else ""


@app.get("/api/auth/setup")
def auth_setup_info():
    """What the setup screen needs to say: where a generated code will go."""
    owners = auth.owner_emails()
    return {"needed": not auth.enabled(), "email_codes": bool(owners) and auth.email_ready(),
            "restricted": bool(owners)}


@app.post("/api/auth/setup/code")
def auth_setup_code(r: SetupCodeReq, request: Request):
    """Step 1: the app generates a one-time setup code and sends it where only the deployment's owner can read it."""
    if auth.enabled():
        raise HTTPException(400, "This workspace already has an admin. Sign in instead.")
    key = f"setupcode|{_ip(request)}"
    if auth.throttled(key, 5, 3600):
        raise HTTPException(429, "Too many setup codes requested. Wait an hour and try again.")
    if auth.owner_emails() and not auth.is_owner_email(r.email):
        auth.note_failure(key)
        raise HTTPException(403, "This workspace can only be set up by its owner's e-mail address (set in IE_ADMIN_EMAILS on the server).")
    try:
        code = auth.new_setup_code(r.email, r.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except PermissionError as e:
        raise HTTPException(429, str(e))
    auth.note_failure(key)                                   # counts towards the hourly limit
    email = auth._norm_email(r.email)
    sent = auth.is_owner_email(email) and _send_mail(
        email, "Your Data Insights setup code",
        f"Your setup code is {code}\n\nEnter it on the Secure this workspace screen to make {r.name or email} the first admin.\n"
        f"It works once and expires in {auth.SETUP_TTL // 60} minutes. If you didn't ask for it, ignore this e-mail.\n")
    if not sent:
        log.warning("SETUP CODE for %s: %s (works once, expires in %d minutes)", email, code, auth.SETUP_TTL // 60)
    auth.log_event("workspace.setup_code", f"for {email}, sent by {'e-mail' if sent else 'server log'}", actor="setup")
    return {"sent_to": "email" if sent else "log", "expires_in": auth.SETUP_TTL}


@app.post("/api/auth/setup")
def auth_setup(r: SetupReq, request: Request):
    """Step 2: a valid setup code names the first admin, who gets a link to create their own password."""
    if auth.enabled():
        raise HTTPException(400, "This workspace already has an admin. Sign in instead.")
    key = f"setup|{_ip(request)}"
    if auth.throttled(key, 10, 900):                        # checked before the code, so guesses are always limited
        raise HTTPException(429, "Too many attempts. Wait 15 minutes.")
    try:
        entry = auth.use_setup_code(r.email, r.code)
    except PermissionError as e:
        auth.note_failure(key)
        raise HTTPException(403, str(e))
    try:
        u, token = auth.start_setup(r.email, r.name or entry.get("name", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    url = _invite_url(request, token)
    sent = _send_invite(u["email"], url, u["name"], first_admin=True)
    auth.log_event("workspace.setup", f"first admin {u['email']} invited", actor="setup")
    return clean({"user": auth.public(u), "invite_url": url, "emailed": sent})


@app.post("/api/auth/login")
def auth_login(r: LoginReq, request: Request):
    try:
        u = auth.login(r.email, r.password, request.client.host if request.client else "")
    except PermissionError as e:
        raise HTTPException(401, str(e))
    auth.log_event("signin", "", actor=u["email"])
    return _with_session({"user": auth.public(u)}, u["id"], request)


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    auth.end_session(request.cookies.get(auth.COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE)
    return resp


@app.get("/api/auth/invite/{token}")
def auth_invite(token: str):
    u = auth.user_for_invite(token)
    if not u:
        raise HTTPException(404, "This invite link is invalid or has expired. Ask your admin for a new one.")
    return {"email": u["email"], "name": u["name"], "role": u["role"], "status": u["status"]}


@app.post("/api/auth/accept")
def auth_accept(r: AcceptReq, request: Request):
    who = auth.user_for_invite(r.token)
    bad = auth.password_problem(r.password, who["email"] if who else None)
    if bad:
        raise HTTPException(400, bad)
    try:
        u = auth.accept_invite(r.token, r.password, r.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    # what this person made in this browser before having an account comes along
    browser = request.cookies.get(spaces.PROFILE_COOKIE)
    if who and who["status"] == "invited" and spaces.browser_ok(browser):
        old = spaces.profile_id(browser, _who(request))
        spaces.move(old, spaces.ORG if u.get("invited_by") == "setup" else u["id"], u["id"])
    auth.log_event("workspace.secured" if u.get("invited_by") == "setup" else "invite.accepted", "", actor=u["email"])
    return _with_session({"user": auth.public(u)}, u["id"], request)


@app.post("/api/auth/password")
def auth_password(r: PasswordReq):
    u = auth.current()
    if not u:
        raise HTTPException(401, "Sign in first.")
    key = f"pwchange|{u['id']}"
    if auth.throttled(key, 5, 900):
        raise HTTPException(429, "Too many attempts. Wait 15 minutes and try again.")
    if not auth.check_password(r.current, u.get("password")):
        auth.note_failure(key)
        raise HTTPException(400, "Your current password isn't right.")
    if r.current == r.new:
        raise HTTPException(400, "Choose a password different from your current one.")
    bad = auth.password_problem(r.new, u["email"])
    if bad:
        raise HTTPException(400, bad)
    auth.update_user(u["id"], password=r.new)
    auth.log_event("password.changed")
    return {"ok": True, "signed_out": True}


# ================================================================== admin panel
class InviteReq(BaseModel):
    email: str
    name: str = ""
    role: str = "viewer"
    data_access: str = "all"
    connections: list[str] = []


class UserPatch(BaseModel):
    name: str | None = None
    role: str | None = None
    status: str | None = None
    data_access: str | None = None
    connections: list[str] | None = None


def _invite_url(request: Request, token: str) -> str:
    base = os.environ.get("IE_PUBLIC_URL") or str(request.base_url).rstrip("/")
    if request.headers.get("x-forwarded-proto") == "https":
        base = base.replace("http://", "https://")
    return f"{base.rstrip('/')}/?invite={token}"


def _send_mail(to: str, subject: str, body: str) -> bool:
    if not scheduler.smtp_configured():
        return False
    try:
        import smtplib
        from email.message import EmailMessage
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER", "insights@localhost")
        msg["To"] = to
        msg.set_content(body)
        with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", 587)), timeout=30) as smtp:
            smtp.starttls()
            if os.environ.get("SMTP_USER"):
                smtp.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
            smtp.send_message(msg)
        return True
    except Exception:  # noqa: BLE001
        log.warning("e-mail to %s failed: %s", to, traceback.format_exc())
        return False


def _send_invite(email: str, url: str, name: str, first_admin: bool = False):
    me = auth.current()
    intro = ("You've been made the first admin of Data Insights powered by Halsa." if first_admin else
             f"{me['name'] if me else 'An admin'} invited you to Data Insights powered by Halsa.")
    return _send_mail(email, "You're invited to Data Insights powered by Halsa",
                      f"Hi {name},\n\n{intro}\n"
                      f"Create your password here (the link works once, for {auth.INVITE_DAYS} days):\n{url}\n")


@app.get("/api/admin/users")
def admin_users():
    conns = {c["id"]: c["name"] for c in store.list_connections(spaces=[spaces.ORG, spaces.SHARED])}
    return clean({"users": auth.list_users(), "connections": [{"id": k, "name": v} for k, v in conns.items()],
                  "persistent": auth.persistent(), "email_invites": scheduler.smtp_configured()})


@app.post("/api/admin/users")
def admin_invite(r: InviteReq, request: Request):
    try:
        u, token = auth.create_user(r.email, r.name, r.role, r.data_access, r.connections, invited_by=auth.actor_label())
    except ValueError as e:
        raise HTTPException(400, str(e))
    url = _invite_url(request, token)
    sent = _send_invite(u["email"], url, u["name"])
    auth.log_event("user.invited", f"{u['email']} as {u['role']}")
    return clean({"user": auth.public(u), "invite_url": url, "emailed": sent})


@app.patch("/api/admin/users/{uid}")
def admin_update(uid: str, r: UserPatch):
    me = auth.current()
    vals = {k: v for k, v in r.model_dump().items() if v is not None}
    if vals.get("status") and vals["status"] not in ("active", "disabled"):
        raise HTTPException(400, "Status must be active or disabled.")
    target = auth.get_user(uid)
    if not target:
        raise HTTPException(404, "No such user.")
    if vals.get("status") == "active" and target["status"] == "invited":
        vals.pop("status")                       # an invited user becomes active by accepting the invite
    try:
        u = auth.update_user(uid, **vals)
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.log_event("user.updated", f"{u['email']}: " + ", ".join(f"{k}={'…' if k == 'connections' else v}" for k, v in vals.items()))
    return clean({"user": auth.public(u), "self": bool(me and me["id"] == uid)})


@app.post("/api/admin/users/{uid}/link")
def admin_link(uid: str, request: Request):
    u = auth.get_user(uid)
    if not u:
        raise HTTPException(404, "No such user.")
    token = auth.new_invite(uid)
    url = _invite_url(request, token)
    auth.log_event("user.link", f"{u['email']} ({'invite' if u['status'] == 'invited' else 'password reset'})")
    return {"url": url, "kind": "invite" if u["status"] == "invited" else "reset",
            "emailed": _send_invite(u["email"], url, u["name"])}


@app.delete("/api/admin/users/{uid}")
def admin_delete(uid: str):
    me = auth.current()
    if me and me["id"] == uid:
        raise HTTPException(400, "You can't remove your own account.")
    u = auth.get_user(uid)
    try:
        auth.delete_user(uid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    auth.log_event("user.removed", u["email"] if u else uid)
    return {"ok": True}


class SettingsReq(BaseModel):
    public_links: str | None = None
    viewers_can_share: bool | None = None


@app.put("/api/admin/settings")
def admin_settings(r: SettingsReq):
    vals = {}
    if r.public_links is not None:
        if r.public_links not in ("off", "editors", "everyone"):
            raise HTTPException(400, "public_links must be off, editors or everyone.")
        vals["public_links"] = r.public_links
    if r.viewers_can_share is not None:
        vals["viewers_can_share"] = "1" if r.viewers_can_share else "0"
    auth.set_settings(**vals)
    auth.log_event("settings.changed", ", ".join(f"{k}={v}" for k, v in vals.items()))
    return auth.get_settings()


@app.get("/api/admin/activity")
def admin_activity():
    return clean({"events": auth.recent_audit()})


@app.get("/api/share/{sid}")
def share_get(sid: str):
    s = store.get_share(sid)
    if not s:
        raise HTTPException(404, "This share link doesn't exist (it may have been created before a server reset).")
    return clean(s)


class ExportReq(BaseModel):
    title: str = "insight"
    columns: list[str]
    rows: list[list]


@app.post("/api/export/xlsx")
def export_xlsx(r: ExportReq):
    import pandas as pd
    buf = io.BytesIO()
    df = pd.DataFrame(r.rows, columns=r.columns)
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, index=False, sheet_name="Data")
        ws = xw.sheets["Data"]
        for i, c in enumerate(df.columns, start=1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = min(40, max(10, len(str(c)) + 4))
    buf.seek(0)
    fn = re.sub(r"[^\w\- ]+", "", r.title)[:60].strip() or "insight"
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{fn}.xlsx"'})


class RatingReq(BaseModel):
    question: str
    masked: str
    intent: str
    rating: int


@app.post("/api/rating")
def rating(r: RatingReq, x_user: str | None = Header(default=None)):
    store.add_rating(r.question, r.masked, r.intent, r.rating, user_of(x_user))
    if r.rating > 0 and r.intent in INTENTS:
        # a thumbs-up confirms the interpretation: learn it (in the background)
        threading.Thread(target=model.add_feedback, args=(r.question, r.masked, r.intent), daemon=True).start()
    return {"ok": True}


class FeedbackReq(BaseModel):
    question: str
    masked: str
    intent: str


@app.post("/api/feedback")
def feedback(r: FeedbackReq):
    try:
        meta = model.add_feedback(r.question, r.masked, r.intent)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "model": meta}


@app.get("/api/model")
def model_info():
    if model.pipe is None:
        model.load_or_train()
    return {"model": model.meta, "intents": [{"id": i, "label": INTENT_LABELS[i]} for i in INTENTS]}
