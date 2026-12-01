"""Guards the hand-written V5 migration (we do not use `alembic revision --autogenerate`).

Runs entirely on an in-memory SQLite database; it never connects to Neon. It proves:
  * the migration history has exactly one head, and it is the bills migration,
  * upgrade() creates tables identical to what app/models/bill.py declares (so a model edit
    without a matching migration fails here),
  * downgrade() removes them again.
"""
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
MIGRATION_FILE = BACKEND / "alembic" / "versions" / "a4c91d7e5b32_add_bill_uploads_and_category_feedback.py"
NEW_TABLES = ("bill_uploads", "category_feedback")


def load_migration():
    spec = importlib.util.spec_from_file_location("bills_migration", MIGRATION_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def connection():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        # Stand-in for the existing users table, so the new foreign keys have a target.
        conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        yield conn


def run(conn, fn):
    with Operations.context(MigrationContext.configure(conn)):
        fn()


def test_history_has_one_head_and_it_is_the_bills_migration():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert script.get_heads() == ["a4c91d7e5b32"]
    newest = [revision.revision for revision in script.walk_revisions()][:2]
    assert newest == ["a4c91d7e5b32", "e3b7a1c94d20"]          # applied after the expenses CHECK migration


def test_upgrade_creates_exactly_the_tables_the_models_declare(connection):
    migration = load_migration()

    run(connection, migration.upgrade)

    assert set(NEW_TABLES) <= set(sa.inspect(connection).get_table_names())
    context = MigrationContext.configure(connection, opts={"compare_type": True})
    differences = [d for d in compare_metadata(context, Base.metadata) if any(t in str(d) for t in NEW_TABLES)]
    assert differences == [], f"models and migration disagree: {differences}"


def test_the_constraints_that_protect_the_data_really_exist(connection):
    run(connection, load_migration().upgrade)
    inspector = sa.inspect(connection)

    assert any(set(u["column_names"]) == {"user_id", "file_hash"} for u in inspector.get_unique_constraints("bill_uploads"))
    assert any("status IN" in (c["sqltext"] or "") for c in inspector.get_check_constraints("bill_uploads"))
    cascades = {fk["referred_table"]: fk["options"].get("ondelete") for fk in inspector.get_foreign_keys("bill_uploads")}
    assert cascades == {"users": "CASCADE"}
    feedback = {fk["referred_table"]: fk["options"].get("ondelete") for fk in inspector.get_foreign_keys("category_feedback")}
    assert feedback == {"users": "CASCADE", "bill_uploads": "SET NULL"}


def test_downgrade_removes_the_new_tables_and_leaves_the_rest(connection):
    migration = load_migration()
    run(connection, migration.upgrade)

    run(connection, migration.downgrade)

    assert sa.inspect(connection).get_table_names() == ["users"]


def test_upgrade_then_downgrade_then_upgrade_again_works(connection):
    migration = load_migration()

    run(connection, migration.upgrade)
    run(connection, migration.downgrade)
    run(connection, migration.upgrade)

    assert set(NEW_TABLES) <= set(sa.inspect(connection).get_table_names())
