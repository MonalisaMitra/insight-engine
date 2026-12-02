"""Tableau Cloud / Tableau Server connector.

Signs in with a Personal Access Token (PAT) and pulls:
  1. Views (worksheets and dashboards): the underlying data of each view via the REST "Query View Data" endpoint
     (the same data as "Download > Data" in the UI). Each view becomes a table; its workbook becomes the group, so
     users can ask about a whole workbook/dashboard.
  2. Published data sources (optional): queried through the VizQL Data Service, which Tableau Cloud
     and Tableau Server 2025.1+ provide. If VizQL Data Service is not enabled, these are skipped with a warning.

Create a PAT in Tableau Cloud: your avatar > My Account Settings > Personal Access Tokens.
"""
from __future__ import annotations

import io

import httpx
import pandas as pd
import tableauserverclient as TSC


def _vds_frames(server: TSC.Server, max_ds: int, row_limit: int, project: str | None):
    frames, warnings = [], []
    base = server.server_address.rstrip("/") + "/api/v1/vizql-data-service"
    headers = {"X-Tableau-Auth": server.auth_token, "Content-Type": "application/json"}
    count = 0
    for ds in TSC.Pager(server.datasources):
        if count >= max_ds:
            break
        if project and (ds.project_name or "").lower() != project.lower():
            continue
        try:
            meta = httpx.post(f"{base}/read-metadata", headers=headers,
                              json={"datasource": {"datasourceLuid": ds.id}}, timeout=60)
            meta.raise_for_status()
            fields = [f.get("fieldCaption") or f.get("fieldName") for f in meta.json().get("data", [])]
            fields = [f for f in fields if f][:60]
            if not fields:
                continue
            q = httpx.post(f"{base}/query-datasource", headers=headers, timeout=180, json={
                "datasource": {"datasourceLuid": ds.id},
                "query": {"fields": [{"fieldCaption": f} for f in fields]},
                "options": {"returnFormat": "OBJECTS", "disaggregate": False},
            })
            q.raise_for_status()
            df = pd.DataFrame(q.json().get("data", [])).head(row_limit)
            frames.append((f"{ds.name} (data source)", df, ds.project_name or "Published data sources", "datasource"))
            count += 1
        except httpx.HTTPStatusError as e:
            warnings.append(f"Data source '{ds.name}' skipped (VizQL Data Service returned {e.response.status_code}).")
            if e.response.status_code in (401, 403, 404):
                break  # service not available for this site; stop trying
        except Exception as e:  # noqa: BLE001
            warnings.append(f"Data source '{ds.name}' skipped: {e}")
    return frames, warnings


def load_tableau(server_url: str, site: str, token_name: str, token_secret: str,
                 project: str | None = None, workbook: str | None = None,
                 max_views: int = 25, include_datasources: bool = True, max_datasources: int = 10,
                 row_limit: int = 200_000):
    auth = TSC.PersonalAccessTokenAuth(token_name, token_secret, site_id=site or "")
    server = TSC.Server(server_url.rstrip("/"), use_server_version=True)
    frames, warnings = [], []
    with server.auth.sign_in(auth):
        n = 0
        for wb in TSC.Pager(server.workbooks):
            if n >= max_views:
                warnings.append(f"Stopped after {max_views} views; filter by project or workbook to load others.")
                break
            if project and (wb.project_name or "").lower() != project.lower():
                continue
            if workbook and workbook.lower() not in wb.name.lower():
                continue
            server.workbooks.populate_views(wb)
            for v in wb.views:
                if n >= max_views:
                    break
                try:
                    server.views.populate_csv(v)
                    raw = b"".join(v.csv)
                    df = pd.read_csv(io.BytesIO(raw)).head(row_limit)
                    kind = getattr(v, "sheet_type", None) or "view"
                    frames.append((f"{wb.name} / {v.name}", df, wb.name, kind))
                    n += 1
                except Exception as e:  # noqa: BLE001
                    warnings.append(f"View '{wb.name} / {v.name}' skipped: {e}")
        if include_datasources:
            f2, w2 = _vds_frames(server, max_datasources, row_limit, project)
            frames += f2
            warnings += w2
    if not frames:
        warnings.append("Signed in, but no view data could be read. Check the PAT's site and permissions.")
    return frames, warnings, {"server": server_url, "site": site}
