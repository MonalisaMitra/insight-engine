# Insight Engine

Ask questions about your data in plain English and get answers with KPIs, charts and Pulse-style insights (what changed, why, and what's unusual). It needs **no LLM**: the language understanding is Insight Engine's own machine-learning model, trained from scratch at startup. An optional AI layer (Ollama Cloud, Qwen…) adds AI summaries and chat (see *Optional AI layer*).

```
"how are sales doing?"            "top 5 customers by profit in 2024"    "compare sales_india vs sales_us revenue"
"why did revenue drop last month" "forecast sales for next 6 months"     "summarize the Sales Overview dashboard"
```

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py                                           # → http://localhost:8000
pytest -q                                               # needs: pip install -r requirements-dev.txt
```

On first start, a demo retail database is registered as a normal connection, so you can start asking straight away. Set `IE_LOAD_DEMO=0` to start empty.

## What's in the app

| Area | Features |
|---|---|
| **Top bar** | Ask · Metrics · Library · Schedules · Connections. The data-scope pill ("All data · your access applied") picks which connections chat uses. Dark mode toggle. Profile avatar (your name appears as *Created by*). |
| **Ask** | Chat with history kept in the browser (new chat, reopen, delete). Tables-in-scope sidebar to pin a table. Follow-up questions. |
| **Answer actions** | Time elapsed · **Save to library** · **Send on a schedule** · **Download** (PNG, PDF, CSV, Excel) · **Share** (public read-only link) · 👍 / 👎 (thumbs-up teaches the model; thumbs-down opens *Fix interpretation*) · 🔊 read aloud |
| **Pulse insights** | Metric tile with period-over-period change and sparkline, an *Insights summary*, and ranked cards: drivers/detractors, unusual change, record high/low, trend change, top contributors, concentration risk |
| **Metrics** | Every measure with a date becomes a Pulse-style metric card. Switch the time grain (day to year) and compare with the previous period or last year. |
| **Library** | Saved answers. *Refresh* re-runs the question on the latest data. |
| **Schedules** | Hourly / daily / weekly / monthly re-runs. Each result is stored and e-mailed when SMTP is configured. Run now, pause, view last result. |
| **Connections** | **Connection History** (search, source-type filter, created-between dates, *Use for chat* toggle, edit, reload, delete). **Add connection ▾ → Single Database** opens the wizard; **→ Multiple Database** lets you tick 2+ connections and combine them. |

### Data Connection Wizard (4 steps)

1. **Connect — source & credentials.** Tabs:
   * **Databases:** MySQL, PostgreSQL, Microsoft SQL Server, Oracle, AWS RDS MySQL, SQLite file, or any SQLAlchemy URL (Snowflake, BigQuery, Redshift…). *List databases on this server* finds the databases for you. *Copy from a saved connection* reuses stored credentials.
   * **File Upload:** Excel workbook (every sheet), Text/CSV/JSON, XML, Folder (all supported files inside), PDF (tables are extracted), Parquet, SharePoint folder (Microsoft Graph, app registration with `Sites.Read.All`), Web/API URL.
   * **MCP:** Tableau (PAT; views + published data sources via VizQL Data Service) and Salesforce (username + password + security token, or instance URL + access token; sObjects become tables).

   *Test & continue* checks the connection before you move on.
2. **Select objects — narrow the scope.** Search, filter by kind, select all or clear.
3. **Rules — teach the context.** A business glossary ("turnover" → revenue), calculated fields (`margin = revenue - cost`), data filters (`status != Cancelled`), metric direction (higher or lower is better, which drives green/red), and notes.
4. **Review & save — confirm and go live.** Optionally switch on *Use for chat* straight away.

**Multi DB connections** query their member connections together. Tables with the same name and mostly the same columns are stacked into `<table> (all sources)` with a `source_database` column, so "compare sales_india vs sales_us revenue" works.

## How the language model works (no LLM)

1. **Entity extraction:** tables, columns (plus glossary rules and synonyms), values, dates ("last 3 months", "Q4 2024"), top-N, numeric conditions, aggregation words. Fuzzy matching handles typos.
2. **Delexicalisation:** `"top 5 customers by profit in the west"` → `"top NUM DIM by MEASURE in the VALUE"`, so the model works on any schema.
3. **Intent model:** TF-IDF (word + character n-grams) and logistic regression over 14 intents, trained on about 4,700 generated questions. It retrains on every 👍 and *Fix interpretation*.
4. **Planner + analytics:** pandas and scikit-learn (regression, random-forest drivers, isolation forest, backtested forecasts) with template-written insights.

### Forecasts and trends (`app/analytics/forecasting.py`)

- **One-off days are taken out first.** A bulk order or data glitch is found at day level and replaced by a typical day for that weekday, so it can't bend the trend or the forecast. Spikes that recur about a year apart (Black Friday, Diwali) are seasonal and are kept.
- **Models compete on your own history.** Last value, drift, moving average, exponential smoothing, damped trend, Theta, robust growth, same period last season (× growth), 4-season average, trend + seasonal ridge and Holt-Winters each forecast the last 10 periods from the data before them. The most accurate wins, or a blend of the best three when it is about as good. The answer shows the backtested error and the runners-up.
- **Honest ranges.** The 80% range comes from the errors the chosen method actually made in the backtest.
- **Periods in progress.** "This month" gets a run-rate projection: booked so far + a typical day for each remaining weekday (forecast KPI and a Pulse *On pace for* card).
- **Robust trends.** Theil-Sen slope with a Mann-Kendall significance test, seasonal pattern removed first when strong. Pulse shows the underlying change when a one-off day distorts period-over-period.

`python tools/benchmark_forecast.py` re-runs a holdout test on the demo data (forecast error 16.8% → 15.8%; monthly 16.1% → 14.4%; monthly 80% ranges now cover 75% of outcomes instead of 57%). On data with steady growth and a one-off bulk order, error fell from 12.2% to 3.8%.

## Optional AI layer (Ollama Cloud, Qwen or any OpenAI-compatible API)

Insight Engine works without any LLM. If you set `AI_API_KEY`, `AI_BASE_URL` and `AI_MODEL` (for example Ollama Cloud: `https://ollama.com/v1` and `deepseek-v4.1-flash`), three extras switch on:

| Feature | What it does |
|---|---|
| **AI business insight** | After each answer, a ✨ AI panel gives an executive summary, recommended actions, risks to watch and questions to ask next. The AI only sees the numbers the engine already calculated and is told never to invent figures. |
| **AI fallback** | When the built-in model isn't confident, the AI rewrites the question into one the engine understands (shown as *AI rephrased your question as …*), or hands open-ended questions to AI chat. |
| **✨ AI chat** | Click **✨ AI** next to *Ask* for open-ended questions ("what should I focus on this quarter?"). The AI calls the engine (`run_analysis`) to get real numbers, then explains them. *How I worked this out* lists the analyses it ran. |

What the AI receives: table and column names, summary statistics, the most common category values, and analysis results. It doesn't receive raw tables. Keep this in mind for client data and data-residency rules.

Ollama Cloud setup: put `OLLAMA_API_KEY=<your key>` in `.env` (local) or in your host's environment settings. `AI_BASE_URL` and `AI_MODEL` default to `https://ollama.com/v1` and `deepseek-v4.1-flash`. The Ollama account needs usage credits or a plan. Without them every call returns 402, and the app shows *AI insight unavailable* with the reason. Answers still work.

`GET /api/ai/status?check=true` tests the key. `GET /api/health` shows the AI status too.

## Deploy

**Recommended: free, local Ollama.** Install Ollama, run `ollama pull qwen3:4b`, and set `AI_BASE_URL=http://localhost:11434/v1` (already in `.env.example`; no key needed; `AI_MODEL` defaults to `qwen3:4b` and is used for every job). The model picker lists the models on your computer, and Ollama's paid `:cloud` models are never used. It runs only while your computer and Ollama are on. A hosted copy (Render) can't reach `localhost`: leave AI off there, or expose your Ollama with a tunnel and set `AI_BASE_URL` to the tunnel URL + `/v1`, e.g. `ngrok http 11434 --url=<your-static-domain> --host-header="localhost:11434"`. ngrok and trycloudflare.com addresses are treated as your own Ollama; for any other address set `AI_LOCAL=1`.

**Free alternative: Google Gemini.** Set only `GEMINI_API_KEY` (from Google AI Studio). The app uses Gemini's OpenAI-compatible endpoint (`https://generativelanguage.googleapis.com/v1beta/openai`) and `gemini-3.8-flash` for every job. If `AI_API_KEY`/`OLLAMA_API_KEY` are also set, remove them or set `AI_BASE_URL` and `AI_MODEL` yourself.

**When the AI account can't be used** (bad key, no credits, rate limit), the app pauses AI calls for 10 minutes (1 minute for rate limits), shows one *AI is paused* notice with a **Retry** button, and keeps answering without AI.

### Several models, each for the job it does best

| Job | Setting | Default on Ollama Cloud |
|---|---|---|
| Routing unclear questions, start-up check | `AI_MODEL_FAST` | `gpt-oss:20b` (small, quick) |
| Business-insight panel | `AI_MODEL_INSIGHT` | same as `AI_MODEL` |
| ✨ AI chat (tool calling) | `AI_MODEL` | `deepseek-v4.1-flash` |
| 🧠 Deep analysis (up to 6 analyses, recommendations and risks) | `AI_MODEL_DEEP` | `kimi-k2.6` |
| Backups, tried in order if a model is missing or down | `AI_MODEL_FALLBACKS` | `deepseek-v4-flash,gpt-oss:20b,glm-5` |

The picker next to **✨ AI** offers *Auto* (the table above), *🧠 Deep analysis*, or any one model from the provider's live catalog (`GET /api/ai/models`, refreshed every 6 hours; models without tool calling are hidden). Each AI answer shows which model wrote it. Account problems (bad key, no credits, rate limit) stop at once instead of trying every model. Model names change: check yours with `curl -H "Authorization: Bearer $OLLAMA_API_KEY" https://ollama.com/api/tags`.

**Render:** `render.yaml` is a ready blueprint. Set `OLLAMA_API_KEY` in the Render dashboard.

**Docker (any host):**

```bash
docker build -t insight-engine .
docker run -p 8000:8000 --env-file .env -v ie-data:/app/data insight-engine   # → http://localhost:8000
```

The image contains no secrets. Pass keys at run time with `--env-file` or `-e OLLAMA_API_KEY=…`. Mount `/app/data`, or set `DATABASE_URL`, to keep connections, library and schedules across restarts.

## Configuration (environment variables)

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Where connections, library, schedules and share links are stored. The default is SQLite in `data/`. **Set a Postgres URL in production**: on Render's free plan the disk is wiped whenever the service sleeps or redeploys. |
| `IE_SECRET_KEY` | Encrypts saved credentials. Keep it stable, or saved passwords can't be decrypted. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Turns on e-mail for *Send on a schedule*. |
| `IE_PUBLIC_URL` | Link to the app included in scheduled e-mails. |
| `IE_ROW_LIMIT` | Max rows loaded per table (default 200,000). |
| `IE_LOAD_DEMO` | `1` registers the demo database on first start. |
| `OLLAMA_API_KEY` / `AI_API_KEY` | Turns on the optional AI layer (also read from `QWEN_API_KEY`, `DASHSCOPE_API_KEY`). |
| `AI_BASE_URL` | OpenAI-compatible endpoint: `https://ollama.com/v1` (Ollama Cloud) or `https://dashscope-intl.aliyuncs.com/compatible-mode/v1` (Qwen). |
| `AI_MODEL` | e.g. `deepseek-v4.1-flash` on Ollama Cloud, `qwen-plus` on Qwen. |
| `AI_MODEL_FAST`, `AI_MODEL_INSIGHT`, `AI_MODEL_DEEP`, `AI_MODEL_FALLBACKS` | Optional model per job and backup list (see *Several models*). |
| `AI_ENABLED` | `0` switches the AI layer off without removing the key. |

## Notes and limits

* **Network access:** databases must accept connections from the server's IP. For Render, add its outbound IPs to the database allow-list. Use read-only users.
* **Identity, not authentication:** the profile name/e-mail labels your work, but there is no login. Put the app behind SSO or a proxy before connecting production data.
* **Memory:** selected objects are loaded into memory, which is fine up to a few hundred thousand rows per table. For large warehouses, select views or summary tables.
* **Schedules on Render:** schedules run while the server is awake. The free plan sleeps after 15 minutes idle, so use a paid instance (or an uptime ping) for reliable schedules.


## Connector catalogue (69 sources)

Mirrors Tableau's *Connect to Data* list. Wizard tabs: **Databases · File Upload · Cloud Storage · Apps & APIs · MCP**, with search.

| Family | Connectors |
|---|---|
| MySQL protocol | MySQL, MariaDB, SingleStore, Amazon Aurora for MySQL, AWS RDS MySQL, Alibaba AnalyticDB for MySQL, Alibaba Data Lake Analytics, MongoDB BI Connector |
| PostgreSQL protocol | PostgreSQL, Amazon Redshift, Incorta, Denodo, Denodo JDBC |
| SQL Server | Microsoft SQL Server, Azure SQL Database, Azure Synapse Analytics; Google Cloud SQL (MySQL/PostgreSQL/SQL Server) |
| Native drivers | Oracle, Snowflake, Databricks, Amazon Athena, Google BigQuery (+JDBC), ClickHouse, Exasol, Firebolt, Teradata, Vertica, DuckDB/MotherDuck, MongoDB SQL Interface |
| HiveServer2 | Impala, Cloudera, Spark SQL, Kyvos, AtScale |
| HTTP / Flight | Presto, Starburst (Trino), Dremio (Arrow Flight) |
| Cloud storage | Amazon S3, Azure Data Lake Gen2, Box, Dropbox, Google Drive, OneDrive & SharePoint Online, SharePoint Lists |
| Apps & APIs | Tableau, Tableau Semantics, Salesforce, Salesforce Data Cloud, Looker, dbt Semantic Layer, Marketing Cloud Intelligence, Google Analytics 4, Esri, OData, REST API, Palantir Foundry |

## Salesforce (any org, no code changes)

Built on `simple-salesforce`, `python-dotenv` and `pandas` (`app/salesforce.py`).

* **Sign-in methods:** username + password + security token · OAuth client credentials (Connected App) · JWT bearer (certificate) · session ID / access token · "Use server .env settings".
* **Login domain** accepts `login`, `test`, `acme.my` or a full My Domain URL.
* **Discovery:** every queryable standard and custom object (`__c`) with record counts; nothing is hard-coded per org.
* **Columns** use the org's field labels; lookups become names (`AccountId` → *Account Name*); API names are added as synonyms.
* **Volume:** REST paging, switching to Bulk API 2.0 above `SF_BULK_THRESHOLD` records. Uses the newest API version the org supports.
* **.env:** copy `.env.example` to `.env` (or set the keys on Render). The app connects at start-up and loads `SF_OBJECTS` (default: common objects that hold data). Secrets stay in the environment and are never saved to the database.
* **CLI:** `python -m app.salesforce check | objects | export Account Opportunity --out exports --format csv`
