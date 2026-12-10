"""Tools that read saved plans and bill uploads."""
from __future__ import annotations

import json

from app.models.bill import STALE_MESSAGE, is_stale
from app.tools import queries as q
from app.tools.context import Context

EXPLANATION_CHARS = 1500
OUTCOMES_JSON_CHARS = 4000


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


async def latest_plan(db, user_id: int, args: dict, ctx: Context) -> dict:
    row = await q.latest_plan_row(db, user_id, args["plan_type"])
    if row is None:
        return {"found": False, "plan_type": args["plan_type"]}

    outcomes = row["projected_outcomes"]
    outcomes_omitted = outcomes is not None and len(json.dumps(outcomes, default=str)) > OUTCOMES_JSON_CHARS
    explanation = row["explanation"] or ""
    return {
        "found": True,
        "plan_id": row["id"],
        "plan_type": row["plan_type"],
        "created_at": _iso(row["created_at"]),
        "status": row["status"],
        "degraded": bool(row["degraded"]),
        "projected_outcomes": None if outcomes_omitted else outcomes,
        "projected_outcomes_omitted": outcomes_omitted,
        "explanation": explanation[:EXPLANATION_CHARS],
        "explanation_truncated": len(explanation) > EXPLANATION_CHARS,
    }


async def bill_status(db, user_id: int, args: dict, ctx: Context) -> dict:
    rows = await q.recent_bills(db, user_id, status=args["status"], limit=args["limit"], now=ctx.now)
    bills = []
    for row in rows:
        stale = is_stale(row["status"], row["updated_at"] or row["created_at"], ctx.now)
        bills.append({
            "uploaded_at": _iso(row["created_at"]),
            "filename": row["original_filename"],
            "status": "failed" if stale else row["status"],
            "error": STALE_MESSAGE if stale else row["error"],
        })
    return {"status": args["status"], "bills": bills}
