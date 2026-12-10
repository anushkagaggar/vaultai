"""Read-only data tools for the planned "Ask your data" agent.

    periods.py   period names -> dates (code decides, never the LLM)
    args.py      argument specs and validation
    queries.py   the SQL layer: every SELECT, user_id first
    spending.py  expense tools (totals, breakdowns, comparisons, trends, averages, lists)
    records.py   saved plans and bill uploads
    registry.py  TOOLS and run_tool (read-only transaction, statement timeout)

Use `run_tool(name, args, user_id=current_user.id)`. The catalogue the eval questions are written
against is evals/datasets/data_tools.json; tests keep it and TOOLS identical.
"""
from app.tools.args import BadArgs, ToolError, UnknownTool
from app.tools.registry import TOOLS, run_tool

__all__ = ["TOOLS", "run_tool", "ToolError", "BadArgs", "UnknownTool"]
