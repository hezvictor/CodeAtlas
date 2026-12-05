"""CodeAtlas 后端测试套件的共享配置与夹具。

强制把整个进程指向 ``infra/compose.agent-test.yml`` 提供的隔离测试服务，
这样即使开发者 shell 里残留了生产变量，测试也绝不会碰到真实数据库：任何
不以 ``_test`` 结尾的库名都会被拒绝。
"""

import os
import uuid
from dataclasses import dataclass
from types import SimpleNamespace

DEFAULT_TEST_DATABASE_URL = (
    "postgresql+asyncpg://agent_test:isolated-test-only@127.0.0.1:55439/codeatlas_agent_test"
)
DEFAULT_TEST_REDIS_URL = "redis://127.0.0.1:56379/0"
DEFAULT_TEST_EPHEMERAL_REDIS_URL = "redis://127.0.0.1:56380/0"
DEFAULT_TEST_S3_ENDPOINT = "http://127.0.0.1:59000"


def _is_test_database(url: str) -> bool:
    """只接受名字明确带 test 标记的库，防止误连开发/生产库被 TRUNCATE。"""
    name = url.rstrip("/").rsplit("/", 1)[-1]
    return name.endswith("_test") or name.startswith("codeatlas_agent_test")


def _pick_database_url() -> str:
    candidate = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if _is_test_database(candidate):
        return candidate
    return DEFAULT_TEST_DATABASE_URL


TEST_DATABASE_URL = _pick_database_url()

os.environ["APP_ENV"] = "test"
os.environ["LOG_LEVEL"] = "WARNING"
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
os.environ["REDIS_URL"] = os.environ.get("TEST_REDIS_URL", DEFAULT_TEST_REDIS_URL)
os.environ["EPHEMERAL_REDIS_URL"] = os.environ.get(
    "TEST_EPHEMERAL_REDIS_URL", DEFAULT_TEST_EPHEMERAL_REDIS_URL
)
os.environ["S3_ENDPOINT"] = os.environ.get("TEST_S3_ENDPOINT", DEFAULT_TEST_S3_ENDPOINT)
os.environ["BROWSER_S3_ENDPOINT"] = os.environ.get("TEST_S3_ENDPOINT", DEFAULT_TEST_S3_ENDPOINT)
os.environ["S3_BUCKET"] = os.environ.get("TEST_S3_BUCKET", "agent-test-documents")
os.environ["AVATAR_BUCKET"] = os.environ.get("TEST_AVATAR_BUCKET", "agent-test-avatars")
os.environ["JUDGE_BUCKET"] = os.environ.get("TEST_JUDGE_BUCKET", "agent-test-judge")
os.environ["JUDGE_CACHE_DIR"] = os.environ.get(
    "TEST_JUDGE_CACHE_DIR", ".pytest_cache/judge-cache"
)
os.environ["JUDGE_SANDBOX_URL"] = os.environ.get(
    "TEST_JUDGE_SANDBOX_URL", "http://127.0.0.1:5050"
)
os.environ["MINIO_ROOT_USER"] = os.environ.get("TEST_MINIO_USER", "agent_test")
os.environ["MINIO_ROOT_PASSWORD"] = os.environ.get("TEST_MINIO_PASSWORD", "isolated-test-only")
os.environ["JWT_SECRET_KEY"] = "test-jwt-secret-key-0123456789abcdef"
os.environ["MODEL_CREDENTIAL_ENCRYPTION_KEY"] = "test-model-credential-key-0123456789abcdef"
os.environ["EMBEDDING_DIMENSIONS"] = "1024"
os.environ["RATE_LIMIT_ENABLED"] = "true"
os.environ["AUTH_RATE_LIMIT_PER_MINUTE"] = "1000"
os.environ["FRONTEND_URL"] = "http://localhost:3000"

import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app import db as app_db  # noqa: E402
from app.chat_runtime.infrastructure import RunCache  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
from app.temporary.context import TemporaryContextStore  # noqa: E402

# NullPool 让每条连接随用随关，避免 pytest 每个用例换事件循环时
# 复用上一个循环里的 asyncpg 连接。
test_engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
test_session_factory = async_sessionmaker(test_engine, expire_on_commit=False)


def _rebind_session_factory() -> None:
    """把 app.db 及其所有 `from .db import session_factory` 的引用改成测试工厂。"""
    app_db.engine = test_engine
    app_db.session_factory = test_session_factory

    from app import main as main_module
    from app import queue as queue_module
    from app.agent import tools as agent_tools
    from app.chat_runtime import infrastructure, service
    from app.tasks import auth_tasks, document_tasks

    for module in (queue_module, infrastructure, service, auth_tasks, document_tasks, agent_tools):
        module.session_factory = test_session_factory
    # main.py 在导入期 `from .db import engine`，/ready 健康检查用的是这个引用。
    main_module.engine = test_engine


_rebind_session_factory()


class FakeQueue:
    """替身 arq 队列：限流所需的 incr/expire 转发给 fakeredis，入队只记录不执行。"""

    def __init__(self, redis):
        self.redis = redis
        self.jobs: list[tuple[str, tuple, dict]] = []

    async def incr(self, key: str) -> int:
        return await self.redis.incr(key)

    async def expire(self, key: str, seconds: int) -> bool:
        return await self.redis.expire(key, seconds)

    async def enqueue_job(self, name: str, *args, **kwargs):
        self.jobs.append((name, args, kwargs))
        return SimpleNamespace(job_id=kwargs.get("_job_id"), enqueued=True)

    async def aclose(self) -> None:
        return None


class FakeRuntime:
    """只实现 router 真正会用到的那部分 RuntimeResources 接口。"""

    def __init__(self, redis):
        self.ephemeral = redis
        self.queue = FakeQueue(redis)
        self.cache = RunCache(redis)
        self.temporary = TemporaryContextStore(redis)
        self.checkpointer = None
        self.pool = None


@dataclass
class RegisteredUser:
    id: uuid.UUID
    email: str
    password: str
    nickname: str
    access_token: str
    refresh_token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}"}


async def _database_reachable() -> bool:
    try:
        async with test_engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
            version = await connection.scalar(text("SELECT version_num FROM alembic_version"))
    except Exception:
        return False
    return bool(version)


@pytest_asyncio.fixture
async def db_schema():
    """要求测试库已迁移到 head；未就绪时给出可执行的修复命令。"""
    if not await _database_reachable():
        pytest.skip(
            "测试数据库不可用或未迁移。先执行："
            "docker compose -p codeatlas-test -f infra/compose.agent-test.yml up -d && "
            "cd backend && uv run alembic upgrade head"
        )
    yield
    await test_engine.dispose()


@pytest_asyncio.fixture
async def session(db_schema):
    """每个用例拿到一个空库：先清空所有业务表，再交出独立会话。"""
    table_names = [
        "citations",
        "message_sources",
        "document_chunks",
        "document_jobs",
        "document_versions",
        "documents",
        "chat_runs",
        "messages",
        "conversations",
        "model_configs",
        "refresh_tokens",
        "submission_cases",
        "submissions",
        "tool_actions",
        "tool_invocations",
        "problem_shares",
        "problem_files",
        "problems",
        "users",
        "checkpoint_writes",
        "checkpoint_blobs",
        "checkpoints",
    ]
    async with test_engine.begin() as connection:
        await connection.execute(
            text(f"TRUNCATE {', '.join(table_names)} RESTART IDENTITY CASCADE")
        )
    async with test_session_factory() as db_session:
        # System templates are part of the schema's runtime contract: every
        # registered user receives a private copy. Tests that focus on other
        # modules simply ignore the five default rows.
        from app.seed import upsert_templates

        await upsert_templates(db_session)
        yield db_session


@pytest.fixture
def runtime():
    """给 request.app.state 装上假运行时（fakeredis + 记录型队列）。"""
    import fakeredis.aioredis

    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    fake_runtime = FakeRuntime(redis)
    fastapi_app.state.runtime = fake_runtime
    try:
        yield fake_runtime
    finally:
        fastapi_app.state.runtime = None


@pytest_asyncio.fixture
async def client(runtime):
    """不触发 lifespan 的 ASGI 客户端：跳过真实的 Redis/S3/MinIO 启动检查。"""
    transport = httpx.ASGITransport(app=fastapi_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http_client:
        yield http_client


@pytest_asyncio.fixture
async def user(client, session) -> RegisteredUser:
    """注册并登录一个随机用户，返回可用的鉴权头。"""
    payload = {
        "email": f"user-{uuid.uuid4().hex[:12]}@example.com",
        "password": "correct-horse-battery-staple",
        "nickname": "测试用户",
    }
    response = await client.post("/api/v1/auth/register", json=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    return RegisteredUser(
        id=uuid.UUID(body["user"]["id"]),
        email=payload["email"],
        password=payload["password"],
        nickname=payload["nickname"],
        access_token=body["access_token"],
        refresh_token=body["refresh_token"],
    )


@pytest_asyncio.fixture
async def other_user(client) -> RegisteredUser:
    payload = {
        "email": f"other-{uuid.uuid4().hex[:12]}@example.com",
        "password": "correct-horse-battery-staple",
        "nickname": "另一个用户",
    }
    response = await client.post("/api/v1/auth/register", json=payload)
    assert response.status_code == 201, response.text
    body = response.json()
    return RegisteredUser(
        id=uuid.UUID(body["user"]["id"]),
        email=payload["email"],
        password=payload["password"],
        nickname=payload["nickname"],
        access_token=body["access_token"],
        refresh_token=body["refresh_token"],
    )
