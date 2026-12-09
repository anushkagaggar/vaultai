"""Turn a period name such as "last_month" into real dates. Code does this, never the LLM.

The LLM may only pick one of these spellings; this module decides what dates they mean:

    named     today, yesterday, this_week, last_week, last_7_days, this_month, last_month,
              last_30_days, last_90_days, this_year, last_year, all_time
    patterns  month:YYYY-MM   day:YYYY-MM-DD   range:YYYY-MM-DD..YYYY-MM-DD

Rules
- Both ends are inclusive. Weeks start on Monday.
- "last_30_days" is today and the 29 days before it (30 days in all); same idea for 7 and 90.
- A period never reaches past today: "this_month" ends today, and month:<current month> too.
- A period that starts in the future is refused (a forecast, not a question about past data).
- all_time has no start date; tools that need one use the user's first expense date.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Optional

NAMED = (
    "today", "yesterday", "this_week", "last_week", "last_7_days", "this_month", "last_month",
    "last_30_days", "last_90_days", "this_year", "last_year", "all_time",
)
PATTERNS = ("month:YYYY-MM", "day:YYYY-MM-DD", "range:YYYY-MM-DD..YYYY-MM-DD")
DEFAULT_PERIOD = "last_30_days"

_MONTH = re.compile(r"month:(\d{4})-(\d{2})")
_DAY = re.compile(r"day:(\d{4}-\d{2}-\d{2})")
_RANGE = re.compile(r"range:(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})")
_EARLIEST_YEAR = 2000


class PeriodError(ValueError):
    """The period is malformed or in the future. The message is safe to show the model."""


@dataclass(frozen=True)
class Period:
    spec: str
    start: Optional[date]          # None only for all_time
    end: date

    def days(self) -> Optional[int]:
        return None if self.start is None else (self.end - self.start).days + 1

    def as_dict(self) -> dict:
        return {
            "period": self.spec,
            "from": self.start.isoformat() if self.start else None,
            "to": self.end.isoformat(),
        }


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    start = date(year, month, 1)
    next_first = date(year + (month == 12), month % 12 + 1, 1)
    return start, next_first - timedelta(days=1)


def _parse_day(text: str) -> date:
    try:
        value = date.fromisoformat(text)
    except ValueError:
        raise PeriodError(f"{text} is not a real date") from None
    if value.year < _EARLIEST_YEAR:
        raise PeriodError(f"{text} is too far in the past")
    return value


def normalize_spec(spec: object) -> str:
    """Check the spelling of a period without resolving it. Returns the canonical form."""
    if not isinstance(spec, str):
        raise PeriodError("period must be text")
    value = spec.strip().lower()
    if value in NAMED:
        return value
    if m := _MONTH.fullmatch(value):
        if not 1 <= int(m.group(2)) <= 12 or int(m.group(1)) < _EARLIEST_YEAR:
            raise PeriodError(f"{spec} is not a real month")
        return value
    if m := _DAY.fullmatch(value):
        _parse_day(m.group(1))
        return value
    if m := _RANGE.fullmatch(value):
        start, end = _parse_day(m.group(1)), _parse_day(m.group(2))
        if start > end:
            raise PeriodError(f"{spec}: the start is after the end")
        return value
    raise PeriodError(f"unknown period {spec!r}; use one of {', '.join(NAMED)} or {', '.join(PATTERNS)}")


def resolve_period(spec: str, today: date) -> Period:
    """Dates for a period, as seen on `today`."""
    value = normalize_spec(spec)
    start: Optional[date]
    end = today

    if value == "today":
        start = today
    elif value == "yesterday":
        start = end = today - timedelta(days=1)
    elif value == "this_week":
        start = today - timedelta(days=today.weekday())
    elif value == "last_week":
        this_monday = today - timedelta(days=today.weekday())
        start, end = this_monday - timedelta(days=7), this_monday - timedelta(days=1)
    elif value == "last_7_days":
        start = today - timedelta(days=6)
    elif value == "last_30_days":
        start = today - timedelta(days=29)
    elif value == "last_90_days":
        start = today - timedelta(days=89)
    elif value == "this_month":
        start = today.replace(day=1)
    elif value == "last_month":
        end = today.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
    elif value == "this_year":
        start = date(today.year, 1, 1)
    elif value == "last_year":
        start, end = date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    elif value == "all_time":
        start = None
    elif m := _MONTH.fullmatch(value):
        start, end = _month_bounds(int(m.group(1)), int(m.group(2)))
    elif m := _DAY.fullmatch(value):
        start = end = _parse_day(m.group(1))
    else:
        m = _RANGE.fullmatch(value)
        start, end = _parse_day(m.group(1)), _parse_day(m.group(2))

    if start is not None and start > today:
        raise PeriodError(f"{value} is in the future; only past spending can be looked up")
    return Period(spec=value, start=start, end=min(end, today))


def month_starts(count: int, today: date) -> list[date]:
    """First day of each of the last `count` calendar months, oldest first, the current month last."""
    year, month = today.year, today.month
    out = []
    for _ in range(count):
        out.append(date(year, month, 1))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return out[::-1]
