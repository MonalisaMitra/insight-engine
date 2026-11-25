"""Turn time phrases ("last quarter", "Q2 2026", "last 30 days") into date ranges.

Rule-based, no LLM. "Today" is the latest date in the data, so a historical
dataset still answers "last month" sensibly.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS.pop("may", None)
MONTHS["may"] = 5


@dataclass
class Period:
    start: date
    end: date
    label: str
    prev_start: date
    prev_end: date
    prev_label: str
    grain: str          # day | week | month | quarter | year
    explicit: bool = True

    def as_dict(self) -> dict:
        return {"start": str(self.start), "end": str(self.end), "label": self.label,
                "compare_to": {"start": str(self.prev_start), "end": str(self.prev_end), "label": self.prev_label}}


def _q(d: date) -> int:
    return (d.month - 1) // 3 + 1


def _quarter_bounds(year: int, q: int) -> tuple[date, date]:
    start = date(year, 3 * (q - 1) + 1, 1)
    end = (pd.Timestamp(start) + pd.offsets.QuarterEnd(0)).date()
    return start, end


def _month_bounds(year: int, m: int) -> tuple[date, date]:
    start = date(year, m, 1)
    return start, (pd.Timestamp(start) + pd.offsets.MonthEnd(0)).date()


def _shift(d: date, months: int) -> date:
    return (pd.Timestamp(d) + pd.DateOffset(months=months)).date()


def _make(start, end, label, grain, months_back, yoy, explicit=True, prev_label=None) -> Period:
    back = 12 if yoy else months_back
    if back:
        ps = _shift(start, -back)
        # keep same length for partial periods
        pe = min(_shift(end, -back), ps + (end - start)) if not yoy else _shift(end, -back)
    else:  # day-based periods: the same number of days just before
        length = (end - start).days + 1
        pe = start - timedelta(days=1)
        ps = pe - timedelta(days=length - 1)
    pl = prev_label or ("same period last year" if yoy else "the previous period")
    return Period(start, end, label, ps, pe, pl, grain, explicit)


def parse_period(text: str, ref: date, data_start: date | None = None) -> Period:
    t = text.lower()
    yoy_pat = r"\b(yoy|year over year|year on year|(?:vs\.?|versus|than|compared to|against) last year|same period last year)\b"
    yoy = bool(re.search(yoy_pat, t))
    t = re.sub(yoy_pat, " ", t)   # so "this year vs last year" is read as "this year"

    # last N days / weeks / months / years
    m = re.search(r"\b(?:last|past|previous)\s+(\d+)\s+(day|week|month|year)s?\b", t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if unit in ("day", "week"):
            days = n if unit == "day" else 7 * n
            start = ref - timedelta(days=days - 1)
            return _make(start, ref, f"the last {n} {unit}s", "day" if days <= 62 else "month", 0, yoy,
                         prev_label=f"the {n} {unit}s before")
        months = n if unit == "month" else 12 * n
        start = _shift(ref, -months) + timedelta(days=1)
        return _make(start, ref, f"the last {n} {unit}s", "month", months, yoy,
                         prev_label=f"the {n} {unit}s before")

    # Q3 2026 / Q3
    m = re.search(r"\bq([1-4])(?:\s*(?:of\s*)?(\d{4}))?\b", t)
    if m:
        q, year = int(m.group(1)), int(m.group(2) or ref.year)
        if not m.group(2) and _quarter_bounds(year, q)[0] > ref:
            year -= 1
        s, e = _quarter_bounds(year, q)
        pq_year, pq = (year, q - 1) if q > 1 else (year - 1, 4)
        return _make(s, min(e, ref), f"Q{q} {year}", "quarter", 3, yoy,
                     prev_label="same quarter last year" if yoy else f"Q{pq} {pq_year}")

    # month name (+ optional year)
    m = re.search(r"\b(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\b(?:\s+(\d{4}))?", t)
    if m and not re.search(r"\bmay\s+(i|we|you)\b", t):
        mon, year = MONTHS[m.group(1)], int(m.group(2) or ref.year)
        if not m.group(2) and date(year, mon, 1) > ref:
            year -= 1
        s, e = _month_bounds(year, mon)
        pm = _shift(s, -1)
        return _make(s, min(e, ref), s.strftime("%B %Y"), "month", 1, yoy,
                     prev_label="same month last year" if yoy else pm.strftime("%B %Y"))

    cq = _q(ref)
    rules = [
        (r"\b(last|previous|prior) quarter\b", "last_quarter"),
        (r"\b(this|current) quarter\b|\bqtd\b|quarter to date", "this_quarter"),
        (r"\b(last|previous|prior) month\b", "last_month"),
        (r"\b(this|current) month\b|\bmtd\b|month to date", "this_month"),
        (r"\b(last|previous|prior) year\b", "last_year"),
        (r"\b(this|current) year\b|\bytd\b|year to date", "this_year"),
        (r"\b(last|previous|prior) week\b", "last_week"),
        (r"\b(this|current) week\b", "this_week"),
        (r"\byesterday\b", "yesterday"),
        (r"\btoday\b", "today"),
    ]
    for pattern, key in rules:
        if re.search(pattern, t):
            if key == "last_quarter":
                y, q = (ref.year, cq - 1) if cq > 1 else (ref.year - 1, 4)
                s, e = _quarter_bounds(y, q)
                py, pq = (y, q - 1) if q > 1 else (y - 1, 4)
                return _make(s, e, f"Q{q} {y}", "quarter", 3, yoy,
                             prev_label="same quarter last year" if yoy else f"Q{pq} {py}")
            if key == "this_quarter":
                s, _ = _quarter_bounds(ref.year, cq)
                return _make(s, ref, f"Q{cq} {ref.year} so far", "quarter", 3, yoy,
                             prev_label="same days last year" if yoy else "same days of last quarter")
            if key == "last_month":
                s, e = _month_bounds(*(_shift(date(ref.year, ref.month, 1), -1).timetuple()[:2]))
                return _make(s, e, s.strftime("%B %Y"), "month", 1, yoy,
                             prev_label=_shift(s, -1).strftime("%B %Y"))
            if key == "this_month":
                s = date(ref.year, ref.month, 1)
                return _make(s, ref, s.strftime("%B %Y") + " so far", "month", 1, yoy,
                             prev_label="same days of last month")
            if key == "last_year":
                s, e = date(ref.year - 1, 1, 1), date(ref.year - 1, 12, 31)
                return _make(s, e, str(ref.year - 1), "year", 12, False, prev_label=str(ref.year - 2))
            if key == "this_year":
                s = date(ref.year, 1, 1)
                return _make(s, ref, f"{ref.year} so far", "year", 12, True,
                             prev_label=f"same days of {ref.year - 1}")
            if key in ("last_week", "this_week"):
                monday = ref - timedelta(days=ref.weekday())
                s = monday - timedelta(days=7) if key == "last_week" else monday
                e = s + timedelta(days=6) if key == "last_week" else ref
                return _make(s, e, f"the week of {s.strftime('%d %b')}", "day", 0, yoy, prev_label="the week before")
            if key in ("yesterday", "today"):
                d = ref - timedelta(days=1) if key == "yesterday" else ref
                return _make(d, d, d.strftime("%d %b %Y"), "day", 0, yoy, prev_label="the day before")

    # a bare year: "in 2025"
    m = re.search(r"\b(20\d{2})\b", t)
    if m:
        y = int(m.group(1))
        s, e = date(y, 1, 1), min(date(y, 12, 31), ref)
        return _make(s, e, str(y), "year", 12, False, prev_label=str(y - 1))

    # default: latest complete quarter vs the one before
    s, e = _quarter_bounds(ref.year, cq)
    if e > ref:
        y, q = (ref.year, cq - 1) if cq > 1 else (ref.year - 1, 4)
        s, e = _quarter_bounds(y, q)
    else:
        q, y = cq, ref.year
    py, pq = (y, q - 1) if q > 1 else (y - 1, 4)
    return _make(s, e, f"Q{q} {y}", "quarter", 3, yoy, explicit=False,
                 prev_label="same quarter last year" if yoy else f"Q{pq} {py}")
