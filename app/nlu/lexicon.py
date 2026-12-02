"""Hand-curated vocabulary the parser uses. Extend freely for your domain."""

# business term -> words that may appear in column names
SYNONYMS: dict[str, list[str]] = {
    "revenue": ["sales", "revenue", "amount", "turnover", "gmv", "income", "billing", "net_sales"],
    "sales": ["sales", "revenue", "amount", "turnover", "gmv"],
    "profit": ["profit", "margin", "earnings", "net_income", "gain"],
    "margin": ["margin", "profit"],
    "quantity": ["quantity", "qty", "units", "volume", "count"],
    "units": ["units", "quantity", "qty"],
    "customer": ["customer", "client", "buyer", "account", "customer_name"],
    "client": ["client", "customer", "account"],
    "product": ["product", "item", "sku", "product_name"],
    "item": ["item", "product", "sku"],
    "region": ["region", "zone", "territory", "area"],
    "country": ["country", "nation", "market"],
    "city": ["city", "town"],
    "state": ["state", "province"],
    "category": ["category", "segment", "type", "class", "group"],
    "cost": ["cost", "expense", "spend", "cogs"],
    "spend": ["spend", "cost", "expense", "budget"],
    "price": ["price", "unit_price", "rate"],
    "discount": ["discount", "rebate", "markdown"],
    "employee": ["employee", "staff", "rep", "salesperson", "agent", "owner"],
    "rep": ["rep", "salesperson", "agent", "owner", "employee"],
    "date": ["date", "time", "day", "period", "created", "timestamp"],
    "orders": ["order", "orders", "transactions", "bookings"],
    "leads": ["leads", "prospects"],
    "rating": ["rating", "score", "stars", "csat", "nps"],
    "shipping": ["shipping", "freight", "delivery", "ship"],
    "channel": ["channel", "source", "medium"],
    "brand": ["brand", "make", "label"],
    "store": ["store", "outlet", "shop", "branch", "location"],
}

AGG_WORDS: dict[str, list[str]] = {
    "sum": ["total", "sum", "overall", "combined", "aggregate", "cumulative", "gross", "how much"],
    "mean": ["average", "avg", "mean", "typical", "per order", "on average"],
    "median": ["median", "middle"],
    "max": ["maximum", "max", "highest", "largest", "biggest", "peak", "most"],
    "min": ["minimum", "min", "lowest", "smallest", "least"],
    "count": ["count", "how many", "number of", "no of", "no. of", "volume of"],
    "nunique": ["distinct", "unique", "different"],
}

GRAIN_WORDS: dict[str, list[str]] = {
    "D": ["daily", "day", "days", "per day", "each day", "day by day"],
    "W": ["weekly", "week", "weeks", "per week", "week over week", "wow"],
    "M": ["monthly", "month", "months", "per month", "month over month", "mom"],
    "Q": ["quarterly", "quarter", "quarters", "qoq"],
    "Y": ["yearly", "annual", "annually", "year", "years", "per year", "year over year", "yoy"],
}

TOP_WORDS = ["top", "highest", "best", "most", "largest", "biggest", "leading", "maximum", "max", "greatest", "strongest"]
BOTTOM_WORDS = ["worry", "concern", "concerning", "struggling", "underperforming", "at risk", "bottom", "lowest", "worst", "least", "smallest", "weakest", "minimum", "min", "poorest", "fewest"]

STOPWORDS = {
    "the", "a", "an", "of", "for", "in", "on", "by", "and", "or", "to", "is", "are", "was", "were", "what", "which",
    "show", "me", "give", "tell", "please", "with", "from", "at", "as", "be", "it", "this", "that", "do", "does",
    "how", "many", "much", "can", "you", "i", "my", "our", "we", "each", "per", "vs", "versus", "data", "about",
    "all", "any", "there", "has", "have", "had", "than", "between", "over", "time", "get", "list", "find", "who",
    "where", "when", "why", "will", "would", "should", "could", "next", "last", "this", "year", "month", "week",
    "day", "quarter", "top", "bottom", "most", "least", "highest", "lowest", "best", "worst", "total", "average",
    "sum", "count", "number", "trend", "compare", "insight", "insights", "summary", "summarize", "table",
}

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
     "november", "december"], start=1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS.pop("may", None)  # "may" is too ambiguous as a short form; full "may" handled below
MONTHS["may"] = 5
