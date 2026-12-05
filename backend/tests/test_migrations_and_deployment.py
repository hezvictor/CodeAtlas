"""迁移链、数据库结构与部署编排文件的静态/结构性测试。"""

import re
from pathlib import Path

import pytest
import yaml
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"


def _script_directory() -> ScriptDirectory:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "migrations"))
    return ScriptDirectory.from_config(config)


class TestMigrationScripts:
    def test_single_head(self):
        """多 head 会让 alembic upgrade head 变得不确定，必须只有一个。"""
        heads = _script_directory().get_heads()
        assert heads == ["0024_problem_shares"]

    def test_revision_chain_is_linear_and_complete(self):
        """从 base 到 head 必须是一条无分支、无断档的链。"""
        script = _script_directory()
        revisions = list(script.walk_revisions())
        assert len(revisions) == 24

        for current, parent in zip(revisions, revisions[1:], strict=False):
            assert current.down_revision == (parent.revision if parent else None)

    def test_revision_ids_are_ordered(self):
        ids = [revision.revision for revision in _script_directory().walk_revisions()]
        assert ids == sorted(ids, reverse=True)


@pytest.mark.integration
class TestDatabaseSchema:
    async def test_alembic_version_matches_head(self, session):
        version = await session.scalar(text("SELECT version_num FROM alembic_version"))
        assert version == "0024_problem_shares"

    async def test_pgvector_extension_is_enabled(self, session):
        """向量检索依赖 pgvector 扩展，缺了它上传索引会直接失败。"""
        assert await session.scalar(text("SELECT extname FROM pg_extension WHERE extname = 'vector'")) == "vector"

    async def test_embedding_column_matches_configured_dimensions(self, session):
        from app.config import get_settings

        column_type = await session.scalar(
            text(
                """
                SELECT format_type(a.atttypid, a.atttypmod)
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                WHERE c.relname = 'document_chunks' AND a.attname = 'embedding'
                """
            )
        )
        assert column_type == f"vector({get_settings().embedding_dimensions})"

    async def test_checkpoint_tables_exist_for_langgraph(self, session):
        """Agent 运行依赖 PostgreSQL checkpoint 表，且由迁移维护。"""
        tables = set(
            (
                await session.scalars(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            ).all()
        )
        assert {"checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"} <= tables

    async def test_core_tables_exist(self, session):
        tables = set(
            (
                await session.scalars(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
            ).all()
        )
        expected = {
            "users",
            "refresh_tokens",
            "conversations",
            "messages",
            "problems",
            "problem_files",
            "submissions",
            "submission_cases",
            "documents",
            "document_versions",
            "document_chunks",
            "document_jobs",
            "citations",
            "message_sources",
            "model_configs",
            "chat_runs",
        }
        assert expected <= tables
        assert "knowledge_groups" not in tables
        assert not {"model_connections", "chat_models", "embedding_configs", "reranker_configs"} & tables

    async def test_unique_active_run_index_prevents_duplicates(self, session):
        """同一会话只能有一个活跃 run，由部分唯一索引兜底。"""
        index = await session.scalar(
            text("SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_chat_runs_active_conversation'")
        )
        assert index is not None
        assert "UNIQUE" in index
        assert "queued" in index


class TestComposeFile:
    @pytest.fixture(scope="class")
    def compose(self) -> dict:
        with (REPO_ROOT / "docker-compose.yml").open(encoding="utf-8") as handle:
            return yaml.safe_load(handle)

    def test_declares_expected_services(self, compose):
        assert set(compose["services"]) == {
            "backend",
            "worker",
            "frontend",
            "postgres",
            "redis",
            "redis-ephemeral",
            "minio",
            "backend-test",
            "judge-sandbox",
            "judge-worker",
        }

    def test_worker_reuses_backend_image(self, compose):
        """worker 不能单独构建，否则代码与数据库结构会错位。"""
        assert compose["services"]["worker"].get("build") is None
        assert compose["services"]["worker"]["image"] == compose["services"]["backend"]["image"]

    def test_backend_waits_for_healthy_dependencies(self, compose):
        depends = compose["services"]["backend"]["depends_on"]
        assert depends["postgres"]["condition"] == "service_healthy"
        assert depends["redis"]["condition"] == "service_healthy"
        assert depends["minio"]["condition"] == "service_healthy"

    def test_databases_are_not_published_on_the_host(self, compose):
        """PostgreSQL 与 Redis 只应通过容器网络访问。"""
        assert "ports" not in compose["services"]["postgres"]
        assert "ports" not in compose["services"]["redis"]

    def test_container_internal_endpoints_use_service_names(self, compose):
        env = compose["services"]["backend"]["environment"]
        assert "@postgres:5432/" in env["DATABASE_URL"]
        assert env["REDIS_URL"].startswith("redis://redis:")
        assert env["S3_ENDPOINT"] == "http://minio:9000"

    def test_named_volumes_preserve_state(self, compose):
        assert {"postgres_data", "redis_data", "minio_data", "judge_cache"} <= set(
            compose["volumes"]
        )

    def test_backend_healthcheck_hits_ready(self, compose):
        healthcheck = compose["services"]["backend"]["healthcheck"]
        assert healthcheck["test"][0] == "CMD"
        assert "/ready" in " ".join(healthcheck["test"])

    def test_test_service_is_opt_in_profile(self, compose):
        assert compose["services"]["backend-test"]["profiles"] == ["test"]


class TestDockerfiles:
    def test_base_images_are_digest_pinned(self):
        """基础镜像按 digest 固定，构建结果才可复现。"""
        for path in ["backend/Dockerfile", "frontend/Dockerfile", "infra/minio/Dockerfile"]:
            # utf-8-sig 去掉可能存在的 BOM，避免它破坏行首匹配。
            content = (REPO_ROOT / path).read_text(encoding="utf-8-sig")
            assert re.search(r"^FROM \S+@sha256:[0-9a-f]{64}", content, re.MULTILINE), path

    def test_backend_installs_from_lockfile_and_runs_migrations(self):
        content = (BACKEND_ROOT / "Dockerfile").read_text(encoding="utf-8")
        assert "uv sync --frozen" in content
        assert "alembic upgrade head" in content
        assert "uvicorn app.main:app" in content

    def test_frontend_builds_next_app_in_stages(self):
        content = (REPO_ROOT / "frontend/Dockerfile").read_text(encoding="utf-8")
        assert content.count("FROM ") >= 3
        assert "npm ci" in content
        assert "npm run build" in content
        assert '"run", "start"' in content or "npm run start" in content

    def test_test_image_installs_dev_dependencies(self):
        content = (BACKEND_ROOT / "Dockerfile.test").read_text(encoding="utf-8")
        assert "--group dev" in content
        assert "pytest" in content


class TestCiWorkflow:
    @pytest.fixture(scope="class")
    def workflow(self) -> dict:
        with (REPO_ROOT / ".github/workflows/ci.yml").open(encoding="utf-8") as handle:
            return yaml.safe_load(handle)

    def test_jobs_cover_unit_integration_and_frontend(self, workflow):
        assert {"backend-unit", "backend-integration", "frontend"} <= set(workflow["jobs"])

    def test_backend_jobs_run_pytest_and_ruff(self, workflow):
        unit_steps = " ".join(str(step.get("run", "")) for step in workflow["jobs"]["backend-unit"]["steps"])
        assert "ruff check" in unit_steps
        assert "pytest" in unit_steps
        assert "-m \"not integration\"" in unit_steps

    def test_integration_job_provisions_isolated_services(self, workflow):
        steps = " ".join(str(step.get("run", "")) for step in workflow["jobs"]["backend-integration"]["steps"])
        assert "infra/compose.agent-test.yml" in steps
        assert "alembic upgrade head" in steps
        assert "pytest" in steps
        assert "--cov-fail-under" in steps

    def test_frontend_job_runs_tests_lint_typecheck_build(self, workflow):
        steps = " ".join(str(step.get("run", "")) for step in workflow["jobs"]["frontend"]["steps"])
        for command in ["npm test", "npm run lint", "npm run typecheck", "npm run build"]:
            assert command in steps


class TestEnvTemplate:
    def test_template_documents_required_settings(self):
        content = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        for key in [
            "DATABASE_URL",
            "REDIS_URL",
            "EPHEMERAL_REDIS_URL",
            "JWT_SECRET_KEY",
            "MODEL_CREDENTIAL_ENCRYPTION_KEY",
            "EMBEDDING_DIMENSIONS",
            "S3_BUCKET",
        ]:
            assert key in content, key

    def test_template_holds_no_model_credentials(self):
        """模型凭证只能由用户在页面上配置，模板里不能留任何密钥占位。"""
        content = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        assert "DASHSCOPE_API_KEY" not in content
        assert "sk-" not in content
