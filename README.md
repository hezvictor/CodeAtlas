# CodeAtlas

个人题库与知识库 AI 助教：管理算法题、沉淀学习资料，并以带引用的对话方式学习和分析题目。

## 技术栈

| 层 | 实现 |
|---|---|
| Web | Next.js 15、React 19、TypeScript、自定义 CSS |
| API | Python 3.11+、FastAPI、Pydantic、SQLAlchemy Async |
| 数据库 | PostgreSQL 16 + pgvector、Alembic（当前 head `0018`） |
| 后台任务 | Arq Worker、Redis |
| Agent | LangGraph 单图 + PostgreSQL checkpoint（仅控制状态） |
| 私有临时上下文 | 独立非持久 Redis（`EPHEMERAL_REDIS_URL`） |
| 对象存储 | S3 兼容接口，Compose 内使用 MinIO |
| 部署 | Docker Compose |

## 目录结构

```text
.
├── backend/            FastAPI API、Agent 运行时、Alembic 迁移、Arq 任务
│   ├── app/            应用代码（routers / chat_runtime / agent / services / providers / parsers ...）
│   ├── migrations/     Alembic 版本
│   ├── tests/          Pytest 测试（单元 + 集成）
│   └── Dockerfile      后端镜像；Dockerfile.test 为测试镜像
├── frontend/           Next.js Web 应用
│   ├── src/app/        App Router 页面
│   ├── src/components/ 组件
│   ├── src/lib/        前端纯逻辑
│   └── src/hooks/      React hooks
├── infra/              Compose 辅助镜像与测试依赖编排
├── scripts/            仓库级检查脚本
├── docker-compose.yml  完整部署编排
└── .env.example        环境变量模板
```

## Docker 部署

```bash
cp .env.example .env          # 可省略，Compose 提供开发默认值
docker compose up -d --build
docker compose ps
```

| 服务 | 地址 |
|---|---|
| Web 应用 | http://localhost:3000 |
| OpenAPI 文档 | http://localhost:8000/docs |
| MinIO 控制台 | http://localhost:9001 |

后端容器启动时先执行 `alembic upgrade head`，迁移失败则 API 不启动。Worker 与 backend 使用同一个镜像（`agentcode-backend`），因此代码与数据库结构始终一致；不要单独为 worker 构建镜像。

生产环境必须替换 `JWT_SECRET_KEY`、`MODEL_CREDENTIAL_ENCRYPTION_KEY`、`POSTGRES_PASSWORD`、`MINIO_ROOT_PASSWORD`；已有部署必须保留原密钥，否则登录状态与已保存的模型凭证失效。

不要对已有数据执行 `docker compose down -v`（会删除 PostgreSQL、Redis、MinIO 数据卷）。

## 原生启动（Windows 开发）

需要本机具备 PostgreSQL 16 + pgvector、队列 Redis、独立非持久 Redis（默认 `localhost:6380`，启动时校验关闭 AOF/RDB）与 S3/MinIO。

```powershell
cd backend
uv sync
uv run alembic upgrade head          # 原生启动不会自动迁移
uv run python -m app.api_runner      # API，默认 127.0.0.1:8000
uv run python -m app.worker_runner   # Worker，另开一个终端
```

```powershell
cd frontend
npm install
npm run dev                          # http://localhost:3000
```

模型连接与 Embedding/Reranker 凭证在 Web 页面（`/settings/models`）配置，不写入 `.env`；后端没有任何项目级凭证回退通道。`EMBEDDING_DIMENSIONS` 必须与数据库向量列一致。

## 测试

测试分为「单元」与「集成」两类：集成用例标记为 `pytest.mark.integration`，需要真实 PostgreSQL、Redis 与 MinIO。

### 后端

测试依赖由 `infra/compose.agent-test.yml` 提供（测试库 `codeatlas_agent_test`，端口 55439 / 56379 / 56380 / 59000），与开发数据完全隔离。

```bash
# 1. 启动隔离测试依赖并迁移
docker compose -p codeatlas-test -f infra/compose.agent-test.yml up -d --build
cd backend
uv sync --group dev
uv run alembic upgrade head

# 2. 跑单元测试（不需要外部服务）
uv run python -m pytest -q -m "not integration"

# 3. 跑全量测试并卡覆盖率门槛（CI 用同一条命令；当前水位 75%，门槛 74%）
uv run python -m pytest -q --cov=app --cov-report=term-missing --cov-fail-under=74

# 4. 清理
docker compose -p codeatlas-test -f infra/compose.agent-test.yml down -v
```

`backend/tests/conftest.py` 会强制把连接指向测试库，并拒绝任何库名不含 `test` 的目标，避免误清开发数据。测试用例通过 `TEST_DATABASE_URL` / `TEST_REDIS_URL` / `TEST_EPHEMERAL_REDIS_URL` / `TEST_S3_ENDPOINT` 覆盖默认地址。

### 前端

```bash
cd frontend
npm install
npm test          # node:test + tsx
npm run lint
npm run typecheck
npm run build
```

`.github/workflows/ci.yml` 依次执行后端单元、后端集成（含覆盖率门槛）、前端全套检查。

## 提交检查

启用仓库钩子后，提交会检查 UTF-8 BOM：

```bash
git config core.hooksPath .githooks
```
