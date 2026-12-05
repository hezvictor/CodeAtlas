"""Agent tool calling, testdata verification state and human confirmations.

Revision ID: 0023_agent_tools
Revises: 0022_oj_rebuild
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0023_agent_tools"
down_revision = "0022_oj_rebuild"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- model capability -------------------------------------------------
    op.add_column(
        "model_configs",
        sa.Column("tool_capability", sa.String(20), nullable=False, server_default="unknown"),
    )
    op.add_column("model_configs", sa.Column("tool_probe_error", sa.Text(), nullable=True))
    op.add_column(
        "model_configs", sa.Column("tool_tested_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.alter_column("model_configs", "tool_capability", server_default=None)

    # --- agent budgets ----------------------------------------------------
    op.add_column(
        "chat_runs", sa.Column("tool_calls", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "chat_runs", sa.Column("tool_rounds", sa.Integer(), nullable=False, server_default="0")
    )
    op.alter_column("chat_runs", "tool_calls", server_default=None)
    op.alter_column("chat_runs", "tool_rounds", server_default=None)

    # --- conversation-level tool summary ----------------------------------
    op.add_column("messages", sa.Column("tool_summary", sa.JSON(), nullable=True))

    # --- problem testdata lifecycle ---------------------------------------
    op.add_column(
        "problems",
        sa.Column("testdata_status", sa.String(20), nullable=False, server_default="unknown"),
    )
    op.add_column(
        "problems", sa.Column("testdata_verified_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("problems", sa.Column("testdata_verification_method", sa.String(20), nullable=True))
    op.add_column("problems", sa.Column("testdata_error", sa.Text(), nullable=True))
    op.alter_column("problems", "testdata_status", server_default=None)

    # --- tool audit / idempotency -----------------------------------------
    op.create_table(
        "tool_invocations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "message_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("tool_call_id", sa.String(120), nullable=False),
        sa.Column("tool_name", sa.String(80), nullable=False),
        sa.Column("arguments_hash", sa.String(64), nullable=False),
        sa.Column("arguments_summary", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="running"),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "uq_tool_invocations_run_call",
        "tool_invocations",
        ["run_id", "tool_call_id"],
        unique=True,
    )
    op.create_index("ix_tool_invocations_message", "tool_invocations", ["message_id"])

    # --- human confirmation actions ---------------------------------------
    op.create_table(
        "tool_actions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "message_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_tool_actions_status", "tool_actions", ["status", "expires_at"])
    op.create_index("ix_tool_actions_message", "tool_actions", ["message_id"])


def downgrade() -> None:
    op.drop_index("ix_tool_actions_message", table_name="tool_actions")
    op.drop_index("ix_tool_actions_status", table_name="tool_actions")
    op.drop_table("tool_actions")
    op.drop_index("ix_tool_invocations_message", table_name="tool_invocations")
    op.drop_index("uq_tool_invocations_run_call", table_name="tool_invocations")
    op.drop_table("tool_invocations")
    op.drop_column("problems", "testdata_error")
    op.drop_column("problems", "testdata_verification_method")
    op.drop_column("problems", "testdata_verified_at")
    op.drop_column("problems", "testdata_status")
    op.drop_column("messages", "tool_summary")
    op.drop_column("chat_runs", "tool_rounds")
    op.drop_column("chat_runs", "tool_calls")
    op.drop_column("model_configs", "tool_tested_at")
    op.drop_column("model_configs", "tool_probe_error")
    op.drop_column("model_configs", "tool_capability")
