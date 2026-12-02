"""Synthetic training corpus for the intent model.

Questions are written in the *masked* form produced by entities.py (MEASURE, DIM, DATE, VALUE, TABLE,
NUM, PERIOD, YEAR), so the model learns question *shapes*, not a particular schema.
The generator expands each template with random phrasing variations to make thousands of examples.
"""
from __future__ import annotations

import random

AGG = ["total", "sum of", "average", "avg", "mean", "overall", "median", "maximum", "minimum", "combined", "gross"]
TOP = ["top", "highest", "best", "biggest", "largest", "leading", "most"]
BOTTOM = ["bottom", "lowest", "worst", "smallest", "least", "weakest"]
GRAIN = ["monthly", "weekly", "daily", "quarterly", "yearly", "annual", "by month", "per month", "by year",
         "by quarter", "per week", "over the months", "over the years"]
PREFIX = ["", "", "", "show me", "show", "tell me", "can you show", "can you tell me", "please show", "i want to see",
          "give me", "what is", "what's", "get", "i need", "could you find", "let me see", "display", "find",
          "hey", "quickly", "now", "and", "ok so", "help me understand"]
SUFFIX = ["", "", "", "?", " please", " for me", " in TABLE", " from TABLE", " in VALUE", " for VALUE", " for PERIOD",
          " in YEAR", " PERIOD", " only"]

T: dict[str, list[str]] = {
    "help": [
        "hi", "hello", "hey there", "help", "what can you do", "how do i use this", "what questions can i ask",
        "how does this work", "good morning", "who are you", "what are your capabilities", "give me examples",
        "what should i ask", "thanks", "thank you", "guide me", "how can you help me", "example questions",
    ],
    "list_tables": [
        "what data do you have", "list all tables", "show tables", "which tables are available", "what datasets are connected",
        "list the data sources", "what dashboards are there", "show me all dashboards", "what can i query",
        "which views are available", "list sources", "what tables exist", "show me the available data",
        "what reports do you have", "list workbooks", "what is connected", "which datasets can i analyse",
        "show available tables", "what tableau views are loaded", "list everything you have",
    ],
    "describe": [
        "what columns are in TABLE", "describe TABLE", "show the schema of TABLE", "what fields does TABLE have",
        "what is in TABLE", "columns of TABLE", "structure of TABLE", "list the fields", "what are the columns",
        "show me the fields in TABLE", "data dictionary for TABLE", "what does TABLE contain", "schema",
        "what are the dimensions and measures", "metadata of TABLE", "explain the columns of TABLE",
        "what fields are available", "field list", "what kind of data is in TABLE",
    ],
    "overview": [
        "give me insights", "summarize TABLE", "tell me about TABLE", "insights on TABLE", "analyze TABLE",
        "what are the key insights", "summary of the TABLE dashboard", "explain the TABLE dashboard",
        "what is interesting in TABLE", "overview of TABLE", "key takeaways from TABLE", "analyse this data",
        "give me a summary", "highlights", "what stands out", "explore TABLE", "auto insights", "tell me something interesting",
        "what does the TABLE dashboard say", "summarize the TABLE workbook", "health check of TABLE",
        "what should i know about TABLE", "executive summary", "quick summary of TABLE", "insights about MEASURE",
        "tell me about MEASURE", "what is happening with MEASURE", "analyze MEASURE", "summarize MEASURE performance",
        "how is MEASURE doing", "how are we doing", "how is the business doing", "story of the data", "deep dive into TABLE",
        "brief me on TABLE", "report on TABLE", "insights for VALUE", "tell me about VALUE", "how is VALUE doing",
        "summarize VALUE performance", "key insights for VALUE PERIOD",
    ],
    "aggregate": [
        "{agg} MEASURE", "what is the {agg} MEASURE", "what was {agg} MEASURE", "how much MEASURE did we make",
        "how much MEASURE", "{agg} MEASURE for VALUE", "{agg} MEASURE PERIOD", "{agg} MEASURE in YEAR",
        "how many orders", "how many DIM", "number of DIM", "count of rows", "how many records are there",
        "count DIM", "how many distinct DIM", "number of unique DIM", "what is our MEASURE", "MEASURE in YEAR",
        "MEASURE for VALUE", "what is the MEASURE of VALUE", "total MEASURE PERIOD", "MEASURE ytd", "sum MEASURE",
        "overall MEASURE", "what's the {agg} MEASURE per order", "how many transactions PERIOD", "row count",
        "{agg} MEASURE and MEASURE", "what is {agg} MEASURE for VALUE in YEAR", "kpi MEASURE", "MEASURE value",
        "how much did VALUE make", "how many VALUE are there", "what is the {agg} of MEASURE", "MEASURE total",
        "how many customers do we have", "how much MEASURE did VALUE generate PERIOD",
    ],
    "breakdown": [
        "MEASURE by DIM", "{agg} MEASURE by DIM", "MEASURE per DIM", "MEASURE for each DIM", "break down MEASURE by DIM",
        "breakdown of MEASURE by DIM", "split MEASURE by DIM", "MEASURE across DIM", "DIM wise MEASURE",
        "how is MEASURE distributed across DIM", "MEASURE by DIM and DIM", "group MEASURE by DIM",
        "MEASURE by DIM in YEAR", "MEASURE by DIM for VALUE", "share of MEASURE by DIM", "contribution of each DIM to MEASURE",
        "DIM breakdown", "count by DIM", "number of records by DIM", "how many per DIM", "MEASURE in each DIM",
        "segment MEASURE by DIM", "which DIM contributes to MEASURE", "MEASURE mix by DIM", "percentage of MEASURE by DIM",
        "MEASURE by YEAR", "pivot MEASURE by DIM", "now by DIM", "what about by DIM", "same by DIM", "by DIM",
        "and by DIM", "MEASURE split across DIM PERIOD", "orders by DIM", "DIM distribution of MEASURE",
    ],
    "top_n": [
        "{top} NUM DIM by MEASURE", "{top} DIM by MEASURE", "which DIM has the {top} MEASURE", "{bottom} NUM DIM by MEASURE",
        "which DIM has the {bottom} MEASURE", "{top} NUM DIM", "{bottom} DIM", "who are our {top} DIM",
        "rank DIM by MEASURE", "ranking of DIM by MEASURE", "which DIM performs best", "which DIM performs worst",
        "{top} performing DIM", "{bottom} performing DIM", "{top} NUM DIM in VALUE", "which DIM sold the most",
        "which DIM generated the {top} MEASURE", "leaderboard of DIM", "who is the {top} DIM", "what is the {top} DIM",
        "{top} NUM DIM PERIOD", "which DIM made the least MEASURE", "{top} DIM by MEASURE in YEAR",
        "which DIM had the {top} MEASURE PERIOD", "name the {top} NUM DIM", "{top} NUM by MEASURE",
        "where is MEASURE {top}", "which DIM is underperforming", "{top} sellers", "which DIM should i worry about", "DIM at risk",
        "which DIM are struggling", "concerning DIM", "which DIM need attention", "{top} DIM ever", "{top} DATE ever",
        "what is selling best", "what sells the most in VALUE", "{bottom} NUM DIM by MEASURE in VALUE",
    ],
    "trend": [
        "MEASURE over time", "MEASURE trend", "{grain} MEASURE", "MEASURE {grain}", "how has MEASURE changed",
        "MEASURE by DATE", "trend of MEASURE", "show MEASURE trend PERIOD", "MEASURE growth", "is MEASURE growing",
        "is MEASURE increasing or decreasing", "MEASURE over the PERIOD", "{grain} trend of MEASURE", "MEASURE timeline",
        "how did MEASURE evolve", "MEASURE month over month", "MEASURE year over year", "growth rate of MEASURE",
        "MEASURE trend for VALUE", "MEASURE over time by DIM", "MEASURE trend by DIM", "time series of MEASURE",
        "historical MEASURE", "MEASURE history", "is MEASURE going up", "is MEASURE declining", "MEASURE momentum",
        "{grain} orders", "orders over time", "how many orders per month", "count over time", "seasonality of MEASURE",
        "MEASURE PERIOD trend", "track MEASURE over DATE", "MEASURE by month in YEAR", "what is the trend",
        "show the trend", "over time", "MEASURE run rate", "{grain} MEASURE for VALUE",
        "how are MEASURE looking lately", "how is MEASURE trending", "MEASURE lately", "recent MEASURE performance",
        "how have MEASURE been recently", "what is happening to MEASURE lately", "MEASURE recently", "are MEASURE going down",
        "are MEASURE improving",
    ],
    "compare": [
        "compare VALUE and VALUE", "VALUE vs VALUE", "VALUE versus VALUE", "compare MEASURE of VALUE and VALUE",
        "MEASURE VALUE vs VALUE", "how does VALUE compare to VALUE", "difference between VALUE and VALUE",
        "compare YEAR and YEAR", "YEAR vs YEAR", "MEASURE YEAR vs YEAR", "compare MEASURE between YEAR and YEAR",
        "is VALUE better than VALUE", "VALUE or VALUE which is better", "compare DIM", "compare MEASURE across DIM",
        "MEASURE this year vs last year", "compare PERIOD with PERIOD", "VALUE compared to VALUE",
        "gap between VALUE and VALUE", "benchmark VALUE against VALUE", "compare MEASURE and MEASURE",
        "how did YEAR compare with YEAR", "VALUE vs VALUE in YEAR", "VALUE vs VALUE MEASURE PERIOD",
        "who did better VALUE or VALUE",
        "are we making more MEASURE than PERIOD", "are we doing better than PERIOD", "are we making more money than PERIOD",
        "MEASURE compared to PERIOD", "how does PERIOD compare", "did we beat PERIOD", "are we ahead of PERIOD",
        "is MEASURE higher than PERIOD", "growth versus PERIOD", "MEASURE vs PERIOD",
    ],
    "distribution": [
        "distribution of MEASURE", "histogram of MEASURE", "spread of MEASURE", "range of MEASURE",
        "how is MEASURE distributed", "MEASURE distribution", "what is the typical MEASURE", "variance of MEASURE",
        "standard deviation of MEASURE", "percentiles of MEASURE", "MEASURE buckets", "frequency of MEASURE",
        "how spread out is MEASURE", "what range does MEASURE fall in", "statistics of MEASURE", "describe MEASURE",
        "stats for MEASURE", "quartiles of MEASURE", "skew of MEASURE", "MEASURE bands", "frequency of DIM",
        "distribution of DIM", "how often does each DIM appear", "value counts of DIM",
        "how MEASURE varies", "how does MEASURE vary", "variation in MEASURE", "show me how MEASURE varies",
        "how consistent is MEASURE", "typical range of MEASURE",
    ],
    "correlation": [
        "correlation between MEASURE and MEASURE", "relationship between MEASURE and MEASURE", "does MEASURE affect MEASURE",
        "is MEASURE related to MEASURE", "MEASURE vs MEASURE", "how does MEASURE impact MEASURE",
        "does higher MEASURE mean higher MEASURE", "what drives MEASURE", "drivers of MEASURE", "what influences MEASURE",
        "correlate MEASURE with MEASURE", "MEASURE against MEASURE", "scatter MEASURE and MEASURE",
        "which factors affect MEASURE", "what is correlated with MEASURE", "impact of MEASURE on MEASURE",
        "is there a link between MEASURE and MEASURE", "effect of MEASURE on MEASURE", "correlations", "key drivers",
        "what causes MEASURE to change",
    ],
    "anomaly": [
        "any anomalies in MEASURE", "outliers in MEASURE", "unusual MEASURE", "find anomalies", "detect outliers",
        "spikes in MEASURE", "drops in MEASURE", "sudden changes in MEASURE", "anything unusual", "abnormal MEASURE",
        "anomaly detection", "which DIM is an outlier", "unexpected MEASURE values", "irregular patterns in MEASURE",
        "where did MEASURE dip", "were there any spikes PERIOD", "strange values in TABLE", "data quality issues",
        "flag unusual records", "find weird MEASURE", "outlier DIM by MEASURE", "any red flags", "what looks off",
        "any anomalies PERIOD", "unusual activity in VALUE",
    ],
    "forecast": [
        "forecast MEASURE", "predict MEASURE", "forecast MEASURE for next NUM months", "what will MEASURE be next month",
        "projected MEASURE", "MEASURE projection", "predict next quarter MEASURE", "expected MEASURE next year",
        "estimate future MEASURE", "forecast next NUM weeks", "what will happen to MEASURE", "MEASURE outlook",
        "predict MEASURE for VALUE", "forecast MEASURE next NUM quarters", "future MEASURE", "will MEASURE grow",
        "MEASURE forecast for next year", "predict next month", "projection for the coming months", "forecast",
        "where is MEASURE heading", "estimate MEASURE for the next NUM days", "can you predict MEASURE",
    ],
    "show_rows": [
        "show me rows where VALUE", "list DIM in VALUE", "show records for VALUE", "show the data", "show raw data",
        "list all DIM", "display records PERIOD", "show me the first NUM rows", "preview TABLE", "sample of TABLE",
        "show me VALUE orders", "list orders for VALUE", "which DIM are in VALUE", "rows with MEASURE above NUM",
        "list DIM with MEASURE greater than NUM", "show transactions for VALUE PERIOD", "export data for VALUE",
        "show details of VALUE", "list everything for VALUE", "table of DIM and MEASURE", "head of TABLE",
        "filter for VALUE", "show only VALUE",
    ],
}


def _fill(t: str, rng: random.Random) -> str:
    t = t.replace("{agg}", rng.choice(AGG)).replace("{top}", rng.choice(TOP))
    t = t.replace("{bottom}", rng.choice(BOTTOM)).replace("{grain}", rng.choice(GRAIN))
    return t


def generate(per_template: int = 12, seed: int = 7) -> tuple[list[str], list[str]]:
    rng = random.Random(seed)
    X, y = [], []
    for intent, templates in T.items():
        for tpl in templates:
            seen = set()
            for _ in range(per_template):
                base = _fill(tpl, rng)
                if intent in ("help", "list_tables"):
                    p = rng.choice(["", "", "hey", "please", "can you"])
                    s = rng.choice(["", "?", " please"])
                else:
                    p, s = rng.choice(PREFIX), rng.choice(SUFFIX)
                q = f"{p} {base}{s}".strip()
                if rng.random() < 0.15:
                    q = q.replace(" the ", " ")
                if q not in seen:
                    seen.add(q)
                    X.append(q)
                    y.append(intent)
    return X, y
