"""Any HTTP(S) data endpoint: a CSV link (e.g. a published Google Sheet), or a JSON REST API."""
from __future__ import annotations

import io

import httpx
import pandas as pd

from .files import _json_to_df


def load_url(url: str, name: str | None = None, headers: dict | None = None, row_limit: int = 500_000):
    r = httpx.get(url, headers=headers or {}, timeout=60, follow_redirects=True)
    r.raise_for_status()
    ctype = r.headers.get("content-type", "").lower()
    label = name or url.rstrip("/").split("/")[-1].split("?")[0] or "web_data"
    if "json" in ctype or r.text.lstrip().startswith(("{", "[")):
        df = _json_to_df(r.content)
    else:
        df = pd.read_csv(io.BytesIO(r.content), sep=None, engine="python")
    return [(label, df.head(row_limit), label, "url")], [], {"url": url.split("?")[0]}
