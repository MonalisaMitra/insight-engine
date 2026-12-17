"""Generate a synthetic coffee/FMCG sales dataset with patterns planted on purpose.

Planted patterns (the engine should find all of them):
  1. Steady growth of ~2% per month across the business.
  2. East region drops ~30% in Q3 2026 (Jul-Sep) vs Q2 2026.
  3. A one-day revenue spike on 2026-09-09 (bulk distributor order).
  4. Cold Brew is seasonal: strong in summer (Apr-Jun), weak in winter.
  5. Top 3 customers bring a large share of revenue (concentration).

Run:  python scripts/generate_sample_data.py
"""
from pathlib import Path

import numpy as np
import pandas as pd


OUT = Path(__file__).resolve().parent.parent / "data"
regions = {"East": 1.2, "West": 1.0, "North": 0.8, "South": 0.9}
products = {"Coffee Beans": 1.0, "Instant Coffee": 0.8, "Tea": 0.6, "Cold Brew": 0.5}
channels = {"Retail": 0.5, "Online": 0.3, "Distributor": 0.2}
prices = {"Coffee Beans": 650, "Instant Coffee": 320, "Tea": 280, "Cold Brew": 180}
customers = [f"CUST-{i:03d}" for i in range(1, 61)]
cust_weights = np.array([12, 9, 7] + [1] * 57, dtype=float)
cust_weights /= cust_weights.sum()


def generate(seed: int = 42, start: str = "2025-01-01", end: str = "2026-10-31") -> pd.DataFrame:
    """Simulate daily sales rows. Same patterns for any seed; the benchmark uses other seeds and later end dates."""
    rng = np.random.default_rng(seed)
    dates = pd.date_range(start, end, freq="D")
    rows = []
    for d in dates:
        months_since_start = (d.year - 2025) * 12 + d.month - 1
        growth = 1.02 ** months_since_start
        weekday = 1.15 if d.weekday() < 5 else 0.8
        for region, rw in regions.items():
            east_drop = 0.7 if (region == "East" and d >= pd.Timestamp("2026-07-01")) else 1.0
            for product, pw in products.items():
                season = 1.0
                if product == "Cold Brew":
                    season = 1.0 + 0.8 * np.sin((d.month - 2) / 12 * 2 * np.pi)
                for channel, cw in channels.items():
                    base_units = 20 * rw * pw * cw * growth * weekday * east_drop * season
                    units = max(0, int(rng.poisson(max(base_units, 0.1))))
                    if units == 0:
                        continue
                    discount = float(np.clip(rng.normal(0.08, 0.03), 0, 0.3))
                    revenue = units * prices[product] * (1 - discount)
                    rows.append(
                        (d.date(), region, product, channel, rng.choice(customers, p=cust_weights),
                         units, round(discount, 3), round(revenue, 2))
                    )
    # Planted spike: bulk distributor order on 9 Sep 2026
    if pd.Timestamp(start) <= pd.Timestamp("2026-09-09") <= pd.Timestamp(end):
        rows.append((pd.Timestamp("2026-09-09").date(), "West", "Coffee Beans", "Distributor",
                     "CUST-001", 2600, 0.12, round(2600 * 650 * 0.88, 2)))
    return pd.DataFrame(rows, columns=["order_date", "region", "product", "channel", "customer",
                                       "units", "discount_pct", "revenue"])


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    df = generate()
    df.to_csv(OUT / "sales.csv", index=False)

    # Second source to show integration: monthly targets per region
    months = pd.period_range("2025-01", "2026-12", freq="M")
    targets = pd.DataFrame(
        [(str(m), r, round(700_000 * w * 1.02 ** i, -3)) for i, m in enumerate(months) for r, w in regions.items()],
        columns=["month", "region", "revenue_target"],
    )
    targets.to_csv(OUT / "targets.csv", index=False)
    print(f"Wrote {len(df):,} sales rows and {len(targets)} target rows to {OUT}")
