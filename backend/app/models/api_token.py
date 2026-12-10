"""V9 MCP gateway tables.

ApiToken  a personal access token an MCP client (Claude Desktop, the MCP Inspector) sends as
          `Authorization: Bearer vat_...`. Only the SHA-256 of the token is stored; the token itself
          is shown once, when it is created. A token belongs to one user and carries scopes
          ("read", or "read write"). Revoking sets revoked_at; rows are never deleted, so the
          audit log keeps pointing at them.
McpAudit  one row per MCP tool call: which token, which tool, a hash of the arguments (never the
          arguments themselves, which can hold text the user typed), the outcome and how long it took.

Timestamps are naive UTC, set in Python (like bill_uploads), so SQLite tests and Postgres agree.
"""
from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint

from app.models.base import Base

TOKEN_SCOPES = ("read", "write")
AUDIT_STATUSES = ("ok", "error", "denied", "rate_limited")


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ApiToken(Base):
    __tablename__ = "api_tokens"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(60), nullable=False)                    # the user's label, e.g. "Claude Desktop"
    token_hash = Column(String(64), nullable=False)               # sha256 hex of the full token
    prefix = Column(String(12), nullable=False)                  # "vat_" + 8 characters, to recognise it in the UI
    scopes = Column(String(40), nullable=False, default="read")  # space-separated subset of TOKEN_SCOPES
    created_at = Column(DateTime, nullable=False, default=utcnow)
    last_used_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=False)
    revoked_at = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_api_tokens_token_hash"),
        CheckConstraint("scopes IN ('read', 'read write')", name="ck_api_tokens_scopes"),
    )

    @property
    def scope_set(self) -> frozenset[str]:
        return frozenset((self.scopes or "").split())


class McpAudit(Base):
    __tablename__ = "mcp_audit"

    id = Column(Integer, primary_key=True)
    token_id = Column(Integer, ForeignKey("api_tokens.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, nullable=False)
    tool = Column(String(60), nullable=False)
    args_hash = Column(String(64), nullable=False)               # sha256 of the arguments as sorted JSON
    status = Column(String(20), nullable=False)                  # one of AUDIT_STATUSES
    error = Column(String(200), nullable=True)                   # short reason when status is not "ok"
    duration_ms = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=utcnow)

    __table_args__ = (
        CheckConstraint(
            "status IN ('ok', 'error', 'denied', 'rate_limited')", name="ck_mcp_audit_status"
        ),
        Index("ix_mcp_audit_user_created", "user_id", "created_at"),
        Index("ix_mcp_audit_token_id", "token_id"),
    )
