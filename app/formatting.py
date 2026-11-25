"""Number formatting and sentence templates."""
from __future__ import annotations

import hashlib
import math

from .semantic import Dataset, Metric


def _compact(v: float, style: str) -> str:
    a = abs(v)
    if style == "indian":
        if a >= 1e7:
            return f"{v / 1e7:.2f}Cr"
        if a >= 1e5:
            return f"{v / 1e5:.1f}L"
        if a >= 1e3:
            return f"{v / 1e3:.1f}K"
    else:
        for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
            if a >= div:
                return f"{v / div:.1f}{suf}"
    return f"{v:,.0f}" if a >= 10 or float(v).is_integer() else f"{v:,.2f}"


def fmt(v: float, metric: Metric, ds: Dataset) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "n/a"
    if metric.format == "percent":
        pct = v * 100 if abs(v) <= 1.5 else v
        return f"{pct:.1f}%"
    s = _compact(v, ds.number_style)
    return f"{ds.currency}{s}" if metric.format == "currency" else s


def fmt_delta(v: float, metric: Metric, ds: Dataset) -> str:
    if metric.format == "percent":
        pts = v * 100 if abs(v) <= 1.5 else v
        return f"{'+' if pts >= 0 else '−'}{abs(pts):.1f} pts"
    sign = "+" if v >= 0 else "−"
    return sign + fmt(abs(v), metric, ds)


def pct(v: float) -> str:
    return f"{abs(v):.1f}%"


def label(metric: Metric) -> str:
    return metric.name.replace("_", " ").capitalize()


def pick(options: list[str], seed: str) -> str:
    """Deterministic variety: same question -> same wording."""
    h = int(hashlib.md5(seed.encode()).hexdigest(), 16)
    return options[h % len(options)]
