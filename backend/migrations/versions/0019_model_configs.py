"""replace legacy model connections with independent model configuration cards.

The legacy tables are intentionally dropped without copying their rows: the
product decision was to remove the old connection/model/default-model feature
completely and require users to enter their credentials again.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0019_model_configs"
down_revision = "0018_drop_unused_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_configs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("model_name", sa.String(200), nullable=False),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=False),
        sa.Column("api_key_nonce", sa.String(100), nullable=False),
        sa.Column("context_window_tokens", sa.Integer(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("status", sa.String(20), nullable=False, server_default="unverified"),
        sa.Column("verification_error", sa.Text(), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_model_configs_user_kind", "model_configs", ["user_id", "kind"])
    op.create_index(
        "uq_model_configs_enabled_kind",
        "model_configs",
        ["user_id", "kind"],
        unique=True,
        postgresql_where=sa.text("enabled"),
    )

    # Remove every legacy model-selection chain. Dropping the columns also drops
    # the dependent indexes and foreign keys.
    op.drop_column("chat_runs", "chat_model_id")
    op.drop_column("chat_runs", "tool_calls")
    op.drop_column("chat_runs", "tool_rounds")
    op.drop_column("messages", "chat_model_id")
    op.drop_column("conversations", "selected_chat_model_id")
    op.drop_column("users", "default_chat_model_id")

    op.drop_table("chat_models")
    op.drop_table("model_connections")
    op.drop_table("embedding_configs")
    op.drop_table("reranker_configs")

    # Model names are user supplied up to 200 characters; keep the historical
    # snapshot column and the display column aligned.
    op.alter_column("messages", "model", existing_type=sa.String(100), type_=sa.String(200), existing_nullable=True)


def downgrade() -> None:
    op.create_table(
        "model_connections",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=False),
        sa.Column("api_key_nonce", sa.String(100), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_model_connections_user_id", "model_connections", ["user_id"])
    op.create_index("ix_model_connections_user_updated", "model_connections", ["user_id", "updated_at"])

    op.create_table(
        "chat_models",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("connection_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("model_connections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("source", sa.String(20), nullable=False, server_default="manual"),
        sa.Column("status", sa.String(20), nullable=False, server_default="unverified"),
        sa.Column("verification_error", sa.Text(), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("capabilities", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("context_window_tokens", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("connection_id", "name", name="uq_chat_models_connection_name"),
    )
    op.create_index("ix_chat_models_connection_status", "chat_models", ["connection_id", "status"])

    op.create_table(
        "embedding_configs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=False),
        sa.Column("api_key_nonce", sa.String(100), nullable=False),
        sa.Column("model_name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="unverified"),
        sa.Column("verification_error", sa.Text(), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", name="uq_embedding_configs_user_id"),
    )

    op.create_table(
        "reranker_configs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=False),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=False),
        sa.Column("api_key_nonce", sa.String(100), nullable=False),
        sa.Column("model_name", sa.String(120), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="unverified"),
        sa.Column("verification_error", sa.Text(), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", name="uq_reranker_configs_user_id"),
    )

    op.add_column("users", sa.Column("default_chat_model_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("conversations", sa.Column("selected_chat_model_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_index("ix_conversations_selected_chat_model_id", "conversations", ["selected_chat_model_id"])
    op.add_column("messages", sa.Column("chat_model_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_index("ix_messages_chat_model_id", "messages", ["chat_model_id"])
    op.add_column("chat_runs", sa.Column("chat_model_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("chat_models.id", ondelete="CASCADE"), nullable=True))
    op.add_column("chat_runs", sa.Column("tool_calls", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("chat_runs", sa.Column("tool_rounds", sa.Integer(), nullable=False, server_default="0"))
    op.alter_column("messages", "model", existing_type=sa.String(200), type_=sa.String(100), existing_nullable=True,
                    postgresql_using="left(model, 100)")

    op.drop_index("uq_model_configs_enabled_kind", table_name="model_configs")
    op.drop_index("ix_model_configs_user_kind", table_name="model_configs")
    op.drop_table("model_configs")
