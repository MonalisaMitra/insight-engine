"""Reads Tableau Cloud through Tableau's hosted MCP service, as the person who signed in (see oauth_connect.py).

Only five read-only tools are ever called: list-datasources, list-views, get-datasource-metadata, query-datasource, get-view-data.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import time

import httpx
import pandas as pd

from . import oauth_connect

log = logging.getLogger("insight-engine")
ROW_LIMIT = min(int(os.environ.get("IE_ROW_LIMIT", 200_000)), int(os.environ.get("TABLEAU_ROW_LIMIT", 50_000)))
MAX_CELLS = int(os.environ.get("TABLEAU_MAX_CELLS", 400_000))     # rows x columns kept per data source; the free 512 MB plan holds this comfortably
PATIENCE = float(os.environ.get("TABLEAU_SECONDS", 150))             # longest time spent on one data source
MAX_LIST = 2000
PROTOCOL = "2025-06-18"


class TooSlow(ValueError):
    pass


class Client:
    """The few MCP messages this app needs, over plain HTTP."""

    def __init__(self, ref: str):
        self.ref, self.session, self.n, self.seconds = ref, None, 0, 60.0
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
        # Tableau keeps a slow answer alive for up to ten minutes with empty messages, so the time limit is ours to keep
        end = time.time() + self.seconds
        with self.http.stream("POST", oauth_connect.TABLEAU_MCP, headers=h, json=body, timeout=httpx.Timeout(self.seconds, connect=20)) as r:
            parts = []
            for chunk in r.iter_bytes():
                parts.append(chunk)
                if time.time() > end:
                    raise httpx.ReadTimeout("too slow")
        head = {k: v for k, v in r.headers.items() if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")}
        return httpx.Response(r.status_code, headers=head, content=b"".join(parts), request=r.request)

    def _send(self, method: str, params: dict | None, notify: bool = False):
        self.n += 1
        body = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {}), **({} if notify else {"id": self.n})}
        try:
            r = self._post(body)
            if r.status_code == 401:                       # token ran out early: renew once
                self.token = oauth_connect.access(self.ref, "tableau", force=True)["access_token"]
                r = self._post(body)
        except httpx.ReadTimeout:
            raise TooSlow(f"Tableau did not answer within {int(self.seconds)} seconds") from None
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

    def tool(self, name: str, seconds: float = 120, **args):
        self.seconds = max(5.0, seconds)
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


def _query(cl, luid: str, fields: list[dict], limit: int, seconds: float) -> pd.DataFrame:
    try:
        j = cl.tool("query-datasource", seconds=seconds, datasourceLuid=luid, query={"fields": fields}, limit=limit)
    except (oauth_connect.SignInError, TooSlow):
        raise
    except ValueError as e:
        if re.search(r"too large|exceeds the limit|reduce the (return|response)|400804", str(e), re.I):
            raise TooLarge(str(e)) from None
        if re.search(r"timed? ?out|timeout|took too long|time limit", str(e), re.I):
            raise TooSlow(str(e)) from None
        raise
    return tidy(pd.DataFrame((j.get("data") if isinstance(j, dict) else None) or []))


def _stats(cl, luid: str, dims: list[dict], end: float) -> tuple[int, dict]:
    """(number of rows, {dimension: distinct values}) from one small summary query. (0, {}) when Tableau can't say in time."""
    for pick in (dims, [d for d in dims if d["plain"]]):
        if not pick:
            continue
        ask = [{"fieldCaption": d["name"], "function": fn, "fieldAlias": f"{p}{i}"} for i, d in enumerate(pick) for p, fn in (("d", "COUNTD"), ("n", "COUNT"))]
        try:
            row = _query(cl, luid, ask, 5, min(45, end - time.time())).iloc[0]
            return int(max(row[f"n{i}"] or 0 for i in range(len(pick)))), {d["name"]: int(row[f"d{i}"] or 0) for i, d in enumerate(pick)}
        except oauth_connect.SignInError:
            raise
        except TooSlow:
            return 0, {}
        except (ValueError, KeyError, IndexError, TypeError):
            continue
    return 0, {}


def _levels(dims: list[dict], distinct: dict, room: int) -> list[tuple[list[dict], str]]:
    """What to group by, from a quick, certain summary to ever more detail. The most complete date is always kept.

    `room` is the number of rows that fit. The first level can't exceed it even if every combination occurs; later levels bet on
    combinations being rare, as they usually are, and are only used if the answer really fits."""
    dates = [d for d in dims if d["type"] in ("DATE", "DATETIME")]
    main = max(dates, key=lambda d: distinct.get(d["name"], 1), default=None)

    def size(d):
        return max(distinct.get(d["name"], 1), 1) if distinct else (10 ** 6 if _IDISH.search(d["name"]) else 12)
    others = sorted((d for d in dims if d is not main and d not in dates), key=size)
    days = size(main) if main and distinct else 1000
    out, seen = [], set()
    for unit, stretch in (("TRUNC_MONTH", 1), ("TRUNC_MONTH", 30), ("TRUNC_DAY", 300), ("TRUNC_DAY", 10 ** 5)):
        rows = 1 if not main else max(1, days // 30) if unit == "TRUNC_MONTH" else days
        keep = []
        for d in others:
            if size(d) > max(room // 4, 50) or rows * size(d) > room * stretch:
                break
            rows *= size(d)
            keep.append(d)
        key = (tuple(d["name"] for d in keep), unit if main else "")
        if key not in seen and (main or keep):
            seen.add(key)
            out.append((([main] if main else []) + keep, unit))
    return out or [([], "")]


def _datasource(cl, luid: str, limit: int, patience: float | None = None) -> tuple[pd.DataFrame, str]:
    """Rows of a published data source, and a note when it had to be summarised.

    A source that is too big for Tableau to send, or for this server to hold, is grouped by its broader dimensions instead of
    being cut off: totals stay right, only the finest detail (such as order numbers) is left out. A quick summary comes first and
    is replaced by more detailed ones for as long as Tableau answers in time, so there is always something to show."""
    end = time.time() + (patience or PATIENCE)
    meta = cl.tool("get-datasource-metadata", seconds=60, datasourceLuid=luid)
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
    dims, measures = [f for f in every if f["dim"]], [f for f in every if not f["dim"]]
    if limit <= 1000:                                       # only the columns are needed, for the Rules step: no big query
        return _peek(cl, luid, every, limit)
    n, distinct = _stats(cl, luid, dims, end) if dims else (0, {})
    err: Exception | None = None
    if n and n * len(every) <= MAX_CELLS or not dims:       # small enough to take whole
        for pick in (every, [f for f in every if f["plain"]]):   # second try leaves out calculations
            if not pick:
                continue
            try:
                cap = min(limit, MAX_CELLS // len(pick) + 1)
                df = _query(cl, luid, [{"fieldCaption": f["name"]} for f in pick], cap, min(90, end - time.time()))
                if len(df) < cap:
                    return df, ""
                break
            except oauth_connect.SignInError:
                raise
            except (TooLarge, TooSlow) as e:
                err = e
                break
            except ValueError as e:
                err = e
    count_of = max(dims, key=lambda d: distinct.get(d["name"], 0), default=None)
    extra = [{"fieldCaption": count_of["name"], "function": "COUNT", "fieldAlias": "Records"}] if count_of and "Records" not in fields else []
    best: tuple | None = None
    use = measures
    todo = _levels(dims, distinct, max(200, MAX_CELLS // max(len(every), 1)))
    while todo:
        keep, unit = todo.pop(0)
        left = end - time.time()
        if left < 8 or (best and left < 2 * best[3]):       # not enough time for a slower query than the last one
            break
        for meas in ([use] if best else [measures, [m for m in measures if m["plain"]]]):
            ask = [{"fieldCaption": d["name"], "function": unit, "fieldAlias": d["name"]} if d["type"] in ("DATE", "DATETIME") else {"fieldCaption": d["name"]}
                   for d in keep] + [{"fieldCaption": m["name"]} for m in meas] + extra
            if not ask:
                continue
            cap, t0 = min(limit, MAX_CELLS // len(ask) + 1), time.time()
            try:
                df = _query(cl, luid, ask, cap, min(75, end - time.time()))
            except oauth_connect.SignInError:
                raise
            except (TooLarge, TooSlow) as e:
                err = e
                break
            except ValueError as e:
                err = e
                continue
            if len(df) < cap:
                best, use = (df, keep, unit, time.time() - t0), meas
            else:
                err = TooLarge("too many combinations")
            break
        if best and err and isinstance(err, (TooLarge, TooSlow)) and best[1] is not keep:
            break                                           # more detail doesn't fit: keep the last one that did
        if not best:                                        # even that was too much: fall back to fewer groups, down to months alone
            todo = [(keep[:(len(keep) + 1) // 2], "TRUNC_MONTH")] if len(keep) > 1 else []
    if not best:
        if isinstance(err, TooSlow):
            raise ValueError("Tableau took too long to answer. Its own data connection is probably slow: an extract makes it much faster.")
        raise err or ValueError("this data source is too large to summarise")
    df, keep, unit, _ = best
    gone = [d["name"] for d in dims if d not in keep]
    size = f"{n:,} rows are" if n else "it is"
    note = (f"loaded as a summary because {size} too many to load in full: {len(df):,} rows"
            + (f" by {'month' if unit == 'TRUNC_MONTH' else 'day'}" if any(d["type"] in ("DATE", "DATETIME") for d in keep) else "")
            + (f", without {', '.join(gone[:6])}{' and others' if len(gone) > 6 else ''}" if gone else "") + ". Totals are exact; averages are approximate.")
    return df, note


def _peek(cl, luid: str, every: list[dict], limit: int) -> tuple[pd.DataFrame, str]:
    """A few real rows if Tableau answers quickly, otherwise typical values, so the Rules step always knows the columns."""
    for pick in (every, [f for f in every if f["plain"]]):
        try:
            return _query(cl, luid, [{"fieldCaption": f["name"]} for f in pick], limit, 20), ""
        except oauth_connect.SignInError:
            raise
        except (TooLarge, TooSlow):
            break
        except ValueError:
            continue
    fake = {"DATE": pd.date_range("2025-01-01", periods=60), "DATETIME": pd.date_range("2025-01-01", periods=60)}
    return pd.DataFrame({f["name"]: fake.get(f["type"]) if f["type"] in fake else [f"Value {i % 5}" for i in range(60)] if f["dim"]
                         else [float(i) + 0.5 for i in range(60)] for f in every}), ""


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
                    df, note = _datasource(cl, ref["datasource_id"], limit, max(60.0, min(PATIENCE, 2 * PATIENCE / len(objects))))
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
