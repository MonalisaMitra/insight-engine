"""Connectors: pull data from different places into pandas DataFrames.

Every connector returns a DataFrame; the store then loads it into DuckDB,
so all sources can be queried and joined in one place.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pandas as pd

from .config import BASE_DIR

_ENV = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _expand(value: Any) -> Any:
    """Replace ${VAR} with environment variables (recursively)."""
    if isinstance(value, str):
        return _ENV.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


def load_csv(cfg: dict) -> pd.DataFrame:
    path = Path(cfg["path"])
    if not path.is_absolute():
        path = BASE_DIR / path
    return pd.read_csv(path)


def load_sql(cfg: dict) -> pd.DataFrame:
    try:
        from sqlalchemy import create_engine
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("pip install sqlalchemy plus your DB driver to use sql sources") from e
    engine = create_engine(cfg["url"])
    with engine.connect() as conn:
        return pd.read_sql(cfg["query"], conn)


def load_rest(cfg: dict) -> pd.DataFrame:
    import httpx

    resp = httpx.get(cfg["url"], headers=cfg.get("headers"), params=cfg.get("params"), timeout=60)
    resp.raise_for_status()
    data = resp.json()
    if cfg.get("records_key"):
        data = data[cfg["records_key"]]
    return pd.json_normalize(data)


async def load_mcp_async(cfg: dict) -> pd.DataFrame:
    """Call a tool on another MCP server and turn its JSON result into rows."""
    from mcp.client.client import Client

    async with Client(cfg["url"]) as client:
        result = await client.call_tool(cfg["tool"], cfg.get("args") or {})
    if getattr(result, "structured_content", None):
        data = result.structured_content
        if isinstance(data, dict) and "result" in data:
            data = data["result"]
    else:
        text = "".join(getattr(c, "text", "") for c in result.content)
        data = json.loads(text)
    if isinstance(data, dict):
        data = data.get(cfg.get("records_key", "rows"), data)
    return pd.json_normalize(data)


def load_mcp(cfg: dict) -> pd.DataFrame:
    import anyio

    return anyio.run(load_mcp_async, cfg)


LOADERS = {"csv": load_csv, "sql": load_sql, "rest": load_rest, "mcp": load_mcp}


def load_source(cfg: dict) -> pd.DataFrame:
    cfg = _expand(cfg)
    kind = cfg.get("type", "csv")
    if kind not in LOADERS:
        raise ValueError(f"Unknown source type '{kind}'. Use one of {list(LOADERS)}")
    return LOADERS[kind](cfg)
