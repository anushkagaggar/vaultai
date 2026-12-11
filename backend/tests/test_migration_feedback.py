"""Guards the hand-written V7 feedback migration (d4f8a2c61e57) on an in-memory SQLite database (never Neon):
it is the single head, it creates the feedback table exactly as app/models/feedback.py declares, it adds trace_id
to plans and insight_executions, and downgrading undoes all of it."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory

import app.models  # noqa: F401  (registers every model, exactly like alembic/env.py)
from app.models.base import Base

BACKEND = Path(__file__).resolve().parent.parent
MIGRATION = BACKEND / "alembic" / "versions" / "d4f8a2c61e57_add_feedback_and_trace_ids.py"


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def connection():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        # Stand-ins for the existing tables that get a trace_id column.
        conn.execute(sa.text("CREATE TABLE plans (id INTEGER PRIMARY KEY)"))
        conn.execute(sa.text("CREATE TABLE insight_executions (id INTEGER PRIMARY KEY)"))
        yield conn


def run(conn, fn):
    with Operations.context(MigrationContext.configure(conn)):
        fn()


def table_of(diff) -> str | None:
    """The table a compare_metadata difference is about. Matching on text would also catch category_feedback."""
    first = diff[0] if isinstance(diff, list) else diff      # modify_* differences come wrapped in a list
    for part in first[1:]:
        if isinstance(part, sa.Table):
            return part.name
        if isinstance(part, (sa.Column, sa.Index)) and part.table is not None:
            return part.table.name
        if isinstance(part, sa.Constraint) and part.table is not None:
            return part.table.name
        if isinstance(part, str) and first[0].startswith("modify_"):
            return first[2]                                  # ("modify_type", schema, table, column, ...)
        if isinstance(part, str) and first[0] in ("add_column", "remove_column"):
            return first[2]                                  # ("add_column", schema, table, Column)
    return None


def columns(conn, table):
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def test_it_sits_on_top_of_the_bill_migrations():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))
    assert len(script.get_heads()) == 1                  # the head itself is checked in test_migration_mcp.py
    assert script.get_revision("d4f8a2c61e57").down_revision == "c7e2f4a91b08"


def test_upgrade_matches_the_model_and_adds_the_trace_ids(connection):
    run(connection, load(MIGRATION).upgrade)

    context = MigrationContext.configure(connection, opts={"compare_type": True})
    differences = [d for d in compare_metadata(context, Base.metadata) if table_of(d) == "feedback"]
    assert differences == [], f"models and migration disagree: {differences}"
    assert "trace_id" in columns(connection, "plans") and "trace_id" in columns(connection, "insight_executions")


def test_one_vote_per_user_and_answer_and_only_plus_or_minus_one(connection):
    run(connection, load(MIGRATION).upgrade)
    insert = "INSERT INTO feedback (user_id, target_type, target_id, rating) VALUES (1, '{t}', 7, {r})"
    connection.execute(sa.text(insert.format(t="plan", r=1)))
    for bad in (insert.format(t="plan", r=-1), insert.format(t="plan", r=5).replace("7", "8"),
                insert.format(t="expense", r=1).replace("7", "9")):
        with pytest.raises(sa.exc.IntegrityError):
            with connection.begin_nested():
                connection.execute(sa.text(bad))


def test_downgrade_undoes_everything(connection):
    module = load(MIGRATION)
    run(connection, module.upgrade)
    run(connection, module.downgrade)

    assert "feedback" not in sa.inspect(connection).get_table_names()
    assert "trace_id" not in columns(connection, "plans") | columns(connection, "insight_executions")
