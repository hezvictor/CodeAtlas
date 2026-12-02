"""add a real model-usability probe alongside the connectivity probe"""

from alembic import op
import sqlalchemy as sa

revision = "0021_model_usability"
down_revision = "0020_knowledge_kinds"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_configs",
        sa.Column("usability_status", sa.String(20), nullable=False, server_default="unverified"),
    )
    op.add_column("model_configs", sa.Column("usability_error", sa.Text(), nullable=True))
    op.add_column("model_configs", sa.Column("usability_tested_at", sa.DateTime(timezone=True), nullable=True))
    op.alter_column("model_configs", "usability_status", server_default=None)


def downgrade() -> None:
    op.drop_column("model_configs", "usability_tested_at")
    op.drop_column("model_configs", "usability_error")
    op.drop_column("model_configs", "usability_status")
