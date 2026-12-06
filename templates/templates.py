"""
templates/templates.py
Date formatting for the resume view model (resume/sections/*.to_view).
The PDF itself is laid out by the template in templates/typst/default/ (see
pdf/typst_engine.py).
"""

from __future__ import annotations

from datetime import datetime

# ── date formatting ──────────────────────────────────────────────────


def format_date(value: str | None, fmt: str = "YYYY") -> str:
    """Format an ISO-ish date ('YYYY-MM-DD', 'YYYY-MM' or 'YYYY') with a
    YYYY / MMM / MM pattern from app_settings.date_format. A non-text value
    (from a damaged document) is formatted as its text."""
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    if not value.strip("_- "):
        return ""
    value = value.strip("_").rstrip("-")
    strftime_fmt = fmt.replace("YYYY", "%Y").replace("MMM", "%b").replace("MM", "%m")
    for pattern in ("%Y-%m-%d", "%Y-%m", "%Y"):
        try:
            return datetime.strptime(value, pattern).strftime(strftime_fmt)
        except ValueError:
            continue
    return value
