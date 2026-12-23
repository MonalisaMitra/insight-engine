# Data Insights powered by Halsa

Ask questions about your data in plain English and get answers with KPIs, charts and Pulse-style insights (what changed, why, and what's unusual). Every number is calculated by the platform's own engine and ML models. **Claude** (Anthropic) adds business insight panels, open-ended chat and the **Insights Agent**, which runs forecasting, driver, segmentation and anomaly models and writes a decision brief.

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

## Claude AI layer

Set `ANTHROPIC_API_KEY` (from console.anthropic.com → API keys) in your host's environment. **Never commit the key**: on Render add it under *Environment*; locally put it in `.env` (ignored by git). Without a key the app still works: answers come from the engine and the Insights Agent uses its built-in ML models.

| Feature | What it does |
|---|---|
| **AI business insight** | Under each answer: executive summary, recommended actions, risks and next questions. Claude sees only the numbers the engine already calculated and is told never to invent figures. |
| **AI fallback** | When the built-in intent model isn't confident, Claude rewrites the question into one the engine understands, or hands it to Claude chat. |
| **Claude chat** | Click **Claude** in the composer for open-ended questions. Claude calls the engine (`run_analysis` tool) for real numbers. *Deep analysis* in the model picker runs up to 6 analyses. |
| **Insights Agent** | The **Agent** tab. Claude plans an investigation, calls the ML toolkit below and submits a structured brief: headline, executive summary, KPIs, findings ranked by impact, decisions (priority, owner, expected impact), risks, next questions, the models used and their held-out accuracy. Each step shows live. |

| Job | Setting | Default |
|---|---|---|
| Routing unclear questions | `CLAUDE_MODEL_FAST` | `claude-haiku-5-5` |
| Business-insight panel | `CLAUDE_MODEL_INSIGHT` | `claude-sonnet-5-5` |
| Claude chat (tool use) | `CLAUDE_MODEL` | `claude-sonnet-5-5` |
| Deep analysis | `CLAUDE_MODEL_DEEP` | `claude-sonnet-5-5` |
| Insights Agent | `CLAUDE_MODEL_AGENT` | `claude-sonnet-5-5` (finishes within a minute) |
| Backups if a model is unavailable | `CLAUDE_MODEL_FALLBACKS` | `claude-sonnet-5-5,claude-haiku-5-5` |

If the account can't be used (bad key, no credit, rate limit) the app pauses Claude for 10 minutes (1 minute for rate limits), shows one *Claude is paused* notice with **Retry**, and keeps answering without it. `GET /api/ai/status?check=true` tests the key.

What Claude receives: table and column names, summary statistics, common category values, and analysis/model results. It never receives raw tables.

### ML toolkit (`app/analytics/ml.py`) — the right model for each kind of data

| Data | Model | Validation |
|---|---|---|
| Numeric target (profit, revenue) | Ridge vs Random Forest vs Gradient Boosting; best kept; drivers ranked by permutation importance, with direction of effect | 3-fold cross-validated R², importance on a 25% hold-out |
| Outcome category (Won/Lost, churned) | Logistic vs Random Forest vs Gradient Boosting (class-balanced) | balanced accuracy |
| Customers / accounts / products | RFM (recency, frequency, value) or behaviour features → K-Means, number of segments chosen by silhouette; value concentration | silhouette score |
| Time series | backtested tournament: exponential smoothing, Theta, Holt-Winters, seasonal ridge, blends; one-off spikes removed | WAPE on the last 10 periods, empirical 80% ranges |
| Anomalies | robust z-score against a rolling median (periods) + Isolation Forest (records) | — |
| Data health | completeness, duplicates, date coverage | — |

Sampling keeps training to a few seconds on a small host (Render's free plan).

### Predictions (`app/analytics/predict.py`, the **Predict** page)

| Section | What it predicts / finds | Model and validation |
|---|---|---|
| Forecasts | every metric, next 3 periods with 80% ranges | backtested model tournament; accuracy badge from backtest error |
| Customer outlook | expected spend per customer next 90 days; chance of going quiet (when churn happens in the data); slowing accounts vs their usual pace | features as of a past cut-off, labelled by what happened next; gradient boosting / linear vs run-rate baselines, best on backtest; ROC AUC for churn |
| What-if simulator | effect on profit (or any measure) of changing a lever, e.g. discount −5 points | gradient boosting, cross-validated R² |
| Why it changed | latest month vs previous month and same month last year: more/fewer orders vs bigger/smaller orders, biggest movers | exact decomposition |
| Where money is lost | loss-making segments (1- and 2-way combinations), profit by discount band | segment scan |

API: `GET /api/predict/forecasts`, `/api/predict/customers`, `/api/predict/growth`, `/api/predict/leaks`, `GET|POST /api/predict/whatif`. The agent has the same tools.

### Insights Agent API

`POST /api/agent/run {"question": "optional decision you're facing"}` → `{"job_id"}`, then poll `GET /api/agent/jobs/{job_id}` for `steps` and, when `status` is `done`, the `result` brief.

## Accounts, roles and sharing

Until an admin exists the app is open to anyone with the link. To secure it, open **Admin → Secure this workspace**:

1. Enter the first admin's name and e-mail and click **Generate setup code**. The app creates a fresh 8-digit code that
   works once, expires after 15 minutes and allows 5 tries. It is e-mailed if the address is listed in `IE_ADMIN_EMAILS`
   and `SMTP_*` is set; otherwise it is written to the server log (Render → your service → Logs, search for "SETUP CODE").
   Either way only someone who runs the deployment can read it.
2. Enter the code. The admin gets a one-time link, creates their own password, and from then on everyone signs in.

Security: passwords need 12+ characters with mixed case and a number and may not be common ones; they are hashed with
scrypt (older hashes are upgraded at the next sign-in). Sign-in locks an e-mail for 15 minutes after repeated misses,
writes from other websites are refused, and the app sends standard security headers.

- **Roles**: Admin (everything plus the admin panel), Editor (manage connections and schedules), Viewer (ask and analyse only).
- **Data access**: each person sees all connections or only the ones ticked under Admin → Data access.
- **Invites**: Admin → Invite people creates a one-time link (valid 7 days). If `SMTP_*` is set it is also e-mailed.
- **Sharing**: Share on any answer sends it to colleagues (they find it under Library → Shared with me) or creates a
  read-only public link, if Admin → Sharing allows it.
- **Activity**: sign-ins, invites, role changes and shares are logged under Admin → Activity.

Accounts live in the app database. On Render's free plan the default SQLite file is wiped on every restart, so set
`DATABASE_URL` to a Postgres database (Neon and Supabase have free tiers) to keep people and shared insights.

## Streaming answers

`POST /api/ask/stream` and `POST /api/ai/summary/stream` return Server-Sent Events: `step` and `analysis` as Claude
runs each analysis, `token` for its words as they are written, `partial` for the insight panel (headline first, then
each card), then `done` with the same payload as the non-streaming endpoint. The browser falls back to the plain
endpoints automatically if a stream can't be opened.

## Connectors

The wizard shows 10 connectors, each with its logo: **Salesforce, Salesforce Data Cloud, Tableau, Power BI, Excel, CSV, Oracle, SAP HANA, Microsoft SQL Server, Snowflake**. The others in the code stay available for saved connections; change the list with `IE_CONNECTORS=salesforce,tableau,...` (at most 10).

* **Power BI** (`app/powerbi.py`): Microsoft Entra app (service principal) or an access token. Allow service principals in the Power BI admin portal and add the app to the workspace. Tables of each semantic model are read with DAX (`EVALUATE TOPN(...)`, up to 100,000 rows per table).
* **SAP HANA**: HANA Cloud, SAP Datasphere database users and on-premise HANA via `hdbcli` + `sqlalchemy-hana`.

## Deploy

**Render:** `render.yaml` is a ready blueprint. Add `ANTHROPIC_API_KEY` under *Environment* in the Render dashboard (and `DATABASE_URL` for persistence).

**Docker (any host):**

```bash
docker build -t data-insights .
docker run -p 8000:8000 --env-file .env -v ie-data:/app/data data-insights   # → http://localhost:8000
```

The image contains no secrets. Pass keys at run time.

## Configuration (environment variables)

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Where connections, library, schedules and share links are stored. The default is SQLite in `data/`. **Set a Postgres URL in production**: on Render's free plan the disk is wiped whenever the service sleeps or redeploys. |
| `IE_SECRET_KEY` | Encrypts saved credentials. Keep it stable, or saved passwords can't be decrypted. |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Turns on e-mail for *Send on a schedule*. |
| `IE_ADMIN_EMAILS` | Owner addresses or `@domains` (comma-separated). Only these can set up the first admin, and setup codes are e-mailed to them. |
| `IE_PUBLIC_URL` | Link to the app included in scheduled e-mails. |
| `IE_ROW_LIMIT` | Max rows loaded per table (default 200,000). |
| `IE_LOAD_DEMO` | `1` registers the demo database on first start. |
| `ANTHROPIC_API_KEY` | Turns on Claude (insights, chat, Insights Agent). Set it in the host's environment only. |
| `CLAUDE_MODEL`, `CLAUDE_MODEL_FAST`, `CLAUDE_MODEL_INSIGHT`, `CLAUDE_MODEL_DEEP`, `CLAUDE_MODEL_AGENT`, `CLAUDE_MODEL_FALLBACKS` | Model per job (see *Claude AI layer*). |
| `AI_ENABLED` | `0` switches Claude off without removing the key. |
| `IE_CONNECTORS` | Comma-separated connector ids shown in the wizard (max 10). |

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

## Private spaces, workspaces and unified sources

**Private by default.** Connections, saved answers, schedules, chat memory and agent runs belong to one person. While accounts are
off, a person is a browser profile (a server-signed, http-only cookie plus the e-mail under *Your profile*), so typing somebody
else's e-mail elsewhere shows nothing of theirs. The same person on a second device needs a workspace invite or an account.
Keep `IE_SECRET_KEY` stable: changing it gives every browser a new, empty profile.

**Workspaces** (avatar → Workspaces). Everyone the owner adds, by one-time invite link or from the accounts list, shares the
workspace's connections, saved answers and schedules. Editors can change them; viewers can ask and analyse. When an admin has set up
accounts, their team workspace works as before, with roles and data access. Rules live in `app/spaces.py`; code outside a request
sees nothing unless it says on whose behalf it runs (`spaces.acting_as`).

**Unified sources** (Connections → Add connection → Unified source). Join loaded tables from any connections, with suggested
matches and a preview. The result is an ordinary table for chat, metrics, predictions and the agent, and is rebuilt when a member
reloads. "Keep totals right" counts an amount once when a row matches several others (`app/unified.py`). Limit: `IE_UNIFIED_MAX_CELLS`.

**Memory.** A space is loaded when somebody opens it. When memory runs short, spaces idle for ten minutes are unloaded and reload on
their owner's return; a load that would not fit is refused with a message instead of crashing the app. `IE_MEMORY_MB` overrides the limit.

## Signing in to Tableau and Salesforce

**Tableau Cloud:** choose Tableau, then *Sign in with Tableau*. Nothing to set up: the app signs in through Tableau's hosted MCP
service (`https://mcp.tableau.com`) and identifies itself with `/oauth/client.json`. It needs a public https address, so on a local
copy or for Tableau Server choose *Use an access token*. Reads published data sources and views (up to `TABLEAU_ROW_LIMIT`, 50,000 rows each). A data source above
`TABLEAU_MAX_CELLS` (400,000 = rows x columns, sized for a 512 MB server) is loaded as a summary: exact totals by date and the broader
dimensions, without the finest detail such as order numbers. Raise both on a larger server.

**Salesforce / Data Cloud:** choose Salesforce, then *Sign in with Salesforce*. Each org needs one External Client App, once:

1. Setup → External Client App Manager → New External Client App → Enable OAuth.
2. Callback URL: `https://<your-host>/oauth/callback`. Scopes: `api`, `refresh_token` (for Data Cloud also `cdp_query_api`).
3. Paste its Consumer Key and Secret into the wizard, or set `SF_OAUTH_CLIENT_ID` and `SF_OAUTH_CLIENT_SECRET` on the host so they survive restarts.

Username + password + security token still works where the org allows it, but Salesforce retires that login in Summer '27 and
new orgs have it off. Tokens are encrypted in the app database, renewed automatically, and removed when the connection is deleted.
Code: `app/oauth_connect.py`, `app/tableau_cloud.py`, `static/connect.js`.

## Salesforce (any org, no code changes)

Built on `simple-salesforce`, `python-dotenv` and `pandas` (`app/salesforce.py`).

* **Sign-in methods:** username + password + security token · OAuth client credentials (Connected App) · JWT bearer (certificate) · session ID / access token · "Use server .env settings".
* **Login domain** accepts `login`, `test`, `acme.my` or a full My Domain URL.
* **Discovery:** every queryable standard and custom object (`__c`) with record counts; nothing is hard-coded per org.
* **Columns** use the org's field labels; lookups become names (`AccountId` → *Account Name*); API names are added as synonyms.
* **Volume:** REST paging, switching to Bulk API 2.0 above `SF_BULK_THRESHOLD` records. Uses the newest API version the org supports.
* **.env:** copy `.env.example` to `.env` (or set the keys on Render). The app connects at start-up and loads `SF_OBJECTS` (default: common objects that hold data). Secrets stay in the environment and are never saved to the database.
* **CLI:** `python -m app.salesforce check | objects | export Account Opportunity --out exports --format csv`
