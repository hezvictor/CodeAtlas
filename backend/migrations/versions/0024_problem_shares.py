"""Server-side problem share snapshots addressed by a short code.

Revision ID: 0024_problem_shares
Revises: 0023_agent_tools
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0024_problem_shares"
down_revision = "0023_agent_tools"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "problem_shares",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "problem_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("problems.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("include_testdata", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("testdata_prefix", sa.String(500), nullable=True),
        sa.Column("testdata_size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("import_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index("ix_problem_shares_owner", "problem_shares", ["owner_user_id", "created_at"])
    op.create_index("ix_problem_shares_problem", "problem_shares", ["problem_id"])
    op.create_index("ix_problem_shares_code", "problem_shares", ["code"], unique=True)
    op.alter_column("problem_shares", "include_testdata", server_default=None)
    op.alter_column("problem_shares", "testdata_size_bytes", server_default=None)
    op.alter_column("problem_shares", "import_count", server_default=None)


def downgrade() -> None:
    op.drop_index("ix_problem_shares_code", table_name="problem_shares")
    op.drop_index("ix_problem_shares_problem", table_name="problem_shares")
    op.drop_index("ix_problem_shares_owner", table_name="problem_shares")
    op.drop_table("problem_shares")
