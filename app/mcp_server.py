"""MCP server: lets any MCP client (Claude Desktop, Cursor, agents) use the insight engine.

Run on its own:
    python -m app.mcp_server                 # stdio, for Claude Desktop
    python -m app.mcp_server --http          # streamable HTTP on http://127.0.0.1:8001/mcp

The web app (app/web.py) also serves the same tools at /mcp.
"""
from __future__ import annotations

import argparse
import os

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from .core import get_app

mcp = MCPServer(
    name="insight-engine",
    title="Insight Engine",
    instructions=(
        "Statistical insight engine over business data. No LLM inside: answers come from statistics. "
        "Call list_datasets first, then ask(question) for plain-English questions, or run_metric for exact numbers. "
        "Questions work best with a metric, an optional segment and a time period, e.g. "
        "'Why did revenue drop in East last quarter?'."
    ),
    version="1.0.0",
)


@mcp.tool()
def ask(question: str, dataset: str | None = None) -> dict:
    """Answer a business question in plain English with ranked insights.

    Examples: "Why did sales drop last quarter?", "Top 5 customers this year",
    "Any unusual spikes in revenue?", "Forecast units for the next 3 months".
    Returns a short answer, ranked insights with evidence numbers and chart data,
    and how the question was understood.
    """
    return get_app().ask(question, dataset)


@mcp.tool()
def get_insights(dataset: str | None = None) -> dict:
    """Automatic overview: the most important things happening in a dataset right now."""
    return get_app().overview(dataset)


@mcp.tool()
def list_datasets() -> list[dict]:
    """List the datasets available, with their metrics, dimensions and date range."""
    return get_app().list_datasets()


@mcp.tool()
def describe_dataset(dataset: str) -> dict:
    """Metrics, dimensions (with sample values) and example questions for one dataset."""
    return get_app().describe(dataset)


@mcp.tool()
def run_metric(metric: str, dataset: str | None = None, group_by: str | None = None,
               filters: dict[str, list[str]] | None = None, period: str | None = None) -> dict:
    """Get an exact number, optionally split by a dimension.

    period accepts phrases like "last quarter", "Q2 2026", "last 30 days", "2025".
    filters example: {"region": ["East"], "channel": ["Online"]}
    """
    return get_app().run_metric(metric, dataset, group_by, filters, period)


@mcp.tool()
def list_sources() -> dict:
    """Show which data sources are connected and whether they loaded."""
    return get_app().store.source_status


def transport_security() -> TransportSecuritySettings:
    """Allowed hosts come from ALLOWED_HOSTS (comma-separated), e.g. 'myapp.onrender.com'."""
    hosts = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
    if hosts:
        return TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                         allowed_hosts=hosts + [f"{h}:*" for h in hosts],
                                         allowed_origins=[f"https://{h}" for h in hosts])
    return TransportSecuritySettings(enable_dns_rebinding_protection=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Insight Engine MCP server")
    parser.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()
    get_app()  # load data before the first request
    if args.http:
        import uvicorn

        app = mcp.streamable_http_app(transport_security=transport_security(), host=args.host)
        uvicorn.run(app, host=args.host, port=args.port)
    else:
        mcp.run("stdio")


if __name__ == "__main__":
    main()
