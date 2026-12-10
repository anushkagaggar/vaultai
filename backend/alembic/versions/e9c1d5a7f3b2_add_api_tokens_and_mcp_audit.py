"""api_tokens and mcp_audit tables (V9 MCP gateway)

Hand-written to match app/models/api_token.py. Only additions (two new tables), so the running app,
which does not know them yet, keeps working while this is applied.

Revision ID: e9c1d5a7f3b2
Revises: d4f8a2c61e57
Create Date: 2026-12-11 00:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'e9c1d5a7f3b2'
down_revision: Union[str, Sequence[str], None] = 'd4f8a2c61e57'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "api_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("prefix", sa.String(length=12), nullable=False),
        sa.Column("scopes", sa.String(length=40), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_api_tokens_token_hash"),
        sa.CheckConstraint("scopes IN ('read', 'read write')", name="ck_api_tokens_scopes"),
    )
    op.create_index("ix_api_tokens_user_id", "api_tokens", ["user_id"])

    op.create_table(
        "mcp_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("token_id", sa.Integer(), sa.ForeignKey("api_tokens.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("tool", sa.String(length=60), nullable=False),
        sa.Column("args_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("error", sa.String(length=200), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('ok', 'error', 'denied', 'rate_limited')", name="ck_mcp_audit_status"),
    )
    op.create_index("ix_mcp_audit_user_created", "mcp_audit", ["user_id", "created_at"])
    op.create_index("ix_mcp_audit_token_id", "mcp_audit", ["token_id"])


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_mcp_audit_token_id", table_name="mcp_audit")
    op.drop_index("ix_mcp_audit_user_created", table_name="mcp_audit")
    op.drop_table("mcp_audit")
    op.drop_index("ix_api_tokens_user_id", table_name="api_tokens")
    op.drop_table("api_tokens")
