# Insight Engine

Ask questions about your data in plain English and get answers with KPIs, charts and written insights. It **does not use an LLM**. The language understanding is Insight Engine's own machine-learning model, trained from scratch at startup in about 2 seconds on a CPU.

```
"top 5 customers by profit in 2024"   "sales trend by region"     "2024 vs 2025 revenue"
"which month had the highest sales"   "what drives profit?"        "any anomalies in orders?"
"forecast sales for next 6 months"    "summarize the Sales Overview dashboard"
```

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py                                          # or: uvicorn app.main:app --reload
```

Open **http://localhost:8000**. A demo retail database (orders, marketing spend, regional targets) loads automatically, so you can start asking straight away. To start empty, set `IE_LOAD_DEMO=0`.

Run the tests with `pytest -q`. There are 27 end-to-end tests, including a mocked Tableau Cloud.

---

## Connecting data

Use **＋ Connect data** in the sidebar.

| Source | What to enter | Notes |
|---|---|---|
| **Database: single** | One SQLAlchemy URL | PostgreSQL, MySQL, SQL Server, SQLite, Snowflake, BigQuery, Redshift, Oracle. Install the driver listed in `requirements.txt`. You can limit it to certain tables or use a custom SQL query. |
| **Database: multiple** | Several URLs (one per line, engines can be mixed), **or** one server URL + *Find databases* | Discovery works on PostgreSQL, MySQL/MariaDB, SQL Server, Snowflake and Redshift. Tables are named `database.table` and grouped per database. With *Combine* on, tables that share a name and columns across databases are stacked into `table (all databases)` with a `source_database` column, so you can ask "compare sales_india vs sales_us revenue". |
| **File upload** | CSV, TSV, Excel (every sheet), JSON, Parquet | An Excel workbook becomes a *group*, so you can ask "summarize the Coffee Dashboard file". |
| **Web / API** | A CSV or JSON URL | Works with published Google Sheets (`…/export?format=csv`) and REST endpoints. An optional auth header is supported. |
| **Tableau Cloud / Server** | Server URL, site, Personal Access Token | See below. |

**Tableau Cloud setup**
1. In Tableau Cloud: avatar → **My Account Settings** → **Personal Access Tokens** → create one.
2. Server URL is the start of your Tableau address, e.g. `https://prod-apnortheast-a.online.tableau.com`. Site is the part after `/site/` in your browser URL.
3. Insight Engine downloads the underlying data of each view (the same data as *Download → Data*). Each view becomes a table and each workbook becomes a group, so "summarize the Superstore dashboard" summarises every view in it.
4. Optionally, it also queries **published data sources** through the VizQL Data Service (Tableau Cloud / Server 2025.1+). If your site has this disabled, they are skipped with a warning.
5. The token is kept only in server memory and is never sent back to the browser.

Loaded tables are held in memory (pandas). The default row cap is 200k per table; change `row_limit` in the connector calls.

---

## Pulse-style insights

Every answer about a measure gets a **Pulse block**, modelled on Tableau Pulse / Tableau Next:

* **Metric tile**: the current period-to-date value, the change vs the previous period (or the same period last year), coloured good/bad by the metric's direction (costs and discounts are "lower is better"), with a sparkline.
* **Insights summary**: a short story of what changed, why it changed, and what is notable.
* **Ranked insight cards**, each with its own chart:

| Card | What it detects |
|---|---|
| Period over period change | current vs previous period / year ago, with like-for-like dates when the period is still in progress |
| Top drivers / Top detractors | which dimension values explain the change (with offsetting moves called out) |
| Unusual change | the latest period sits outside the range the recent trend predicts |
| Record high / Record low | the best or worst period on record |
| Trend change / Current trend | slope of the last 6 periods vs the 6 before |
| Top contributors | who makes up the current value |
| Concentrated contribution | one segment is more than half of the metric |
| Biggest movers | for averages and rates (changes shown in percentage points) |

The **Metrics** tab is a Pulse-style home page: every measure with a date becomes a metric card. You can switch the time grain (day to year) and the comparison (previous period / same period last year), and click any card for the full set of insights, the history chart and follow-up questions.

## Chat history

Chats are listed in the sidebar and saved **in your browser** (localStorage). They survive page reloads and server redeploys, and nobody else using the same deployment can see them, because the app has no login. *New chat* starts a fresh conversation; ✕ deletes one; *Clear* deletes all.

## How it works (no LLM)

```
question ──► 1. Entity extraction ──► 2. Delexicalisation ──► 3. Intent model ──► 4. Planner ──► 5. Analytics + NLG ──► charts & insights
```

1. **Entity extraction** (`app/nlu/entities.py`) finds tables and dashboards, columns (with synonyms such as *revenue → sales*), category values (*West*, *Furniture*), years, date phrases (*last 3 months*, *Q4 2024*, *this year*), top-N numbers, numeric conditions (*sales above 5000*), aggregation words and time grains. Fuzzy matching (RapidFuzz plus a transposition-aware edit distance) handles typos like *revnue by regoin*.
2. **Delexicalisation** replaces schema words with placeholders:
   `"top 5 customers by profit in the west"` → `"top NUM DIM by MEASURE in the VALUE"`.
   Because of this, the model works on any schema it has never seen.
3. **Intent model** (`app/nlu/intent_model.py`): word 1–3-grams plus character 2–5-grams with TF-IDF, fed to a logistic-regression classifier over 14 intents. It is trained on about 4,800 synthetic questions generated from templates (`training_data.py`).
4. **Planner** (`parser.py`) combines the intent with the entities, applies sanity rules (e.g. no date column means no trend; rates are averaged, never summed) and keeps **conversation memory**, so *"now by category"*, *"what about profit"* and *"only for 2024"* work as follow-ups.
5. **Analytics** (`app/analytics/engine.py`) computes the answer with pandas and scikit-learn and writes the narrative from templates:

| Intent | What you get |
|---|---|
| aggregate | KPI, share of total, latest period vs previous, top contributor |
| breakdown / top_n | ranked bars, leader share, concentration (how many make up 80%), gaps |
| trend | line chart, change, peak/trough, regression slope and R², momentum, seasonality, fastest-growing segment |
| compare | A vs B, year vs year (like-for-like dates when the year is incomplete), this period vs the same dates last period |
| distribution | histogram, median/IQR, skew, outliers, top-10% concentration |
| correlation | scatter + trend line, Pearson/Spearman, or **key-driver analysis** with a random forest |
| anomaly | robust rolling-median z-scores on the time series (or Isolation Forest on rows), with the segment that drove each spike |
| forecast | automatic model selection by backtest (baseline / linear trend / trend + seasonality ridge), 80% range, accuracy |
| overview | auto-insights across trend, breakdowns, correlations, anomalies and data quality, for a table or a whole dashboard |

**It learns from you.** Every answer shows *how it was understood*, including the exact model input. If it is wrong, click **Fix interpretation** and choose the right analysis. The correction is saved to `data/feedback.jsonl` and the model retrains immediately, with your examples weighted 6×.

---

## Customising

* **Business vocabulary**: add synonyms in `app/nlu/lexicon.py` (e.g. `"gmv": ["gross_merchandise_value"]`).
* **New phrasings**: add templates to `app/nlu/training_data.py`. They are written with placeholders (`MEASURE`, `DIM`, `VALUE`, `PERIOD`, `YEAR`, `NUM`, `TABLE`).
* **New analysis**: write a `do_<intent>` function in `engine.py`, register it in `INTENT_FN`, add the intent to `INTENTS` and give it templates.

## API

| Method | Path | Body |
|---|---|---|
| POST | `/api/ask` | `{question, session_id, table?, force_intent?}` |
| POST | `/api/connect/sql` · `/file` · `/url` · `/tableau` | see `app/main.py` |
| GET | `/api/sources` · `/api/suggestions` · `/api/model` · `/api/health` | |
| POST | `/api/feedback` | `{question, masked, intent}` |
| DELETE | `/api/sources/{id}` | |

## Deploying to Render

Push to GitHub, then in Render choose **New → Blueprint** and select the repo. `render.yaml` holds the configuration. On the free plan the disk is temporary: connections and learned corrections reset on redeploy. Attach a Render Disk and point `IE_DATA_DIR` at it to keep them.

## Limits to know

* Data is pulled into memory. That is fine for hundreds of thousands of rows per table. For very large warehouses, point it at a summary view or a custom SQL query.
* Joins across tables are not automatic: each question runs on one table (or one dashboard's views).
* There is no login. Put it behind your own authentication before exposing it on the internet with real credentials.
