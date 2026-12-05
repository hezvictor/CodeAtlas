"""Rebuild the problem library for the Hydro-style online judge.

The old problem rows only contained the AI-assistant metadata. The OJ needs
judge configuration, per-user short ids, testdata files and submissions, so
this development-stage migration intentionally drops the problem-related
tables and recreates them. Chat messages keep their ``problem_id`` column but
the values are cleared before the old table is dropped.

Revision ID: 0022_oj_rebuild
Revises: 0021_model_usability
"""

import json

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0022_oj_rebuild"
down_revision = "0021_model_usability"
branch_labels = None
depends_on = None


_SYSTEM_PROBLEMS = [
    {
        "id": "00000000-0000-4000-8000-000000000001",
        "slug": "hello-world",
        "title": "Hello World",
        "difficulty": "入门",
        "tags": ["基础输出"],
        "statement": "输出一行 `Hello World`。",
        "input_description": "本题没有输入。",
        "output_description": "输出一行 `Hello World`。",
        "examples": [{"input": "", "output": "Hello World"}],
        "constraints": "无。",
        "judge_config": "type: default\ntime: 1s\nmemory: 256m\n",
    },
    {
        "id": "00000000-0000-4000-8000-000000000002",
        "slug": "a-plus-b",
        "title": "A + B Problem",
        "difficulty": "入门",
        "tags": ["基础输入输出", "数学"],
        "statement": "输入 $a$ 和 $b$，输出 $a+b$ 的结果。",
        "input_description": "一行两个正整数 $a$ 和 $b$。",
        "output_description": "一行一个正整数 $a+b$。",
        "examples": [{"input": "1 2", "output": "3"}],
        "constraints": "对于 100% 的数据，$1 \\le a, b \\le 10^9$。",
        "judge_config": "type: default\ntime: 1s\nmemory: 256m\n",
    },
    {
        "id": "00000000-0000-4000-8000-000000000003",
        "slug": "basic-io",
        "title": "基础输入输出",
        "difficulty": "入门",
        "tags": ["基础输入输出"],
        "statement": "读取一个整数和一个实数，并按指定顺序输出。",
        "input_description": "一行包含整数 $n$ 和实数 $x$。",
        "output_description": "输出 $n$ 和 $x$，中间用空格分隔。",
        "examples": [{"input": "7 3.5", "output": "7 3.5"}],
        "constraints": "$n$ 为 32 位有符号整数，$x$ 为有限实数。",
        "judge_config": "type: default\ntime: 1s\nmemory: 256m\n",
    },
    {
        "id": "00000000-0000-4000-8000-000000000004",
        "slug": "branch-judgment",
        "title": "分支判断",
        "difficulty": "入门",
        "tags": ["分支判断", "条件处理"],
        "statement": "给定整数 $n$，判断它是正数、负数还是零。",
        "input_description": "输入一个整数 $n$。",
        "output_description": "正数输出 `positive`，负数输出 `negative`，零输出 `zero`。",
        "examples": [{"input": "-2", "output": "negative"}],
        "constraints": "$-10^9 \\le n \\le 10^9$。",
        "judge_config": "type: default\ntime: 1s\nmemory: 256m\n",
    },
    {
        "id": "00000000-0000-4000-8000-000000000005",
        "slug": "simple-loop",
        "title": "简单循环",
        "difficulty": "入门",
        "tags": ["循环", "基础数学"],
        "statement": "给定 $n$，计算 $1$ 到 $n$ 的整数之和。",
        "input_description": "输入一个正整数 $n$。",
        "output_description": "输出 $1+2+\\cdots+n$ 的结果。",
        "examples": [{"input": "5", "output": "15"}],
        "constraints": "$1 \\le n \\le 10^5$。",
        "judge_config": "type: default\ntime: 1s\nmemory: 256m\n",
    },
]


def _seed_system_problems() -> None:
    statement = sa.text(
        """
        INSERT INTO problems (
            id, owner_user_id, source_type, slug, display_id, title, difficulty,
            tags, statement, input_description, output_description, examples,
            constraints, supported_languages, time_limit_ms, memory_limit_kb,
            judge_config, checker_type
        ) VALUES (
            CAST(:id AS uuid), NULL, 'system', :slug, NULL, :title, :difficulty,
            CAST(:tags AS jsonb), :statement, :input_description,
            :output_description, CAST(:examples AS jsonb), :constraints,
            CAST(:languages AS jsonb), 1000, 262144, :judge_config, 'default'
        )
        ON CONFLICT (slug) DO NOTHING
        """
    )
    rows = []
    for problem in _SYSTEM_PROBLEMS:
        rows.append(
            {
                **problem,
                "tags": json.dumps(problem["tags"], ensure_ascii=False),
                "examples": json.dumps(problem["examples"], ensure_ascii=False),
                "languages": json.dumps(["cpp17", "python3"]),
            }
        )
    op.get_bind().execute(statement, rows)


def upgrade() -> None:
    # Chat messages may point at problems that are about to be dropped. Keep the
    # column and index, but clear the values and rebuild the foreign key later.
    op.execute("ALTER TABLE messages DROP CONSTRAINT IF EXISTS fk_messages_problem_id")
    op.execute("UPDATE messages SET problem_id = NULL")
    op.execute("DROP TABLE IF EXISTS submission_cases, submissions, problem_files, problems CASCADE")

    op.create_table(
        "problems",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("source_type", sa.String(20), nullable=False, server_default="system"),
        sa.Column("slug", sa.String(160), nullable=False),
        sa.Column("display_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("difficulty", sa.String(30), nullable=False),
        sa.Column("tags", postgresql.JSONB(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("input_description", sa.Text(), nullable=False),
        sa.Column("output_description", sa.Text(), nullable=False),
        sa.Column("examples", postgresql.JSONB(), nullable=False),
        sa.Column("constraints", sa.Text(), nullable=False),
        sa.Column("supported_languages", postgresql.JSONB(), nullable=False),
        sa.Column("time_limit_ms", sa.Integer(), nullable=False, server_default="1000"),
        sa.Column("memory_limit_kb", sa.Integer(), nullable=False, server_default="262144"),
        sa.Column("judge_config", sa.Text(), nullable=False, server_default=""),
        sa.Column("checker_type", sa.String(20), nullable=False, server_default="default"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("slug", name="uq_problems_slug"),
    )
    op.create_index("ix_problems_owner_id", "problems", ["owner_user_id"])
    op.create_index("ix_problems_owner_updated", "problems", ["owner_user_id", "updated_at"])
    op.create_index("ix_problems_source_difficulty", "problems", ["source_type", "difficulty"])
    op.create_index(
        "uq_problems_owner_display",
        "problems",
        ["owner_user_id", "display_id"],
        unique=True,
        postgresql_where=sa.text("owner_user_id IS NOT NULL"),
    )

    op.create_table(
        "problem_files",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "problem_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("problems.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("content_type", sa.String(120), nullable=False, server_default="application/octet-stream"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "uq_problem_files_name",
        "problem_files",
        ["problem_id", "kind", "filename"],
        unique=True,
    )
    op.create_index("ix_problem_files_problem_kind", "problem_files", ["problem_id", "kind"])

    op.create_table(
        "submissions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "problem_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("problems.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("language", sa.String(20), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("time_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("memory_kb", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("compile_output", sa.Text(), nullable=True),
        sa.Column("stdout", sa.Text(), nullable=True),
        sa.Column("stderr", sa.Text(), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("type", sa.String(10), nullable=False, server_default="submit"),
        sa.Column("input", sa.Text(), nullable=True),
        sa.Column("judge_node", sa.String(100), nullable=True),
        sa.Column("rejudge_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("judged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_submissions_problem_created", "submissions", ["problem_id", "created_at"])
    op.create_index("ix_submissions_user_created", "submissions", ["user_id", "created_at"])
    op.create_index("ix_submissions_status_created", "submissions", ["status", "created_at"])
    op.create_index("ix_submissions_type_created", "submissions", ["type", "created_at"])
    op.create_index(
        "ix_submissions_queue",
        "submissions",
        ["status", "created_at"],
        postgresql_where=sa.text("status IN (0, 20, 21)"),
    )

    op.create_table(
        "submission_cases",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "submission_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("submissions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("case_no", sa.Integer(), nullable=False),
        sa.Column("subtask_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("time_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("memory_kb", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("input_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("output_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "uq_submission_cases_no",
        "submission_cases",
        ["submission_id", "case_no"],
        unique=True,
    )
    op.create_index("ix_submission_cases_submission", "submission_cases", ["submission_id"])

    op.create_foreign_key(
        "fk_messages_problem_id",
        "messages",
        "problems",
        ["problem_id"],
        ["id"],
        ondelete="SET NULL",
    )

    _seed_system_problems()


def downgrade() -> None:
    op.execute("ALTER TABLE messages DROP CONSTRAINT IF EXISTS fk_messages_problem_id")
    op.execute("UPDATE messages SET problem_id = NULL")
    op.execute("DROP TABLE IF EXISTS submission_cases, submissions, problem_files, problems CASCADE")

    op.create_table(
        "problems",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("source_type", sa.String(20), nullable=False, server_default="system"),
        sa.Column("slug", sa.String(160), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("difficulty", sa.String(30), nullable=False),
        sa.Column("tags", postgresql.JSONB(), nullable=False),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("input_description", sa.Text(), nullable=False),
        sa.Column("output_description", sa.Text(), nullable=False),
        sa.Column("examples", postgresql.JSONB(), nullable=False),
        sa.Column("constraints", sa.Text(), nullable=False),
        sa.Column("supported_languages", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("slug", name="uq_problems_slug"),
    )
    op.create_index("ix_problems_owner_id", "problems", ["owner_user_id"])
    op.create_index("ix_problems_source_difficulty", "problems", ["source_type", "difficulty"])
    op.create_foreign_key(
        "fk_messages_problem_id",
        "messages",
        "problems",
        ["problem_id"],
        ["id"],
        ondelete="SET NULL",
    )
