"""What a tool knows about 'now'. Passed in, so evals and tests can fix the date (2026-12-09)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class Context:
    today: date
    now: datetime            # naive UTC, the form the database stores timestamps in
