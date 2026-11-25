# Insight Engine

Ask business questions in plain English and get ranked insights with charts. **No LLM inside**: every answer comes from statistics, rules and sentence templates. Other apps and AI assistants can use it through the built-in **MCP server**.

```
 Data sources ──► DuckDB ──► Question engine ──► Insight engine ──► Answer
 (CSV, SQL,        (one        (rules + fuzzy      (8 statistical      (sentences +
  REST, other      place for    matching +          checks, scored      charts + JSON)
  MCP servers)     all data)    time phrases)       and ranked)            │
                                                                           ├─► Web chat UI
                                                                           ├─► REST API
                                                                           └─► MCP tools
```

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/generate_sample_data.py                  # sample coffee/FMCG sales data
uvicorn app.web:app --reload --port 8000
```

Open http://localhost:8000. The page starts with an automatic overview; then try:

- *Why did revenue fall in East last quarter?*
- *Top 5 customers by revenue this year*
- *Any unusual spikes in sales?*
- *Forecast cold brew units for the next 3 months*
- *Compare sales by region this year vs last year*
- *Are we on track against target last quarter?*

Run the tests: `pytest -q`. They check that the engine finds the patterns planted in the sample data (East drop, 9 Sep spike, growth trend, Cold Brew seasonality, customer concentration).

## Project layout

| Path | What it does |
|---|---|
| `app/connectors.py` | Loads data from CSV, SQL databases, REST APIs and **other MCP servers** |
| `app/store.py` | Puts every source into DuckDB as a table |
| `app/semantic.py` | Metric and dimension definitions with synonyms; auto-builds them for uploaded CSVs |
| `app/timeparse.py` | "last quarter", "Q2 2026", "last 30 days", "this year vs last year" → date ranges |
| `app/question_engine.py` | Question → plan (intent, metric, group by, filters, period). Logs unclear questions |
| `app/insight_engine.py` | The 8 checks, scoring and ranking |
| `app/formatting.py` | ₹ / L / Cr formatting and sentence helpers |
| `app/core.py` | Ties it together: `ask()`, `overview()`, `run_metric()` |
| `app/mcp_server.py` | MCP tools |
| `app/web.py` | Chat UI, REST API and `/mcp` endpoint in one service |
| `config/sources.yaml` | Your data sources |
| `config/semantic/*.yaml` | One file per dataset: metrics, dimensions, synonyms, targets |

## How the insight engine works

Each check answers one simple question:

| Check | Question | Method |
|---|---|---|
| `change` | What happened? | This period vs previous; flags it as seasonal if the same move happened a year earlier |
| `drivers` | Why? | Splits the change by every dimension, finds the segment that moved out of proportion; says when a change is broad-based; names the biggest segment pulling the other way |
| `anomaly` | Anything strange? | Robust z-score (median + MAD) on daily values, adjusted for weekday patterns; names the segment behind the spike |
| `trend` | Which way is it going? | Linear regression on monthly totals; only reports it if p < 0.05 |
| `top_bottom` | Who matters most? | Ranking + share of total + top-3 concentration risk |
| `forecast` | What's next? | Holt-Winters exponential smoothing; with 15–23 months and a repeating yearly shape, uses last year's months × recent growth |
| `compare` | How do segments compare? | % change per segment, best vs worst |
| `target` | Are we on track? | Actual vs a target table from **another source**, pro-rated for partial months |

Every finding gets `score = impact × confidence × novelty`. The check that directly answers the question gets a boost, one insight per type is kept, and the top 4 are returned.

## Connecting your own data

1. Add the source in `config/sources.yaml` (`csv`, `sql`, `rest` or `mcp`, with `${ENV_VARS}` for secrets).
2. Add `config/semantic/<dataset>.yaml`: list your metrics (column + `sum`/`mean`/`count`), dimensions, and the words your users say for each (`synonyms`). This is what makes questions work.
3. Restart.

Or just **upload a CSV** in the UI: the engine detects the date column, numeric metrics and text dimensions automatically.

The `mcp` source type pulls rows from another MCP server's tool, so this engine can sit on top of other MCP servers (Salesforce, inventory, etc.) and combine their data.

## Using the MCP server

Tools: `ask`, `get_insights`, `list_datasets`, `describe_dataset`, `run_metric`, `list_sources`.

**Remote (HTTP):** the web app already serves MCP at `http://<host>/mcp`. Add it as a remote/custom connector in any MCP client.

**Claude Desktop (local, stdio):** copy `examples/claude_desktop_config.json` into your Claude Desktop config and fix the paths.

**Standalone:** `python run_mcp.py --http` → `http://127.0.0.1:8001/mcp`.

The engine itself never calls an LLM. If an AI assistant connects through MCP, it only sends the question and reads back the engine's answer.

## REST API

| Method | Path | Body / params |
|---|---|---|
| POST | `/api/ask` | `{"question": "...", "dataset": "sales"}` |
| GET | `/api/insights` | `?dataset=sales` |
| GET | `/api/datasets`, `/api/datasets/{name}` | |
| GET | `/api/suggestions` | |
| POST | `/api/upload` | multipart CSV file |
| GET | `/health` | |

## Deploy on Render

`render.yaml` is included: connect the repo as a Blueprint, or create a Web Service with

- Build: `pip install -r requirements.txt && python scripts/generate_sample_data.py`
- Start: `uvicorn app.web:app --host 0.0.0.0 --port $PORT`

Environment variables:
- `INSIGHT_API_KEY`: if set, `/api` and `/mcp` need an `x-api-key` header, `Authorization: Bearer <key>`, or `?key=` (open the UI as `https://<host>/?key=<key>`).
- `ALLOWED_HOSTS`: your Render hostname (e.g. `insight-engine.onrender.com`) to switch on MCP's host checking.

Uploaded CSVs live in memory and disappear on restart; put permanent data in `sources.yaml`.

## Extending it

- **New check:** write `def detect_x(c: Context) -> list[Insight]` in `insight_engine.py`, add it to `DETECTORS` and to the intents in `INTENT_DETECTORS`.
- **New question type:** add a regex to `INTENT_RULES` in `question_engine.py`.
- **Better understanding over time:** read `data/unparsed_questions.log` and add the missing words as synonyms. Once there are a few hundred logged questions, you can train a small classifier on them (e.g. scikit-learn TF-IDF + logistic regression) to replace the intent rules. That is still your own model, not an LLM.

## Limits (by design, no LLM)

- It understands questions built from known words: metrics, dimensions, values, time phrases and intent keywords. Unusual phrasing falls back to an overview plus suggested questions.
- One metric per question; joins across datasets are limited to the target check.
- "Why" means statistical attribution (which segment changed), not business causes outside the data.
