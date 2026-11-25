"""Entry point for MCP clients that launch a script by path (e.g. Claude Desktop).

    python /full/path/to/insight-engine/run_mcp.py            # stdio
    python /full/path/to/insight-engine/run_mcp.py --http     # http://127.0.0.1:8001/mcp
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.mcp_server import main  # noqa: E402

if __name__ == "__main__":
    main()
