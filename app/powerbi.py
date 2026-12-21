"""Power BI connector: reads tables from semantic models (datasets) with DAX through the Power BI REST API.

Auth: a Microsoft Entra app (service principal, client-credentials flow) or a ready access token.
Objects are "<workspace> / <semantic model> / <table>". Rows come from executeQueries (EVALUATE TOPN(...)), which
returns at most 100,000 rows / 1,000,000 values per query.
"""
from __future__ import annotations

import re

import httpx
import pandas as pd

API = "https://api.powerbi.com/v1.0/myorg"
SCOPE = "https://analysis.windows.net/powerbi/api/.default"
MAX_ROWS = 100_000
SKIP_TABLE = re.compile(r"^(DateTableTemplate_|LocalDateTable_)")
SEP = " / "


def _token(c: dict) -> str:
    if (c.get("auth_mode") or "Service principal") == "Access token":
        tok = str(c.get("access_token") or "").strip()
        if not tok:
            raise ValueError("Paste a Power BI access token.")
        return tok.removeprefix("Bearer ").strip()
    for k in ("tenant_id", "client_id", "client_secret"):
        if not str(c.get(k) or "").strip():
            raise ValueError("Tenant ID, Client ID and Client secret are required.")
    r = httpx.post(f"https://login.microsoftonline.com/{c['tenant_id'].strip()}/oauth2/v2.0/token", timeout=30,
                   data={"grant_type": "client_credentials", "client_id": c["client_id"].strip(),
                         "client_secret": c["client_secret"], "scope": SCOPE})
    if r.status_code != 200:
        msg = r.json().get("error_description", r.text) if r.headers.get("content-type", "").startswith("application/json") else r.text
        raise ValueError(f"Microsoft sign-in failed: {str(msg).splitlines()[0][:250]}")
    return r.json()["access_token"]


class Client:
    def __init__(self, c: dict):
        self.h = {"Authorization": f"Bearer {_token(c)}"}

    def get(self, path: str) -> list[dict]:
        r = httpx.get(f"{API}{path}", headers=self.h, timeout=60)
        if r.status_code == 401:
            raise ValueError("Power BI refused the token (401). Check that service principals are allowed in the Power BI "
                             "admin portal and that the app was added to the workspace.")
        if r.status_code == 403:
            raise ValueError("Power BI says this app has no access (403). Add it to the workspace as Member or Viewer.")
        r.raise_for_status()
        return r.json().get("value", [])

    def dax(self, gid: str, did: str, query: str) -> pd.DataFrame:
        r = httpx.post(f"{API}/groups/{gid}/datasets/{did}/executeQueries", headers=self.h, timeout=180,
                       json={"queries": [{"query": query}], "serializerSettings": {"includeNulls": True}})
        if r.status_code != 200:
            try:
                err = r.json().get("error", {})
                det = (err.get("pbi.error") or {}).get("details") or []
                msg = next((d.get("detail", {}).get("value") for d in det if d.get("code") == "DetailsMessage"), None) \
                    or err.get("message") or r.text
            except ValueError:
                msg = r.text
            raise ValueError(f"DAX query failed ({r.status_code}): {str(msg)[:300]}")
        res = r.json()["results"][0]
        if res.get("error"):
            raise ValueError(f"DAX query failed: {res['error']}")
        rows = res["tables"][0].get("rows", []) if res.get("tables") else []
        df = pd.DataFrame(rows)
        df.columns = [re.sub(r"^.*?\[(.*)\]$", r"\1", c) for c in df.columns]   # 'Sales[Amount]' -> 'Amount'
        return df


def _q(name: str) -> str:
    return "'" + name.replace("'", "''") + "'"


def _workspaces(cl: Client, c: dict) -> list[dict]:
    ws = cl.get("/groups?$top=200")
    want = str(c.get("workspace") or "").strip().lower()
    if want:
        ws = [w for w in ws if w["name"].lower() == want or w["id"].lower() == want]
        if not ws:
            raise ValueError(f"Workspace '{c['workspace']}' wasn't found, or the app isn't a member of it.")
    return ws


def _tables(cl: Client, gid: str, did: str, c: dict) -> list[str]:
    fixed = [t.strip() for t in str(c.get("tables") or "").split(",") if t.strip()]
    if fixed:
        return fixed
    for q in ("EVALUATE SELECTCOLUMNS(FILTER(INFO.VIEW.TABLES(), NOT [IsHidden]), \"Name\", [Name])",
              "EVALUATE SELECTCOLUMNS(FILTER(INFO.TABLES(), NOT [IsHidden]), \"Name\", [Name])"):
        try:
            df = cl.dax(gid, did, q)
            return [n for n in df.iloc[:, 0].astype(str) if not SKIP_TABLE.match(n)]
        except ValueError:
            continue
    try:   # push datasets expose their tables directly
        return [t["name"] for t in cl.get(f"/groups/{gid}/datasets/{did}/tables")]
    except (ValueError, httpx.HTTPError):
        return []


def list_objects(c: dict) -> tuple[list[dict], dict]:
    cl = Client(c)
    out, no_tables = [], []
    for w in _workspaces(cl, c)[:25]:
        for d in cl.get(f"/groups/{w['id']}/datasets"):
            if not d.get("isRefreshable", True) and d.get("addRowsAPIEnabled") is False:
                continue
            tabs = _tables(cl, w["id"], d["id"], c)
            if not tabs:
                no_tables.append(d["name"])
            for t in tabs:
                out.append({"name": SEP.join([w["name"], d["name"], t]), "kind": "table",
                            "detail": f"semantic model {d['name']}", "ids": [w["id"], d["id"]]})
    if not out:
        hint = (f" Couldn't list the tables of: {', '.join(no_tables[:5])} — type their names under Advanced → Tables."
                if no_tables else " No semantic models were found in the workspaces this app can see.")
        raise ValueError("Signed in to Power BI, but found nothing to read." + hint)
    return out, {"workspaces": len({o["name"].split(SEP)[0] for o in out})}


def load(c: dict, objects: list, limit: int | None = None) -> tuple[list, list]:
    cl = Client(c)
    limit = min(limit or MAX_ROWS, MAX_ROWS)
    ws = {w["name"]: w["id"] for w in _workspaces(cl, c)}
    ds_cache: dict[str, dict[str, str]] = {}
    frames, warns = [], []
    for o in objects:
        name = o if isinstance(o, str) else o["name"]
        parts = name.split(SEP)
        if len(parts) < 3:
            warns.append(f"'{name}' is not a Power BI table.")
            continue
        wname, dname, tname = parts[0], parts[1], SEP.join(parts[2:])
        ids = o.get("ids") if isinstance(o, dict) else None
        if ids and len(ids) == 2:
            gid, did = ids
        else:
            gid = ws.get(wname)
            if gid and gid not in ds_cache:
                ds_cache[gid] = {d["name"]: d["id"] for d in cl.get(f"/groups/{gid}/datasets")}
            did = ds_cache.get(gid, {}).get(dname)
        if not gid or not did:
            warns.append(f"Couldn't find '{dname}' in workspace '{wname}'.")
            continue
        try:
            try:
                df = cl.dax(gid, did, f"EVALUATE TOPN({limit}, {_q(tname)})")
            except ValueError as e:
                if "1000000" not in str(e).replace(",", "") and "size" not in str(e).lower():
                    raise
                df = cl.dax(gid, did, f"EVALUATE TOPN(20000, {_q(tname)})")
                warns.append(f"'{tname}' is wide: loaded the first 20,000 rows (Power BI's 1M-value query limit).")
            if len(df) >= limit:
                warns.append(f"'{tname}' capped at {limit:,} rows.")
            frames.append((tname if not any(f[0] == tname for f in frames) else f"{dname}.{tname}", df, dname, "table"))
        except ValueError as e:
            warns.append(f"Could not read '{tname}': {e}")
    return frames, warns
