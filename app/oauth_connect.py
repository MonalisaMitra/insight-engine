"""Browser sign-in ("Sign in with Tableau / Salesforce") for the connection wizard. No password or token is ever typed here.

Tableau Cloud
  Signs in through Tableau's hosted MCP service (https://mcp.tableau.com), which is open to every Tableau Cloud user.
  This app identifies itself with a public client document (/oauth/client.json), so there is nothing to register.
Salesforce
  OAuth 2.0 web-server flow with PKCE. Salesforce requires an External Client App in the org: its consumer key/secret come
  from SF_OAUTH_CLIENT_ID / SF_OAUTH_CLIENT_SECRET, or are entered once in the wizard and then reused by everyone.

How a sign-in travels: start() returns the provider's address and an encrypted, http-only cookie holding the PKCE verifier and
the state. The provider sends the browser back to /oauth/callback, finish() swaps the code for tokens, and the tokens are kept
encrypted in the app database. The browser only ever learns a random reference ("oauth_ref"), never a token.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import urlencode, urlparse

import httpx
from sqlalchemy import Column, Float, String, Table, Text, delete, insert, select, update

from . import auth, spaces, store

SIGN_IN_TABLEAU = "Sign in with Tableau Cloud"
SIGN_IN_SALESFORCE = "Sign in with Salesforce"
COOKIE = "ie_oauth"
START_TTL = 15 * 60               # a started sign-in must finish within 15 minutes
UNUSED_TTL = 24 * 3600            # sign-ins never saved as a connection are forgotten after a day

TABLEAU_MCP = os.environ.get("TABLEAU_MCP_URL", "https://mcp.tableau.com").rstrip("/")
TABLEAU_AUTH = os.environ.get("TABLEAU_OAUTH_ISSUER", "https://sso.online.tableau.com").rstrip("/")
# Reading only: the wildcard lets the MCP tools be called, the others limit them to reading content and data.
TABLEAU_SCOPES = os.environ.get("TABLEAU_OAUTH_SCOPES", "tableau:mcp:* tableau:content:read tableau:mcp_site_settings:read "
                                "tableau:viz_data_service:read tableau:views:download")

tokens = Table(
    "ie_oauth_tokens", store.md,
    Column("id", String(40), primary_key=True), Column("provider", String(20)), Column("owner", String(320)),
    Column("data_enc", Text), Column("created_at", Float), Column("updated_at", Float),
)
apps = Table(
    "ie_oauth_apps", store.md,
    Column("id", String(255), primary_key=True), Column("data_enc", Text), Column("updated_at", Float),
)
store.md.create_all(store.engine)
_locks: dict[str, threading.Lock] = {}


class SignInError(ValueError):
    pass


def _owner() -> str:
    return spaces.person() or ""


# ------------------------------------------------------------------ stored sign-ins
def _save(provider: str, data: dict) -> str:
    ref, now = store.new_id("o_") + secrets.token_hex(8), time.time()
    with store.engine.begin() as cx:
        cx.execute(insert(tokens).values(id=ref, provider=provider, owner=_owner(), data_enc=store.encrypt(data),
                                         created_at=now, updated_at=now))
    return ref


def _load(ref: str) -> dict | None:
    with store.engine.connect() as cx:
        r = cx.execute(select(tokens).where(tokens.c.id == ref)).first()
    return {"provider": r.provider, "owner": r.owner, "created_at": r.created_at, **store.decrypt(r.data_enc)} if r else None


def _update(ref: str, data: dict):
    keep = {k: v for k, v in data.items() if k not in ("provider", "owner", "created_at")}
    with store.engine.begin() as cx:
        cx.execute(update(tokens).where(tokens.c.id == ref).values(data_enc=store.encrypt(keep), updated_at=time.time()))


def check_ref(ref: str):
    """A sign-in can only be put on a connection by the person who made it."""
    t = _load(ref)
    if not t:
        raise SignInError("That sign-in has expired. Please sign in again.")
    if t["owner"] != _owner():
        raise SignInError("That sign-in belongs to someone else. Please sign in yourself.")


def cleanup():
    """Forget sign-ins that no saved connection uses any more."""
    used = {(c.get("config") or {}).get("oauth_ref") for c in store.list_connections(with_config=True)}
    with store.engine.begin() as cx:
        old = [r.id for r in cx.execute(select(tokens.c.id).where(tokens.c.updated_at < time.time() - UNUSED_TTL)).fetchall()]
        for ref in old:
            if ref not in used:
                cx.execute(delete(tokens).where(tokens.c.id == ref))


def forget(ref: str | None):
    """Called when a connection is deleted: revoke and remove its sign-in unless another connection shares it."""
    if not ref or any((c.get("config") or {}).get("oauth_ref") == ref for c in store.list_connections(with_config=True)):
        return
    t = _load(ref)
    with store.engine.begin() as cx:
        cx.execute(delete(tokens).where(tokens.c.id == ref))
    if t:
        try:
            tok = t.get("refresh_token") or t.get("access_token")
            url = f"{TABLEAU_AUTH}/oauth2/revoke" if t["provider"] == "tableau" else f"https://{t['host']}/services/oauth2/revoke"
            httpx.post(url, data={"token": tok, **({"client_id": t["client_id"]} if t["provider"] == "tableau" else {})}, timeout=10)
        except Exception:  # noqa: BLE001 — removing our copy is what matters
            pass


# ------------------------------------------------------------------ Salesforce app (one-time setup)
def sf_host(domain: str | None) -> str:
    """login / test / acme / acme.my / any address copied from the org -> the sign-in host. Only ever a salesforce.com host."""
    d = (domain or "login").strip().lower()
    if "://" in d:
        d = urlparse(d).hostname or ""
    d = d.split("/")[0]
    m = re.match(r"^(.+?)\.(?:lightning\.force|my\.salesforce-setup)\.com$", d)
    if m:                                           # the address bar inside Salesforce -> My Domain sign-in host
        d = f"{m.group(1)}.my.salesforce.com"
    if d.endswith(".my"):
        d += ".salesforce.com"
    if d in ("login", "test"):
        d += ".salesforce.com"
    if "." not in d and d:
        d += ".my.salesforce.com"
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.salesforce\.com", d):
        raise SignInError("Enter your Salesforce address, for example https://acme.my.salesforce.com")
    return d


def sf_app(host: str) -> dict | None:
    """The External Client App to sign in with: one saved for this exact address, else the server's own, else the shared one."""
    with store.engine.connect() as cx:
        got = cx.execute(select(apps)).fetchall()
    rows, when = {r.id: r.data_enc for r in got}, {r.id: r.updated_at for r in got}
    own = store.decrypt(rows.get(f"{spaces.current()}|{host}"))
    if own:
        return {**own, "own": True}
    if os.environ.get("SF_OAUTH_CLIENT_ID"):
        return {"client_id": os.environ["SF_OAUTH_CLIENT_ID"].strip(), "client_secret": (os.environ.get("SF_OAUTH_CLIENT_SECRET") or "").strip()}
    # an app somebody already set up for this address: colleagues in the same org just sign in (nobody sees its secret)
    for k, _ in sorted(((k, at) for k, at in when.items() if k.endswith(f"|{host}")), key=lambda x: x[1] or 0):
        found = store.decrypt(rows[k])
        if found:
            return {**found, "own": False}
    return None


def may_set_up() -> bool:
    """In the admin's workspace only admins; in a private space or a workspace, anyone who may add connections there."""
    return auth.can("admin" if spaces.current() == spaces.ORG else "editor")


def save_sf_app(host: str, client_id: str, client_secret: str):
    if not may_set_up():
        raise SignInError("Only an admin can set up Salesforce sign-in. Ask your admin to do this once.")
    if not client_id.strip():
        raise SignInError("Paste the Consumer Key from your Salesforce app.")
    key = f"{spaces.current()}|{host}"             # each space keeps its own, so nobody can change somebody else's
    row = {"id": key, "data_enc": store.encrypt({"client_id": client_id.strip(), "client_secret": client_secret.strip()}), "updated_at": time.time()}
    with store.engine.begin() as cx:
        cx.execute(delete(apps).where(apps.c.id == key))
        cx.execute(insert(apps).values(**row))


# ------------------------------------------------------------------ start / finish
def client_document(base: str) -> dict:
    """Public description of this app; Tableau reads it to know who is asking and where to send people back."""
    return {"client_id": f"{base}/oauth/client.json", "client_name": "Data Insights powered by Halsa", "client_uri": base,
            "redirect_uris": [f"{base}/oauth/callback"], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none", "scope": TABLEAU_SCOPES}


def start(provider: str, base: str, domain: str | None = None, popup: bool = True) -> tuple[str, str]:
    """Returns (address to open, value of the sign-in cookie)."""
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = {"response_type": "code", "redirect_uri": f"{base}/oauth/callback", "state": state,
         "code_challenge": challenge, "code_challenge_method": "S256"}
    pending = {"provider": provider, "state": state, "verifier": verifier, "redirect_uri": q["redirect_uri"], "owner": _owner(),
               "popup": popup, "at": time.time()}
    if provider == "tableau":
        if not base.startswith("https://"):
            raise SignInError("Tableau sign-in needs the app's public https address. On a local copy, use a personal access token instead.")
        pending["client_id"] = f"{base}/oauth/client.json"
        q.update(client_id=pending["client_id"], scope=TABLEAU_SCOPES, resource=TABLEAU_MCP)
        url = f"{TABLEAU_AUTH}/oauth2/authorize"
    elif provider == "salesforce":
        host = sf_host(domain)
        app_ = sf_app(host)
        if not app_:
            raise SignInError("Salesforce sign-in has not been set up for this address yet.")
        pending["host"] = host
        q.update(client_id=app_["client_id"], prompt="select_account")
        url = f"https://{host}/services/oauth2/authorize"
    else:
        raise SignInError("Unknown sign-in provider.")
    return f"{url}?{urlencode(q)}", store.encrypt(pending)


_HELP = {"redirect_uri_mismatch": "The Callback URL in your Salesforce app does not match. Copy it again from the setup steps.",
         "invalid_client_id": "Salesforce does not recognise the Consumer Key. A new app can take up to 10 minutes to start working.",
         "invalid_client": "Salesforce rejected the Consumer Secret. Check it in the app's OAuth settings.",
         "access_denied": "Sign-in was cancelled.",
         "OAUTH_APP_BLOCKED": "Your Salesforce admin has blocked this app.",
         "OAUTH_APP_ACCESS_DENIED": "Your Salesforce admin has not approved you for this app yet."}


def explain(code: str, detail: str = "") -> str:
    return next((m for k, m in _HELP.items() if k.lower() in f"{code} {detail}".lower()), (detail or code or "Sign-in did not finish.")[:300])


def _token_call(url: str, data: dict) -> dict:
    try:
        r = httpx.post(url, data=data, headers={"Accept": "application/json"}, timeout=30)
    except httpx.HTTPError as e:
        raise SignInError(f"Could not reach the sign-in service ({type(e).__name__}). Please try again.") from None
    try:
        j = r.json()
    except ValueError:
        j = {}
    if r.status_code >= 400 or not j.get("access_token"):
        raise SignInError(explain(str(j.get("error") or f"HTTP {r.status_code}"), str(j.get("error_description") or "")))
    return j


def finish(cookie: str | None, params: dict) -> dict:
    """Handles the browser coming back. Returns {provider, ref, account, popup}."""
    p = store.decrypt(cookie) if cookie else {}
    if not p or time.time() - p["at"] > START_TTL:
        raise SignInError("This sign-in took too long or was opened in another browser. Please start again.")
    if not secrets.compare_digest(str(params.get("state") or ""), p["state"]) or p["owner"] != _owner():
        raise SignInError("This sign-in does not match the one that was started. Please start again.")
    if params.get("error"):
        raise SignInError(explain(params["error"], params.get("error_description") or ""))
    if not params.get("code"):
        raise SignInError("Sign-in did not finish. Please start again.")
    body = {"grant_type": "authorization_code", "code": params["code"], "redirect_uri": p["redirect_uri"], "code_verifier": p["verifier"]}
    if p["provider"] == "tableau":
        j = _token_call(f"{TABLEAU_AUTH}/oauth2/token", {**body, "client_id": p["client_id"], "resource": TABLEAU_MCP})
        data = {"client_id": p["client_id"], "account": ""}
    else:
        app_ = sf_app(p["host"]) or {}
        secret = {"client_secret": app_["client_secret"]} if app_.get("client_secret") else {}
        j = _token_call(f"https://{p['host']}/services/oauth2/token", {**body, "client_id": app_.get("client_id", ""), **secret})
        data = {"host": p["host"], "client_id": app_.get("client_id", ""), "client_secret": app_.get("client_secret", ""),
                "instance_url": _sf_instance(j), "account": _sf_identity(j)}
    data.update(access_token=j["access_token"], refresh_token=j.get("refresh_token") or "", expires_at=_expiry(j))
    cleanup()
    return {"provider": p["provider"], "ref": _save(p["provider"], data), "account": data["account"], "popup": p.get("popup", True)}


def _expiry(j: dict) -> float:
    try:
        return time.time() + float(j["expires_in"])
    except (KeyError, TypeError, ValueError):
        return time.time() + 25 * 60              # Salesforce does not say; its shortest common session is 30 minutes


def _sf_instance(j: dict) -> str:
    u = urlparse(j.get("instance_url") or "")
    if u.scheme != "https" or not re.search(r"\.(salesforce|force)\.com$", u.hostname or ""):
        raise SignInError("Salesforce returned an unexpected address, so the sign-in was stopped.")
    return f"https://{u.hostname}"


def _sf_identity(j: dict) -> str:
    try:
        u = urlparse(j["id"])
        if u.scheme == "https" and re.search(r"\.salesforce\.com$", u.hostname or ""):
            r = httpx.get(j["id"], headers={"Authorization": f"Bearer {j['access_token']}", "Accept": "application/json"}, timeout=15)
            return r.json().get("username") or ""
    except Exception:  # noqa: BLE001 — only a label
        pass
    return ""


# ------------------------------------------------------------------ using a sign-in
def access(ref: str | None, provider: str, force: bool = False) -> dict:
    """The stored sign-in with a working access token (refreshed when needed). Refresh tokens may rotate, so one at a time."""
    label = "Tableau" if provider == "tableau" else "Salesforce"
    if not ref:
        raise SignInError(f"Please sign in with {label} first.")
    with _locks.setdefault(ref, threading.Lock()):
        t = _load(ref)
        if not t or t["provider"] != provider or not t.get("access_token"):
            raise SignInError(f"Your {label} sign-in has expired. Choose Sign in again on this connection.")
        if not force and t["expires_at"] > time.time() + 60:
            return t
        if not t.get("refresh_token"):
            if not force:
                return t                           # may still work; the caller reports it if not
            raise SignInError(f"Your {label} sign-in has expired. Choose Sign in again on this connection.")
        body = {"grant_type": "refresh_token", "refresh_token": t["refresh_token"], "client_id": t["client_id"]}
        try:
            if provider == "tableau":
                j = _token_call(f"{TABLEAU_AUTH}/oauth2/token", {**body, "resource": TABLEAU_MCP})
            else:
                if t.get("client_secret"):
                    body["client_secret"] = t["client_secret"]
                j = _token_call(f"https://{t['host']}/services/oauth2/token", body)
                if j.get("instance_url"):
                    t["instance_url"] = _sf_instance(j)
        except SignInError as e:
            if "Could not reach" in str(e):
                raise
            raise SignInError(f"Your {label} sign-in has expired. Choose Sign in again on this connection. ({e})") from None
        t.update(access_token=j["access_token"], refresh_token=j.get("refresh_token") or t["refresh_token"], expires_at=_expiry(j))
        _update(ref, t)
        return t


def callback_page(result: dict) -> str:
    """Tells the wizard how it went. Uses localStorage because sign-in pages often cut the link between popup and opener."""
    payload = json.dumps({k: result.get(k) for k in ("provider", "ref", "account", "error")} | {"at": int(time.time() * 1000)}).replace("<", "\\u003c")
    ok = not result.get("error")
    nxt = "window.close();" if result.get("popup", True) else "location.replace('/?connect=1');"
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{"Signed in" if ok else "Sign-in problem"}</title><link rel="stylesheet" href="/static/style.css"></head>
<body class="oauth-done"><div class="oauth-card"><h1>{"You're signed in" if ok else "Sign-in didn't finish"}</h1>
<p id="msg">Return to Data Insights to continue. You can close this window.</p><a class="btn primary" href="/?connect=1">Open Data Insights</a></div>
<script>var r={payload};if(r.error)document.getElementById("msg").textContent=r.error;
try{{localStorage.setItem("ie.oauth",JSON.stringify(r));}}catch(e){{}}
setTimeout(function(){{{nxt}}},{400 if ok else 2500});</script></body></html>"""
