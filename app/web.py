"""Web app: chat UI + JSON API + MCP endpoint, all in one service.

    uvicorn app.web:app --reload --port 8000
    open http://localhost:8000          (chat UI)
    MCP clients connect to http://localhost:8000/mcp

Set INSIGHT_API_KEY to require an 'x-api-key' header (or ?key=) on /api and /mcp.
"""
from __future__ import annotations

import contextlib
import os
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .core import get_app
from .mcp_server import mcp, transport_security

STATIC = Path(__file__).parent / "static"
API_KEY = os.environ.get("INSIGHT_API_KEY")

mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", transport_security=transport_security(),
                                  host="0.0.0.0")


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    get_app()  # load all sources at startup
    async with mcp.session_manager.run():
        yield


app = FastAPI(title="Insight Engine", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def api_key_guard(request: Request, call_next):
    path = request.url.path
    if API_KEY and (path.startswith("/api") or path.startswith("/mcp")):
        given = request.headers.get("x-api-key") or request.query_params.get("key")
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            given = given or auth[7:]
        if given != API_KEY:
            return JSONResponse({"error": "invalid or missing API key"}, status_code=401)
    return await call_next(request)


class Question(BaseModel):
    question: str
    dataset: str | None = None


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
def health():
    return {"status": "ok", "sources": get_app().store.source_status}


@app.get("/api/datasets")
def datasets():
    return get_app().list_datasets()


@app.get("/api/datasets/{name}")
def describe(name: str):
    try:
        return get_app().describe(name)
    except KeyError:
        raise HTTPException(404, f"Unknown dataset {name}")


@app.post("/api/ask")
def ask(q: Question):
    try:
        return get_app().ask(q.question, q.dataset)
    except KeyError as e:
        raise HTTPException(400, str(e))


@app.get("/api/insights")
def insights(dataset: str | None = None):
    return get_app().overview(dataset)


@app.get("/api/suggestions")
def suggestions(dataset: str | None = None):
    return get_app().questions.suggestions(dataset)


@app.post("/api/upload")
async def upload(file: UploadFile = File(...)):
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(400, "Upload a .csv file")
    content = await file.read()
    if len(content) > 50 * 1024 * 1024:
        raise HTTPException(413, "File too large (max 50 MB)")
    name = Path(file.filename).stem
    try:
        return get_app().add_csv(name, content)
    except Exception as e:
        raise HTTPException(400, f"Could not read CSV: {e}")


app.mount("/static", StaticFiles(directory=STATIC), name="static")

# MCP endpoint at /mcp (mounted last so the routes above win)
app.mount("/", mcp_app)
