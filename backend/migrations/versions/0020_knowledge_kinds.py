"""replace free-form knowledge groups with two fixed knowledge kinds.

The product decision is that a user only owns two knowledge buckets: ``material``
(read by every chat mode) and ``code`` (style reference for solution answers).
Free-form groups, document scopes and the never-used ``citations.source_scope``
are removed. The migration also rebuilds the lexical index with CJK bigrams so
Chinese material is actually searchable by keyword.
"""

from alembic import op
import re
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0020_knowledge_kinds"
down_revision = "0019_model_configs"
branch_labels = None
depends_on = None

_CJK = "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_TOKEN = re.compile(rf"[{_CJK}]+|[A-Za-z0-9][A-Za-z0-9_+#.\-]*")


def _tokenize(text: str) -> str:
    """Self-contained copy of app.rag.tokenizer.tokenize for migration stability."""
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _TOKEN.finditer(text or ""):
        value = match.group(0)
        if re.match(rf"^[{_CJK}]", value):
            produced = [value] if len(value) == 1 else [value[i : i + 2] for i in range(len(value) - 1)]
        else:
            lowered = value.lower().strip("._-")
            produced = [lowered] if lowered and (len(lowered) >= 2 or lowered.isdigit()) else []
        for token in produced:
            if token in seen:
                continue
            seen.add(token)
            tokens.append(token)
    return " ".join(tokens)


def _reindex_search_vectors(connection) -> None:
    last = None
    while True:
        if last is None:
            rows = connection.execute(
                sa.text(
                    """
                    SELECT ch.id, ch.content, ch.section_path, d.title
                    FROM document_chunks AS ch
                    JOIN document_versions AS v ON v.id = ch.document_version_id
                    JOIN documents AS d ON d.id = v.document_id
                    ORDER BY ch.id
                    LIMIT 500
                    """
                )
            ).all()
        else:
            rows = connection.execute(
                sa.text(
                    """
                    SELECT ch.id, ch.content, ch.section_path, d.title
                    FROM document_chunks AS ch
                    JOIN document_versions AS v ON v.id = ch.document_version_id
                    JOIN documents AS d ON d.id = v.document_id
                    WHERE ch.id > :last
                    ORDER BY ch.id
                    LIMIT 500
                    """
                ),
                {"last": last},
            ).all()
        if not rows:
            return
        for row in rows:
            text = _tokenize("\n".join(part for part in (row.title, row.section_path, row.content) if part))
            connection.execute(
                sa.text("UPDATE document_chunks SET search_vector = to_tsvector('simple', :text) WHERE id = :id"),
                {"text": text, "id": row.id},
            )
        last = rows[-1].id


def upgrade() -> None:
    op.add_column("documents", sa.Column("kind", sa.String(20), nullable=False, server_default="material"))
    op.create_check_constraint("ck_documents_kind", "documents", "kind IN ('material', 'code')")
    # Best-effort mapping: a legacy group named like "code" becomes the code bucket.
    op.execute(
        """
        UPDATE documents SET kind = 'code' WHERE group_id IN (
            SELECT id FROM knowledge_groups WHERE lower(name) IN ('代码', 'code', '源码')
        )
        """
    )

    op.add_column("citations", sa.Column("document_kind_snapshot", sa.String(20)))
    op.execute(
        """
        UPDATE citations AS c SET document_kind_snapshot = d.kind
        FROM document_chunks AS ch
        JOIN document_versions AS v ON v.id = ch.document_version_id
        JOIN documents AS d ON d.id = v.document_id
        WHERE c.chunk_id = ch.id
        """
    )

    op.create_table(
        "message_sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("title_snapshot", sa.String(200)),
        sa.Column("filename_snapshot", sa.String(255)),
        sa.Column("cited", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("best_score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_message_sources_message_id", "message_sources", ["message_id"])
    op.create_index(
        "uq_message_sources_message_document", "message_sources", ["message_id", "document_id", "kind"], unique=True
    )
    # Backfill what is still knowable: documents that were actually cited.
    op.execute(
        """
        INSERT INTO message_sources
            (id, message_id, document_id, kind, title_snapshot, filename_snapshot, cited, best_score, created_at)
        SELECT gen_random_uuid(), c.message_id, d.id, d.kind, d.title, v.original_filename, true, c.score, c.created_at
        FROM citations AS c
        JOIN document_chunks AS ch ON ch.id = c.chunk_id
        JOIN document_versions AS v ON v.id = ch.document_version_id
        JOIN documents AS d ON d.id = v.document_id
        WHERE c.is_valid
        ON CONFLICT (message_id, document_id, kind) DO NOTHING
        """
    )

    op.drop_column("documents", "group_id")
    op.drop_column("documents", "scope")
    op.drop_table("knowledge_groups")
    op.drop_column("citations", "group_name_snapshot")
    op.drop_column("citations", "source_scope")
    op.create_index("ix_documents_user_kind_updated", "documents", ["user_id", "kind", "updated_at"])

    _reindex_search_vectors(op.get_bind())


def downgrade() -> None:
    op.create_table(
        "knowledge_groups",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("user_id", "name", name="uq_knowledge_groups_user_name"),
    )
    op.create_index("ix_knowledge_groups_user_id", "knowledge_groups", ["user_id"])
    op.add_column("documents", sa.Column("group_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "documents_group_id_fkey", "documents", "knowledge_groups", ["group_id"], ["id"], ondelete="CASCADE"
    )
    op.add_column(
        "documents", sa.Column("scope", sa.String(20), nullable=False, server_default="long_term")
    )
    op.execute(
        """
        INSERT INTO knowledge_groups (id, user_id, name, description, created_at, updated_at)
        SELECT gen_random_uuid(), u.id, k.name, NULL, now(), now()
        FROM users AS u CROSS JOIN (VALUES ('资料'), ('代码')) AS k(name)
        """
    )
    op.execute(
        """
        UPDATE documents AS d SET group_id = g.id
        FROM knowledge_groups AS g
        WHERE g.user_id = d.user_id AND g.name = CASE d.kind WHEN 'code' THEN '代码' ELSE '资料' END
        """
    )
    op.create_index("ix_documents_user_group_updated", "documents", ["user_id", "group_id", "updated_at"])
    op.create_index("ix_documents_user_scope_updated", "documents", ["user_id", "scope", "updated_at"])

    op.add_column("citations", sa.Column("group_name_snapshot", sa.String(100)))
    op.add_column(
        "citations",
        sa.Column("source_scope", sa.String(20), nullable=False, server_default="long_term"),
    )
    op.execute(
        """
        UPDATE citations SET group_name_snapshot =
            CASE document_kind_snapshot WHEN 'code' THEN '代码' ELSE '资料' END
        """
    )
    op.drop_column("citations", "document_kind_snapshot")
    op.drop_table("message_sources")
    op.drop_index("ix_documents_user_kind_updated", table_name="documents")
    op.drop_constraint("ck_documents_kind", "documents", type_="check")
    op.drop_column("documents", "kind")

    connection = op.get_bind()
    connection.execute(sa.text("UPDATE document_chunks SET search_vector = to_tsvector('simple', content)"))
