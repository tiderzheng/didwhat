"""Calendar-relative date parsing with an explicit caller-supplied 'today'."""
from __future__ import annotations

import re
from datetime import date, timedelta


DATE_PRESETS = ("today", "yesterday", "week", "this_week", "last_week", "7d", "last_7d", "30d", "last_30d",
    "month", "this_month", "last_month", "quarter", "this_quarter", "last_quarter", "year", "this_year", "last_year")
REPORT_TYPES = ("daily", "weekly", "monthly", "quarterly", "yearly")
PERIOD_TYPES = {"month": "monthly", "this_month": "monthly", "last_month": "monthly", "quarter": "quarterly", "this_quarter": "quarterly",
    "last_quarter": "quarterly", "year": "yearly", "this_year": "yearly", "last_year": "yearly"}
REPORT_LABELS = {"daily": "工作日报", "weekly": "工作周报", "monthly": "工作月报", "quarterly": "工作季报", "yearly": "工作年报"}


def resolve_dates(single_date=None, date_from=None, date_to=None, preset=None, *, today, sort_range=True):
    def one(value):
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise ValueError("Dates must be strings in YYYY-MM-DD format")
        value = value.strip().lower()
        if value == "today":
            return today
        if value == "yesterday":
            return today - timedelta(days=1)
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError(f"Invalid date '{value}'; use YYYY-MM-DD, today or yesterday")
        return date.fromisoformat(value)

    if preset:
        if not isinstance(preset, str):
            raise ValueError("Date preset must be a string")
        value = preset.strip().lower()
        if value in {"today", "yesterday"}:
            first = last = one(value)
        elif value in {"week", "this_week"}:
            first, last = today - timedelta(days=today.weekday()), today
        elif value == "last_week":
            last = today - timedelta(days=today.weekday() + 1)
            first = last - timedelta(days=6)
        elif value in {"month", "this_month", "last_month", "quarter", "this_quarter", "last_quarter", "year", "this_year", "last_year"}:
            if value in {"month", "this_month", "last_month"}:
                first = today.replace(day=1)
                if value == "last_month":
                    last = first - timedelta(days=1)
                    first = last.replace(day=1)
                else:
                    last = today
            elif value in {"quarter", "this_quarter", "last_quarter"}:
                first = today.replace(month=((today.month - 1) // 3) * 3 + 1, day=1)
                if value == "last_quarter":
                    last = first - timedelta(days=1)
                    first = last.replace(month=((last.month - 1) // 3) * 3 + 1, day=1)
                else:
                    last = today
            else:
                first = today.replace(month=1, day=1)
                if value == "last_year":
                    last = first - timedelta(days=1)
                    first = last.replace(month=1, day=1)
                else:
                    last = today
        elif value in {"7d", "last_7d", "30d", "last_30d"}:
            count = 7 if value.endswith("7d") else 30
            first, last = today - timedelta(days=count - 1), today
        else:
            raise ValueError(f"Unknown date preset: {preset}")
    elif single_date:
        first = last = one(single_date)
    else:
        first, last = one(date_from), one(date_to)
        first, last = first or last, last or first
        if sort_range and first and last and first > last:
            first, last = last, first
    return first.isoformat() if first else None, last.isoformat() if last else None
