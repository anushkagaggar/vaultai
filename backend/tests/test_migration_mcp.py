"""Guards the hand-written V9 migration (e9c1d5a7f3b2) on an in-memory SQLite database (never Neon): it is the
single head, it creates api_tokens and mcp_audit exactly as app/models/api_token.py declares, its constraints
hold, and downgrading removes both tables."""
from __future__ import annotations

import pytest
import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

import app.models  # noqa: F401  (registers every model, exactly like alembic/env.py)
from app.models.base import Base
from test_migration_feedback import BACKEND, load, run, table_of

MIGRATION = BACKEND / "alembic" / "versions" / "e9c1d5a7f3b2_add_api_tokens_and_mcp_audit.py"
TABLES = {"api_tokens", "mcp_audit"}


@pytest.fixture
def connection():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))   # stand-in for the FK target
        conn.execute(sa.text("INSERT INTO users (id) VALUES (1)"))
        yield conn


def test_it_is_the_single_head_on_top_of_the_feedback_migration():
    script = ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))
    assert script.get_heads() == ["e9c1d5a7f3b2"]
    assert script.get_revision("e9c1d5a7f3b2").down_revision == "d4f8a2c61e57"


def test_upgrade_matches_the_models(connection):
    run(connection, load(MIGRATION).upgrade)
    context = MigrationContext.configure(connection, opts={"compare_type": True})
    differences = [d for d in compare_metadata(context, Base.metadata) if table_of(d) in TABLES]
    assert differences == [], f"models and migration disagree: {differences}"


def test_constraints(connection):
    run(connection, load(MIGRATION).upgrade)
    token = ("INSERT INTO api_tokens (user_id, name, token_hash, prefix, scopes, created_at, expires_at) "
             "VALUES (1, 'n', '{h}', 'vat_x', '{s}', '2026-12-11', '2027-01-10')")
    connection.execute(sa.text(token.format(h="a" * 64, s="read")))
    connection.execute(sa.text(token.format(h="b" * 64, s="read write")))
    audit = ("INSERT INTO mcp_audit (token_id, user_id, tool, args_hash, status, duration_ms, created_at) "
             "VALUES (1, 1, 'spend_total', 'h', '{s}', 3, '2026-12-11')")
    connection.execute(sa.text(audit.format(s="ok")))
    for bad in (token.format(h="a" * 64, s="read"),            # same hash twice
                token.format(h="c" * 64, s="admin"),           # unknown scope
                audit.format(s="maybe")):                      # unknown status
        with pytest.raises(sa.exc.IntegrityError):
            with connection.begin_nested():
                connection.execute(sa.text(bad))


def test_downgrade_removes_both_tables(connection):
    module = load(MIGRATION)
    run(connection, module.upgrade)
    run(connection, module.downgrade)
    assert TABLES.isdisjoint(sa.inspect(connection).get_table_names())
