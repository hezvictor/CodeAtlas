"""Drop the unused problem search vector and first-token metric."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0018_drop_unused_columns"
down_revision = "0017_message_position"
branch_labels = None
depends_on = None


def upgrade():
    # problems.search_vector is only written by the 0007 seed and copied in 0011; the
    # runtime neither maintains nor queries it, and Chinese content cannot use
    # tsvector('simple') well. messages.first_token_latency_ms has no writer because
    # responses are not token-streamed.
    op.drop_index("ix_problems_search_vector", table_name="problems")
    op.drop_column("problems", "search_vector")
    op.drop_column("messages", "first_token_latency_ms")


def downgrade():
    op.add_column("messages", sa.Column("first_token_latency_ms", sa.Integer(), nullable=True))
    op.add_column("problems", sa.Column("search_vector", postgresql.TSVECTOR(), nullable=True))
    op.create_index("ix_problems_search_vector", "problems", ["search_vector"], postgresql_using="gin")
