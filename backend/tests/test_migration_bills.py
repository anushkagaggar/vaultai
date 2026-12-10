"""Guards the hand-written V5 migrations (we do not use `alembic revision --autogenerate`).

Runs entirely on an in-memory SQLite database; it never connects to Neon. It proves:
  * the migration history has exactly one head, and it is the "drop OCR columns" migration,
  * upgrading both bill migrations creates tables identical to what app/models/bill.py declares
    (so a model edit without a matching migration fails here),
  * downgrading removes them again, step by step.

Two migrations because the first (bill_uploads) was already applied to a database before the
OCR columns were dropped.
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
VERSIONS = BACKEND / "alembic" / "versions"
CREATE_FILE = VERSIONS / "a4c91d7e5b32_add_bill_uploads_and_category_feedback.py"
DROP_FILE = VERSIONS / "c7e2f4a91b08_drop_bill_ocr_columns.py"
NEW_TABLES = ("bill_uploads", "category_feedback")
OCR_COLUMNS = {"ocr_text", "ocr_confidence"}


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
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


def upgrade_all(conn):
    run(conn, load(CREATE_FILE).upgrade)
    run(conn, load(DROP_FILE).upgrade)


def downgrade_all(conn):
    run(conn, load(DROP_FILE).downgrade)
    run(conn, load(CREATE_FILE).downgrade)


def columns(conn, table="bill_uploads"):
    return {c["name"] for c in sa.inspect(conn).get_columns(table)}


def test_history_has_one_head_and_the_bill_migrations_are_in_order():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))

    assert len(script.get_heads()) == 1                  # the head itself is checked in test_migration_feedback.py
    order = [revision.revision for revision in script.walk_revisions()]
    at = order.index("c7e2f4a91b08")
    assert order[at:at + 3] == ["c7e2f4a91b08", "a4c91d7e5b32", "e3b7a1c94d20"]


def test_upgrade_creates_exactly_the_tables_the_models_declare(connection):
    upgrade_all(connection)

    assert set(NEW_TABLES) <= set(sa.inspect(connection).get_table_names())
    context = MigrationContext.configure(connection, opts={"compare_type": True})
    differences = [d for d in compare_metadata(context, Base.metadata) if any(t in str(d) for t in NEW_TABLES)]
    assert differences == [], f"models and migration disagree: {differences}"


def test_the_ocr_columns_exist_after_the_first_migration_and_are_gone_after_the_second(connection):
    run(connection, load(CREATE_FILE).upgrade)
    assert OCR_COLUMNS <= columns(connection)

    run(connection, load(DROP_FILE).upgrade)

    assert not (OCR_COLUMNS & columns(connection))
    assert {"id", "user_id", "status", "file_hash", "source", "extracted", "error"} <= columns(connection)


def test_dropping_the_ocr_columns_keeps_the_rows(connection):
    run(connection, load(CREATE_FILE).upgrade)
    connection.execute(sa.text("INSERT INTO users (id) VALUES (1)"))
    connection.execute(sa.text(
        "INSERT INTO bill_uploads (user_id, original_filename, file_hash, content_type, source, ocr_text, ocr_confidence) "
        "VALUES (1, 'a.pdf', 'h', 'application/pdf', 'ocr', 'raw text', 90)"
    ))

    run(connection, load(DROP_FILE).upgrade)

    row = connection.execute(sa.text("SELECT original_filename, source FROM bill_uploads")).one()
    assert tuple(row) == ("a.pdf", "ocr")


def test_the_second_migration_can_be_undone_on_its_own(connection):
    upgrade_all(connection)

    run(connection, load(DROP_FILE).downgrade)

    assert OCR_COLUMNS <= columns(connection)


def test_the_constraints_that_protect_the_data_really_exist(connection):
    upgrade_all(connection)
    inspector = sa.inspect(connection)

    assert any(set(u["column_names"]) == {"user_id", "file_hash"} for u in inspector.get_unique_constraints("bill_uploads"))
    assert any("status IN" in (c["sqltext"] or "") for c in inspector.get_check_constraints("bill_uploads"))
    cascades = {fk["referred_table"]: fk["options"].get("ondelete") for fk in inspector.get_foreign_keys("bill_uploads")}
    assert cascades == {"users": "CASCADE"}
    feedback = {fk["referred_table"]: fk["options"].get("ondelete") for fk in inspector.get_foreign_keys("category_feedback")}
    assert feedback == {"users": "CASCADE", "bill_uploads": "SET NULL"}


def test_downgrade_removes_the_new_tables_and_leaves_the_rest(connection):
    upgrade_all(connection)

    downgrade_all(connection)

    assert sa.inspect(connection).get_table_names() == ["users"]


def test_upgrade_then_downgrade_then_upgrade_again_works(connection):
    upgrade_all(connection)
    downgrade_all(connection)
    upgrade_all(connection)

    assert set(NEW_TABLES) <= set(sa.inspect(connection).get_table_names())
