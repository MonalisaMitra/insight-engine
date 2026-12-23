"""Reads Tableau Cloud through Tableau's hosted MCP service, as the person who signed in (see oauth_connect.py).

Only five read-only tools are ever called: list-datasources, list-views, get-datasource-metadata, query-datasource, get-view-data.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re

import httpx
import pandas as pd

from . import oauth_connect

log = logging.getLogger("insight-engine")
ROW_LIMIT = min(int(os.environ.get("IE_ROW_LIMIT", 200_000)), int(os.environ.get("TABLEAU_ROW_LIMIT", 50_000)))
MAX_CELLS = int(os.environ.get("TABLEAU_MAX_CELLS", 400_000))     # rows x columns kept per data source; the free 512 MB plan holds this comfortably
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


class TooLarge(ValueError):
    pass


_IDISH = re.compile(r"\b(id|ids|no|number|key|code|name|phone|e-?mail|address|url|description|comments?|notes?|zip|postal)\b", re.I)


def _query(cl, luid: str, fields: list[dict], limit: int) -> pd.DataFrame:
    try:
        j = cl.tool("query-datasource", datasourceLuid=luid, query={"fields": fields}, limit=limit)
    except oauth_connect.SignInError:
        raise
    except ValueError as e:
        if re.search(r"too large|exceeds the limit|reduce the (return|response)|400804", str(e), re.I):
            raise TooLarge(str(e)) from None
        raise
    return tidy(pd.DataFrame((j.get("data") if isinstance(j, dict) else None) or []))


def _stats(cl, luid: str, dims: list[dict]) -> tuple[int, dict]:
    """(number of rows, {dimension: distinct values}) from one small summary query. (0, {}) when Tableau can't say."""
    for pick in (dims, [d for d in dims if d["plain"]]):
        if not pick:
            continue
        ask = [{"fieldCaption": d["name"], "function": fn, "fieldAlias": f"{p}{i}"} for i, d in enumerate(pick) for p, fn in (("d", "COUNTD"), ("n", "COUNT"))]
        try:
            row = _query(cl, luid, ask, 5).iloc[0]
            return int(max(row[f"n{i}"] or 0 for i in range(len(pick)))), {d["name"]: int(row[f"d{i}"] or 0) for i, d in enumerate(pick)}
        except oauth_connect.SignInError:
            raise
        except (ValueError, KeyError, IndexError, TypeError):
            continue
    return 0, {}


def _levels(dims: list[dict], distinct: dict, n: int):
    """Ever coarser choices: (dimensions to group by, date precision). The most complete date is always kept."""
    dates = [d for d in dims if d["type"] in ("DATE", "DATETIME")]
    main = max(dates, key=lambda d: distinct.get(d["name"], 1), default=None)
    size = lambda d: distinct.get(d["name"]) if distinct else (10 ** 6 if _IDISH.search(d["name"]) else 60)     # noqa: E731
    others = sorted((d for d in dims if d is not main), key=lambda d: size(d) or 0)
    seen = set()

    def level(keep, unit):
        key = (tuple(d["name"] for d in keep), unit)
        if key not in seen:
            seen.add(key)
            return [([main] if main else []) + keep, unit]
        return None
    out = []
    for cap, unit in ((max(n // 2, 3000) if n else 10 ** 5, "TRUNC_DAY"), (2000, "TRUNC_DAY"), (300, "TRUNC_DAY"), (60, "TRUNC_DAY"), (60, "TRUNC_MONTH")):
        out.append(level([d for d in others if (size(d) or 0) <= cap and (cap > 300 or d not in dates)], unit))
    rest = [d for d in others if (size(d) or 0) <= 60 and d not in dates]
    while rest:
        rest = rest[:-1]
        out.append(level(rest, "TRUNC_MONTH"))
    return [x for x in out if x]


def _datasource(cl, luid: str, limit: int) -> tuple[pd.DataFrame, str]:
    """Rows of a published data source, and a note when it had to be summarised.

    A source that is too big for Tableau to send, or for this server to hold, is grouped by its broader dimensions instead of
    being cut off: totals stay right, only the finest detail (such as order numbers) is left out."""
    meta = cl.tool("get-datasource-metadata", datasourceLuid=luid)
    fields: dict[str, dict] = {}
    for g in (meta.get("fieldGroups") if isinstance(meta, dict) else None) or []:
        for f in g.get("fields") or []:
            t, role = f.get("dataType") or "", str(f.get("role") or "").upper()
            if not f.get("name") or f.get("columnClass") == "TABLE_CALCULATION" or t in ("SPATIAL", "UNKNOWN"):
                continue
            dim = role == "DIMENSION" if role in ("DIMENSION", "MEASURE") else t in ("STRING", "BOOLEAN", "DATE", "DATETIME")
            fields.setdefault(f["name"], {"name": f["name"], "type": t, "dim": dim, "plain": (f.get("columnClass") or "COLUMN") == "COLUMN"})
    if not fields:
        raise ValueError("no readable fields")
    every = list(fields.values())[:60]
    peek = limit <= 1000                                    # only a look at the columns, for the Rules step
    dims, measures = [f for f in every if f["dim"]], [f for f in every if not f["dim"]]
    n, distinct = (0, {}) if peek else _stats(cl, luid, dims)
    err = None
    if peek or n * len(every) <= MAX_CELLS:                 # small enough, or size unknown: ask for everything
        for pick in (every, [f for f in every if f["plain"]]):   # second try leaves out calculations
            if not pick:
                continue
            try:
                cap = limit if peek else min(limit, MAX_CELLS // len(pick) + 1)
                df = _query(cl, luid, [{"fieldCaption": f["name"]} for f in pick], cap)
                if peek or len(df) < cap:
                    return df, ""
                break                                       # more rows than fit: summarise rather than cut off
            except oauth_connect.SignInError:
                raise
            except TooLarge as e:
                err = e
                break
            except ValueError as e:
                err = e
        else:
            raise err
    if not measures and not dims:
        raise err or ValueError("no readable fields")
    count_of = max((d for d in dims), key=lambda d: distinct.get(d["name"], 0), default=None)
    extra = [{"fieldCaption": count_of["name"], "function": "COUNT", "fieldAlias": "Records"}] if count_of and "Records" not in fields else []
    for keep, unit in _levels(dims, distinct, n):
        for meas in (measures, [m for m in measures if m["plain"]]):
            ask = [{"fieldCaption": d["name"], "function": unit, "fieldAlias": d["name"]} if d["type"] in ("DATE", "DATETIME") else {"fieldCaption": d["name"]}
                   for d in keep] + [{"fieldCaption": m["name"]} for m in meas] + extra
            if not ask:
                continue
            cap = min(limit, (500 if peek else MAX_CELLS // len(ask) + 1))
            try:
                df = _query(cl, luid, ask, cap)
            except oauth_connect.SignInError:
                raise
            except TooLarge as e:
                err = e
                break
            except ValueError as e:
                err = e
                continue
            if len(df) >= cap and not peek:
                break                                       # still too many rows: go one level coarser
            left = [d["name"] for d in dims if d not in keep]
            size = f"{n:,} rows are" if n else "it is"
            note = (f"loaded as a summary because {size} too many to load in full: {len(df):,} rows"
                    + (f" by {'month' if unit == 'TRUNC_MONTH' else 'day'}" if any(d["type"] in ("DATE", "DATETIME") for d in keep) else "") + (f", without {', '.join(left[:6])}{' and others' if len(left) > 6 else ''}" if left else "")
                    + ". Totals are exact; averages are approximate.")
            return df, note
    raise err or ValueError("this data source is too large to summarise")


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
                    df, note = _datasource(cl, ref["datasource_id"], limit)
                    group, kind = "Published data sources", "datasource"
                    if note:
                        warns.append(f"'{name}' {note}")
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
                log.warning("Tableau %s could not be read: %s", name, str(e)[:300])
                warns.append(f"'{name}' skipped: {str(e)[:200]}")
    if objects and not frames:
        raise ValueError("Signed in, but nothing could be read. " + " ".join(warns)[:300])
    return frames, warns
