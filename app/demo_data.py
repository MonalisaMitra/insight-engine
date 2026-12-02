"""Builds a realistic demo SQLite database so the app works the moment it starts."""
from __future__ import annotations

import os
import sqlite3

import numpy as np
import pandas as pd


def build_demo_db(path: str) -> str:
    if os.path.exists(path):
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rng = np.random.default_rng(42)
    days = pd.date_range("2023-01-01", "2025-11-30", freq="D")
    regions = {"West": 1.35, "East": 1.2, "Central": 0.9, "South": 0.75}
    cats = {"Technology": (420, 0.17), "Furniture": (340, 0.06), "Office Supplies": (110, 0.14)}
    subcats = {"Technology": ["Phones", "Laptops", "Accessories", "Copiers"],
               "Furniture": ["Chairs", "Tables", "Bookcases", "Furnishings"],
               "Office Supplies": ["Paper", "Binders", "Storage", "Art", "Labels"]}
    segments = ["Consumer", "Corporate", "Home Office"]
    channels = ["Online", "Retail", "Partner"]
    customers = [f"{f} {l}" for f in ["Aarav", "Priya", "Rohan", "Ananya", "Vikram", "Meera", "Kabir", "Isha", "Arjun", "Diya",
                                       "Sam", "Olivia", "Liam", "Emma", "Noah", "Ava", "Lucas", "Mia", "Ethan", "Zoe"]
                 for l in ["Sharma", "Gupta", "Bose", "Iyer", "Khan", "Smith", "Brown", "Lee"]]
    rows = []
    oid = 100000
    for d in days:
        t = (d - days[0]).days / 365
        season = 1 + 0.35 * np.exp(-((d.month - 11.5) ** 2) / 2) + 0.1 * (d.month in (3, 9))
        weekday = 0.8 if d.dayofweek >= 5 else 1.05
        lam = 9 * (1 + 0.18 * t) * season * weekday
        if d == pd.Timestamp("2024-11-29") or d == pd.Timestamp("2025-11-28"):
            lam *= 4.5  # Black Friday spikes
        if pd.Timestamp("2024-06-10") <= d <= pd.Timestamp("2024-06-16"):
            lam *= 0.3  # outage week
        for _ in range(rng.poisson(lam)):
            region = rng.choice(list(regions), p=np.array(list(regions.values())) / sum(regions.values()))
            cat = rng.choice(list(cats), p=[0.3, 0.25, 0.45])
            base, margin = cats[cat]
            qty = int(rng.integers(1, 8))
            price = base * rng.lognormal(0, 0.55) * regions[region] ** 0.3
            discount = float(rng.choice([0, 0, 0, 0.1, 0.2, 0.3, 0.5], p=[.35, .15, .1, .15, .12, .08, .05]))
            sales = round(price * qty * (1 - discount), 2)
            profit = round(sales * (margin - 0.9 * discount + rng.normal(0, 0.06)), 2)
            oid += 1
            rows.append((f"ORD-{oid}", d.date().isoformat(), (d + pd.Timedelta(days=int(rng.integers(1, 7)))).date().isoformat(),
                         region, cat, rng.choice(subcats[cat]), rng.choice(segments), rng.choice(channels, p=[.5, .35, .15]),
                         rng.choice(customers), sales, qty, discount, profit))
    orders = pd.DataFrame(rows, columns=["order_id", "order_date", "ship_date", "region", "category", "sub_category",
                                         "segment", "channel", "customer_name", "sales", "quantity", "discount", "profit"])
    months = pd.date_range("2023-01-01", "2025-11-01", freq="MS")
    mk = []
    for mth in months:
        for ch, eff in {"Search": 3.1, "Social": 2.2, "Email": 4.0, "Events": 1.4}.items():
            spend = rng.uniform(8000, 30000) * (1.3 if mth.month in (10, 11) else 1)
            leads = int(spend / 1000 * eff * rng.uniform(8, 12))
            conv = int(leads * rng.uniform(0.04, 0.11))
            mk.append((mth.date().isoformat(), ch, round(spend, 2), leads, conv))
    marketing = pd.DataFrame(mk, columns=["month", "channel", "spend", "leads", "conversions"])
    targets = orders.assign(year=pd.to_datetime(orders.order_date).dt.year).groupby(["year", "region"]).sales.sum().reset_index()
    targets["sales_target"] = (targets["sales"] * rng.uniform(0.9, 1.15, len(targets))).round(-3)
    targets = targets.drop(columns="sales")
    with sqlite3.connect(path) as con:
        orders.to_sql("orders", con, index=False)
        marketing.to_sql("marketing_spend", con, index=False)
        targets.to_sql("regional_targets", con, index=False)
    return path
