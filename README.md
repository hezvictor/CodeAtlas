# CodeAtlas

个人题库与知识库 AI 助教：管理算法题、沉淀学习资料，并以带引用的对话方式学习和分析题目。

## 技术栈

| 层 | 实现 |
|---|---|
| Web | Next.js 15、React 19、TypeScript、自定义 CSS |
| API | Python 3.11+、FastAPI、Pydantic、SQLAlchemy Async |
| 数据库 | PostgreSQL 16 + pgvector、Alembic（当前 head `0024`） |
| 后台任务 | Arq Worker、Redis |
| Agent | LangGraph 单图 + PostgreSQL checkpoint（仅控制状态） |
| 私有临时上下文 | 独立非持久 Redis（`EPHEMERAL_REDIS_URL`） |
| 对象存储 | S3 兼容接口，Compose 内使用 MinIO |
| 在线评测 | go-judge 沙箱 + Python judge worker（C++17 / Python3） |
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
├── judge/sandbox/      go-judge 评测沙箱镜像与挂载配置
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

首次启动后写入 5 道默认题目的模板与测试数据，并给已有用户的默认题副本补齐缺失测试数据：

```bash
docker compose exec backend python -m app.seed --all
```

`judge-sandbox` 只通过 Compose 内网暴露 `5050`，**不要**把它的端口发布到公网；它需要 `privileged: true` 才能嵌套运行 go-judge。`judge-worker` 复用后端镜像，只负责调度，不直接执行用户代码。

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

模型配置在 Web 页面（`/settings/models`）完成，不写入 `.env`：聊天、Embedding、Reranker 各自维护独立卡片，每张卡片是一组 Base URL + API Key + 模型名称，同一类型只能启用一张。启用前需要两步验证：**测试连接**只请求 `GET /models`，不调用模型、不产生消息消费；**模型可用性测试**会按类型真实调用一次（聊天一次 1 token 级补全、Embedding 嵌入一段短文本、Reranker 重排两条），用于发现「模型能在列表里看到但未开通/无权限/不可用」的情况。聊天卡片还会做一次无参数工具往返探测，结果写入 `tool_capability`；只有 `verified` 的模型会在普通聊天里收到题库工具，其他模型仍可正常聊天，但界面标记为「仅聊天」。两步都通过才允许启用。聊天和知识库只读取当前启用的卡片；后端没有任何项目级模型凭证回退通道。`EMBEDDING_DIMENSIONS` 必须与数据库向量列一致（固定 1024）。

普通聊天在模型支持工具时自动进入有界 Agent 循环（搜索/查看/创建/修改/删除/写测试数据/校验）；ACM 分析/解题模式不开放题库工具。删除工具只生成待确认动作，用户在聊天卡片上确认后才执行。题目测试数据有 `missing / unverified / verifying / verified / invalid / manual / unknown` 状态：无数据、校验失败或校验中会禁用提交评测；AI 生成未校验时提交前警告；参考解逐点校验通过后不再显示额外徽标。

题目详情页支持生成服务端快照分享码（`CA-XXXX-XXXX-XXXX`），默认包含测试数据，可设置有效期或撤销；朋友在题库首页输入分享码即可导入一份独立副本，导入后的测试数据状态随快照保留。

## 知识库与检索

知识库只有两个固定用途，不再支持自建分组，也不保留版本历史：

| 用途 | 读取时机 | 作用 |
|---|---|---|
| 资料 `material` | 普通 / ACM 分析 / ACM 解题 | 回答的事实依据；答案里的 `[cite:切片ID]` 只允许引用这里的切片 |
| 代码 `code` | 仅 ACM 解题 | 选手风格参考（头文件、I/O、宏、注释语言与密度、命名、缩进），只进提示词、不参与引用 |

索引期：解析 → 切块（3200 字符 / 300 重叠）→ CJK bigram 词法索引（`search_vector`，`simple` 分词器本身无法检索中文）→ Embedding → HNSW 向量索引。

查询期：用「用户问题 + 题目标题/标签」构造查询 → 资料池 / 代码池分别做关键词 + 向量混合检索 → RRF 融合 → 资料可选重排 → 邻域扩展 → 每文档最多 3 段 → 预算裁剪。资料池为空或未命中时按「题目查询重试 → 绕过重排 → 明确 no_hit」确定性降级；代码样例的切片 ID 不在引用白名单内，模型引用会被剥离。

会话页右侧展示本会话实际读取过的文档（`message_sources`，含标题/文件名快照，文档删除后仍可显示），以及临时文件与本次回答的引用。知识库页顶部提供「重建全部索引」，用于让存量文档按最新切块与检索文本重新索引。

## 题库与在线评测

每个用户拥有独立的题目、测试数据和提交记录。注册时会把 `system` 模板复制成用户副本；默认题目同样可以编辑、删除和替换测试数据。5 道默认题（Hello World、A+B、基础输入输出、分支判断、简单循环）都自带测试数据，注册后即可直接提交评测。

### 题目与测试数据

- 题目 ID 使用每用户短题号（`/problems/1`），API 同时接受 UUID，聊天中的 `@题目` 引用不受影响。
- 测试数据遵循 Hydro 习惯：`1.in` / `1.out`、`a1.in` / `a1.out`、`input1.txt` / `output1.txt` 会自动识别；也可以上传 `config.yaml` 或直接上传 zip。
- `config.yaml` 是配置的唯一事实源，支持 `type: default`、`time`、`memory`、`filename`、`checker_type: default|strict`、`cases`、`subtasks`（`min|max|sum`）、`langs`、`time_limit_rate`、`memory_limit_rate`。一期不支持 SPJ/testlib、交互题、客观题。
- 题目文件完全存放在 MinIO（默认 bucket `codeatlas-judge`），数据库只存元数据；`config.yaml` 以虚拟文件形式展示，避免 DB 与对象存储两份配置不一致。

### 评测流程

1. 用户提交后写入 `submissions`（状态 `waiting`），API 只做权限、语言、队列和限额校验。
2. `judge-worker` 通过 PostgreSQL `FOR UPDATE SKIP LOCKED` 领取任务，按测试数据哈希同步到共享缓存卷。
3. 编译/运行全部发生在 `judge-sandbox` 的 go-judge 内：系统目录只读、`/w` 与 `/tmp` 为 tmpfs、无 `-net-share`、默认 seccomp；worker 不执行用户代码。
4. 测试点结果写入 `submission_cases`，worker 通过 Redis 发布事件，API 以 SSE 推送给浏览器；断线时前端自动轮询兜底。
5. 支持单条重测、整题重测、运行自测；自测记录类型为 `run`，默认不出现在评测记录列表。

默认限额：单点时间 ≤60s、内存 ≤512MB、测试点 ≤100、代码 ≤64KB、单点输出 ≤32MB、单题测试数据 ≤200MB。Python 的时间/内存倍率默认 2×，C++17 为 1×。

### 本地原生启动（可选）

API 和前端可以原生运行，但评测必须使用 Docker 沙箱：

```powershell
docker compose up -d judge-sandbox judge-worker
```

原生 API 只负责题目/提交读写；worker 仍通过 Compose 网络访问沙箱。完整评测验收建议直接 `docker compose up -d --build`。

### 端到端验收

完整 Compose 栈启动并执行 `python -m app.seed --all` 后，可运行：

```bash
cd backend
uv run python -m scripts.verify_oj
```

脚本会注册一次性用户，逐项验证默认题、题目 CRUD、测试数据/zip/复制、C++17/Python3 评测、自测、SSE、重测、统计和两人隔离，最后删除自己创建的题目。

### 排障

- `judge-sandbox` 启动失败：确认 Docker Desktop 已启用、允许 `privileged` 容器，且没有把 5050 发布到公网。
- 提交一直 `Waiting`：检查 `judge-worker` 是否运行、`JUDGE_SANDBOX_URL` 是否为 `http://judge-sandbox:5050`、`EPHEMERAL_REDIS_URL` 是否指向 `redis-ephemeral`。
- 编译/运行异常：`docker compose logs judge-worker` 与 `docker compose logs judge-sandbox`；沙箱版本可用 `curl http://127.0.0.1:5050/version`（容器内）确认。
- Docker Hub 直连不可用时，`judge/sandbox/Dockerfile` 使用镜像代理；可按你的网络环境替换 `FROM` 地址。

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

# 3. 跑全量测试并卡覆盖率门槛（CI 用同一条命令；当前水位约 75%，门槛 74%）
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

### 检索自检（可选）

`backend/scripts/eval_retrieval.py` 用一个小型 golden 集跑真实检索链路，输出 recall@k 与 MRR，便于调整切块/重排参数前后对比：

```bash
cd backend
uv run python -m scripts.eval_retrieval --user-id <用户 UUID> --dataset tests/fixtures/retrieval_eval.example.json --kind material
```

数据集是 JSON 列表（`question` + `expected_document_titles`），需要该用户已启用 Embedding 卡片且库里已有对应文档。

`.github/workflows/ci.yml` 依次执行后端单元、后端集成（含覆盖率门槛）、前端全套检查。

## 提交检查

启用仓库钩子后，提交会检查 UTF-8 BOM：

```bash
git config core.hooksPath .githooks
```
