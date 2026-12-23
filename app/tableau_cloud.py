"""Reads Tableau Cloud through Tableau's hosted MCP service, as the person who signed in (see oauth_connect.py).

Only five read-only tools are ever called: list-datasources, list-views, get-datasource-metadata, query-datasource, get-view-data.
"""
from __future__ import annotations

import io
import json
import os
import re

import httpx
import pandas as pd

from . import oauth_connect

ROW_LIMIT = min(int(os.environ.get("IE_ROW_LIMIT", 200_000)), int(os.environ.get("TABLEAU_ROW_LIMIT", 50_000)))
MAX_LIST = 2000
PROTOCOL = "2025-06-18"


class Client:
    """The few MCP messages this app needs, over plain HTTP."""

    def __init__(self, ref: str):
        self.ref, self.session, self.n = ref, None, 0
        self.token = oauth_connect.access(ref, "tableau")["access_token"]
        self.http = httpx.Client(timeout=httpx.Timeout(180, connect=20))

    def __enter__(self):
        self._start()
        return self

    def __exit__(self, *a):
        self.http.close()

    def _start(self):
        self.session = None
        self._send("initialize", {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "data-insights-halsa", "version": "4.1"}})
        self._send("notifications/initialized", None, notify=True)

    def _post(self, body: dict):
        h = {"Authorization": f"Bearer {self.token}", "Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        if body["method"] != "initialize":
            h["MCP-Protocol-Version"] = PROTOCOL
        if self.session:
            h["Mcp-Session-Id"] = self.session
        return self.http.post(oauth_connect.TABLEAU_MCP, headers=h, json=body)

    def _send(self, method: str, params: dict | None, notify: bool = False):
        self.n += 1
        body = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {}), **({} if notify else {"id": self.n})}
        try:
            r = self._post(body)
            if r.status_code == 401:                       # token ran out early: renew once
                self.token = oauth_connect.access(self.ref, "tableau", force=True)["access_token"]
                r = self._post(body)
        except httpx.HTTPError as e:
            raise ValueError(f"Could not reach Tableau Cloud ({type(e).__name__}). Please try again.") from None
        if r.status_code in (401, 403):
            raise ValueError("Tableau refused this sign-in. Sign in again, and check that you can open this site in Tableau Cloud.")
        if r.status_code >= 400:
            try:
                why = str(r.json()["error"]["message"])[:200]
            except Exception:  # noqa: BLE001 — not every error has a readable body
                why = "please try again in a minute"
            raise ValueError(f"Tableau Cloud answered with an error (HTTP {r.status_code}): {why}")
        if method == "initialize":
            self.session = r.headers.get("mcp-session-id")
        if notify:
            return None
        msg = _message(r, body["id"])
        if msg.get("error"):
            raise ValueError(str(msg["error"].get("message") or "Tableau could not do that.")[:300])
        return msg.get("result") or {}

    def tool(self, name: str, **args):
        res = self._send("tools/call", {"name": name, "arguments": args})
        content = res.get("content") or []
        txt = "".join(c.get("text", "") for c in content if c.get("type") == "text")
        if res.get("isError"):
            raise ValueError(re.sub(r"\s+", " ", txt)[:300] or f"Tableau could not run {name}.")
        for c in content:
            if c.get("type") == "resource_link":
                return {"link": c.get("uri", "")}
        try:
            return json.loads(txt)
        except ValueError:
            return txt                                     # plain sentence, e.g. "No views were found."


def _message(r: httpx.Response, want: int) -> dict:
    if "event-stream" not in r.headers.get("content-type", ""):
        return r.json()
    for block in re.split(r"\r?\n\r?\n", r.text):
        data = "\n".join(line[5:].lstrip() for line in block.splitlines() if line.startswith("data:"))
        if data:
            m = json.loads(data)
            if m.get("id") == want:
                return m
    raise ValueError("Tableau Cloud closed the connection before answering. Please try again.")


def _all(cl: Client, tool: str) -> list[dict]:
    out, page = [], 1
    while len(out) < MAX_LIST:
        j = cl.tool(tool, pageNumber=page)
        rows = j.get("data") if isinstance(j, dict) else j if isinstance(j, list) else None
        if not rows:
            break
        out += rows
        if len(out) >= (j.get("totalAvailable") or 0 if isinstance(j, dict) else 0):
            break
        page += 1
    return out[:MAX_LIST]


def unique_names(objects: list[dict]) -> list[dict]:
    """Objects are picked by name, so two with the same name get their project added."""
    count: dict = {}
    for o in objects:
        count[o["name"]] = count.get(o["name"], 0) + 1
    seen: set = set()
    for o in objects:
        if count[o["name"]] > 1 and o.get("detail"):
            o["name"] = f"{o['name']} [{o['detail']}]"
        base, i = o["name"], 2
        while o["name"] in seen:
            o["name"], i = f"{base} #{i}", i + 1
        seen.add(o["name"])
    return objects


def recommend(objects: list[dict], n: int = 5) -> list[dict]:
    """Preselect published data sources (cleanest data); without any, the most viewed views."""
    ds = [o for o in objects if o["kind"] == "datasource"]
    for o in (ds or [o for o in objects if o["kind"] != "datasource"])[:n]:
        o["recommended"] = True
    return objects


def list_objects(c: dict) -> tuple[list[dict], dict]:
    problems = []
    with Client(c.get("oauth_ref")) as cl:
        got = {}
        for tool in ("list-datasources", "list-views"):
            try:
                got[tool] = _all(cl, tool)
            except oauth_connect.SignInError:
                raise
            except ValueError as e:
                got[tool] = []
                problems.append(str(e))
    out = [{"name": f"{d['name']} (data source)", "kind": "datasource", "detail": (d.get("project") or {}).get("name") or "",
            "ref": {"datasource_id": d["id"]}} for d in got["list-datasources"]]
    views = sorted(got["list-views"], key=lambda v: -(v.get("totalViewCount") or 0))
    for v in views:
        wb = (v.get("workbook") or {}).get("name") or ""
        out.append({"name": f"{wb} / {v['name']}" if wb else v["name"], "kind": "view", "detail": (v.get("project") or {}).get("name") or "",
                    "ref": {"view_id": v["id"]}})
    if not out:
        raise ValueError(problems[0] if problems else "You're signed in, but this Tableau site has no data sources or views you can open. "
                         "If you belong to several sites, sign in again and pick the other one.")
    site = next((m.group(1) for x in got["list-views"] + got["list-datasources"] if (m := re.search(r"/site/([^/?#]+)", x.get("webUrl") or x.get("webpageUrl") or ""))), "")
    return recommend(unique_names(out)), {"site": site}


def tidy(df: pd.DataFrame) -> pd.DataFrame:
    """Tableau names totals 'SUM(Sales)'; people say 'Sales'."""
    new = {c: m.group(1) for c in df.columns if (m := re.fullmatch(r"SUM\((.+)\)", str(c))) and m.group(1) not in df.columns}
    return df.rename(columns=new)


def _datasource(cl: Client, luid: str, limit: int) -> pd.DataFrame:
    meta = cl.tool("get-datasource-metadata", datasourceLuid=luid)
    fields = [f for g in (meta.get("fieldGroups") if isinstance(meta, dict) else None) or [] for f in g.get("fields") or []]
    names: dict[str, bool] = {}
    for f in fields:
        if f.get("name"):
            names.setdefault(f["name"], (f.get("columnClass") or "COLUMN") == "COLUMN")
    if not names:
        raise ValueError("no readable fields")
    err = None
    for pick in (list(names)[:60], [n for n, plain in names.items() if plain][:60]):   # second try leaves out calculations
        if not pick:
            continue
        try:
            j = cl.tool("query-datasource", datasourceLuid=luid, query={"fields": [{"fieldCaption": n} for n in pick]}, limit=limit)
            return tidy(pd.DataFrame(j.get("data") or [] if isinstance(j, dict) else []))
        except oauth_connect.SignInError:
            raise
        except ValueError as e:
            err = e
    raise err


def _view(cl: Client, vid: str, limit: int) -> pd.DataFrame:
    j = cl.tool("get-view-data", viewId=vid)
    if isinstance(j, dict) and j.get("link"):
        if not re.match(r"https://[^/]+\.amazonaws\.com/", j["link"]):
            raise ValueError("Tableau returned an unexpected download address")
        r = httpx.get(j["link"], timeout=120)
        r.raise_for_status()
        j = r.text
    if isinstance(j, list):                                # one entry per sheet: keep the one with the most rows
        sheets = [s for s in j if s.get("rows")]
        if not sheets:
            return pd.DataFrame()
        s = max(sheets, key=lambda s: len(s["rows"]))
        j = pd.DataFrame(s["rows"], columns=s["columns"]).to_csv(index=False)
    return pd.read_csv(io.StringIO(j)).head(limit) if str(j).strip() else pd.DataFrame()


def load(c: dict, objects: list, limit: int | None = None) -> tuple[list, list]:
    limit = min(limit or ROW_LIMIT, ROW_LIMIT)
    frames, warns = [], []
    with Client(c.get("oauth_ref")) as cl:
        for o in objects:
            name, ref = (o, {}) if isinstance(o, str) else (o["name"], o.get("ref") or {})
            try:
                if ref.get("datasource_id"):
                    df, group, kind = _datasource(cl, ref["datasource_id"], limit), "Published data sources", "datasource"
                elif ref.get("view_id"):
                    df, group, kind = _view(cl, ref["view_id"], limit), name.split(" / ")[0], "view"
                else:
                    raise ValueError("choose it again in Edit")
                if df.empty:
                    warns.append(f"'{name}' has no rows.")
                    continue
                if len(df) >= limit == ROW_LIMIT:
                    warns.append(f"'{name}' capped at {ROW_LIMIT:,} rows.")
                frames.append((name, df, group, kind))
            except oauth_connect.SignInError:
                raise
            except Exception as e:  # noqa: BLE001
                warns.append(f"'{name}' skipped: {str(e)[:200]}")
    if objects and not frames:
        raise ValueError("Signed in, but nothing could be read. " + " ".join(warns)[:300])
    return frames, warns
