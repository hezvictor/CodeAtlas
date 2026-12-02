"""模型连接与工具模型配置 API 集成测试。

覆盖连接 CRUD、模型发现/添加/测试/默认模型、上下文窗口更新，以及
embedding / reranker 配置的加密落库、唯一性与连通性测试状态回写。
所有外部 provider 均用 monkeypatch 打桩，不访问真实外网。
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import (
    ChatModel,
    Document,
    DocumentJob,
    DocumentVersion,
    EmbeddingConfig,
    ModelConnection,
    RerankerConfig,
    User,
)
from app.providers.chat import ModelCandidate, ProviderTestResult
from app.providers.reranker import RerankerProvider
from app.routers import model_connections
from app.security.provider_credentials import decrypt_secret

pytestmark = pytest.mark.integration

BASE = "/api/v1/model-connections"
PUBLIC_URL = "https://8.8.8.8/v1"


def _connection_payload(name: str | None = None, **overrides) -> dict:
    payload = {
        "name": name or f"连接-{uuid.uuid4().hex[:8]}",
        "base_url": PUBLIC_URL,
        "api_key": f"sk-{uuid.uuid4().hex}",
    }
    payload.update(overrides)
    return payload


async def _create_connection(client, user, name: str | None = None, **overrides):
    payload = _connection_payload(name=name, **overrides)
    response = await client.post(BASE, headers=user.headers, json=payload)
    assert response.status_code == 201, response.text
    return payload, response.json()


async def _add_model(client, user, connection_id: str, name: str, context_window=None):
    body = {"name": name}
    if context_window is not None:
        body["context_window_tokens"] = context_window
    response = await client.post(
        f"{BASE}/{connection_id}/models", headers=user.headers, json=body
    )
    assert response.status_code == 201, response.text
    return response.json()


def _expire(session) -> None:
    session.expire_all()


def _fake_provider(monkeypatch, *, models=None, result=None, error=None) -> list[tuple]:
    """替换 OpenAI 兼容 provider：记录构造参数，按需返回模型列表或测试结果。"""
    calls: list[tuple] = []

    class FakeProvider:
        def __init__(self, base_url, api_key):
            calls.append((base_url, api_key))

        async def list_models(self):
            if error is not None:
                raise error
            return list(models or [])

        async def test_model(self, model):
            if error is not None:
                raise error
            return result

    monkeypatch.setattr(model_connections, "OpenAICompatibleChatProvider", FakeProvider)
    return calls


def _fake_embedding_provider(monkeypatch, *, error=None) -> None:
    class FakeEmbeddingProvider:
        def __init__(self, session, user_id):
            self.session = session
            self.user_id = user_id

        async def embed_query(self, text):
            if error is not None:
                raise error
            return [0.0] * get_settings().embedding_dimensions

    monkeypatch.setattr(
        "app.providers.embedding.UserEmbeddingProvider", FakeEmbeddingProvider
    )


async def test_create_connection_encrypts_api_key_and_hides_it(client, user, session):
    """api_key 以 AES-GCM 密文落库，响应与列表中都不出现明文。"""
    payload, body = await _create_connection(client, user, base_url=PUBLIC_URL + "/")

    assert body["name"] == payload["name"]
    assert body["base_url"] == PUBLIC_URL
    assert body["status"] == "active"
    assert body["last_error"] is None
    assert "api_key" not in body
    assert payload["api_key"] not in str(body)

    _expire(session)
    stored = await session.scalar(
        select(ModelConnection).where(ModelConnection.user_id == user.id)
    )
    assert stored is not None
    assert stored.api_key_ciphertext != payload["api_key"]
    assert payload["api_key"] not in stored.api_key_ciphertext
    assert decrypt_secret(stored.api_key_ciphertext, stored.api_key_nonce) == payload["api_key"]

    listing = await client.get(BASE, headers=user.headers)
    assert listing.status_code == 200
    assert payload["api_key"] not in listing.text
    assert "api_key_ciphertext" not in listing.text


@pytest.mark.parametrize(
    ("base_url", "fragment"),
    [
        ("http://127.0.0.1:8080/v1", "private network"),
        ("http://localhost:8080/v1", "private network"),
        ("https://10.0.0.5/v1", "private network"),
        ("https://user:secret@8.8.8.8/v1", "credentials"),
        ("ftp://8.8.8.8/v1", "http or https"),
    ],
)
async def test_create_connection_rejects_unsafe_base_url(client, user, base_url, fragment):
    """私网地址、内嵌凭据与非 http(s) 协议在创建阶段即被拒绝。"""
    response = await client.post(
        BASE, headers=user.headers, json=_connection_payload(base_url=base_url)
    )

    assert response.status_code == 422
    assert fragment in response.json()["message"]
    assert "secret" not in response.json()["message"]


async def test_list_update_and_delete_connection(client, user, session):
    """连接支持列表、改名、轮换密钥、软删除，删除后不再可见且不可再操作。"""
    _, first = await _create_connection(client, user, name="第一个连接")
    _, second = await _create_connection(client, user, name="第二个连接")

    listing = await client.get(BASE, headers=user.headers)
    assert {item["id"] for item in listing.json()} == {first["id"], second["id"]}
    assert all("api_key" not in item for item in listing.json())

    renamed = await client.patch(
        f"{BASE}/{first['id']}", headers=user.headers, json={"name": "改名后的连接"}
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "改名后的连接"

    new_key = f"sk-rotated-{uuid.uuid4().hex}"
    rotated = await client.patch(
        f"{BASE}/{first['id']}", headers=user.headers, json={"api_key": new_key}
    )
    assert rotated.status_code == 200
    _expire(session)
    stored = await session.get(ModelConnection, uuid.UUID(first["id"]))
    assert decrypt_secret(stored.api_key_ciphertext, stored.api_key_nonce) == new_key

    rejected = await client.patch(
        f"{BASE}/{first['id']}",
        headers=user.headers,
        json={"base_url": "http://127.0.0.1:9000/v1"},
    )
    assert rejected.status_code == 422
    _expire(session)
    stored = await session.get(ModelConnection, uuid.UUID(first["id"]))
    assert stored.base_url == PUBLIC_URL

    deleted = await client.delete(f"{BASE}/{first['id']}", headers=user.headers)
    assert deleted.status_code == 204
    _expire(session)
    stored = await session.get(ModelConnection, uuid.UUID(first["id"]))
    assert stored.status == "deleted"

    remaining = await client.get(BASE, headers=user.headers)
    assert first["id"] not in {item["id"] for item in remaining.json()}
    assert (await client.patch(f"{BASE}/{first['id']}", headers=user.headers, json={"name": "x"})).status_code == 404
    assert (await client.delete(f"{BASE}/{first['id']}", headers=user.headers)).status_code == 404


async def test_update_connection_credentials_resets_models(client, user, session):
    """只改名字不重置模型；改动 base_url/api_key 会把已有模型回退为未验证。"""
    _, connection = await _create_connection(client, user)
    model = await _add_model(client, user, connection["id"], "gpt-4o", 128000)

    _expire(session)
    row = await session.get(ChatModel, uuid.UUID(model["id"]))
    row.status = "verified"
    row.capabilities = {"chat": "verified"}
    row.verification_error = None
    row.last_tested_at = datetime.now(UTC)
    await session.commit()

    renamed = await client.patch(
        f"{BASE}/{connection['id']}", headers=user.headers, json={"name": "仅改名"}
    )
    assert renamed.status_code == 200
    _expire(session)
    row = await session.get(ChatModel, uuid.UUID(model["id"]))
    assert row.status == "verified"

    updated = await client.patch(
        f"{BASE}/{connection['id']}",
        headers=user.headers,
        json={"base_url": "https://1.1.1.1/v1"},
    )
    assert updated.status_code == 200
    assert updated.json()["base_url"] == "https://1.1.1.1/v1"

    _expire(session)
    row = await session.get(ChatModel, uuid.UUID(model["id"]))
    assert row.status == "unverified"
    assert row.capabilities == {}
    assert row.last_tested_at is None
    assert row.verification_error == "Connection credentials changed"


async def test_discover_models_persists_and_is_idempotent(
    client, user, session, monkeypatch
):
    """discover-models 用解密后的 key 调用 provider，重复调用不产生重复模型。"""
    payload, connection = await _create_connection(client, user)
    calls = _fake_provider(
        monkeypatch,
        models=[ModelCandidate("gpt-4o"), ModelCandidate("gpt-4o-mini")],
    )

    first = await client.post(
        f"{BASE}/{connection['id']}/discover-models", headers=user.headers
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["error"] is None
    assert {item["name"] for item in body["items"]} == {"gpt-4o", "gpt-4o-mini"}
    assert all(item["source"] == "discovered" for item in body["items"])
    assert calls == [(PUBLIC_URL, payload["api_key"])]

    second = await client.post(
        f"{BASE}/{connection['id']}/discover-models", headers=user.headers
    )
    assert second.status_code == 200
    assert {item["id"] for item in second.json()["items"]} == {
        item["id"] for item in body["items"]
    }

    _expire(session)
    rows = list(
        await session.scalars(
            select(ChatModel).where(ChatModel.connection_id == uuid.UUID(connection["id"]))
        )
    )
    assert len(rows) == 2


async def test_discover_models_failure_records_last_error(client, user, session, monkeypatch):
    """provider 不可用时返回空列表与提示，并把错误写回连接的 last_error。"""
    _, connection = await _create_connection(client, user)
    _fake_provider(monkeypatch, error=RuntimeError("provider down"))

    response = await client.post(
        f"{BASE}/{connection['id']}/discover-models", headers=user.headers
    )
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["error"] == "无法自动获取模型列表，可手动添加模型"

    _expire(session)
    stored = await session.get(ModelConnection, uuid.UUID(connection["id"]))
    assert stored.last_error == "provider down"


async def test_add_list_and_update_model_capacity(client, user, session):
    """手动添加模型、重复添加幂等、按名称排序、上下文窗口校验与更新。"""
    _, connection = await _create_connection(client, user)
    connection_id = connection["id"]

    created = await _add_model(client, user, connection_id, "gpt-4o", 128000)
    assert created["source"] == "manual"
    assert created["status"] == "unverified"
    assert created["context_window_tokens"] == 128000
    assert created["connection_name"] == connection["name"]

    duplicate = await _add_model(client, user, connection_id, "gpt-4o", 4096)
    assert duplicate["id"] == created["id"]
    assert duplicate["context_window_tokens"] == 128000

    await _add_model(client, user, connection_id, "alpha-model")
    listing = await client.get(f"{BASE}/{connection_id}/models", headers=user.headers)
    assert listing.status_code == 200
    assert [item["name"] for item in listing.json()] == ["alpha-model", "gpt-4o"]
    assert all(item["is_default"] is False for item in listing.json())

    too_small = await client.post(
        f"{BASE}/{connection_id}/models",
        headers=user.headers,
        json={"name": "small", "context_window_tokens": 100},
    )
    assert too_small.status_code == 422

    updated = await client.patch(
        f"{BASE}/{connection_id}/models/{created['id']}",
        headers=user.headers,
        json={"context_window_tokens": 32768},
    )
    assert updated.status_code == 200
    assert updated.json()["context_window_tokens"] == 32768
    _expire(session)
    row = await session.get(ChatModel, uuid.UUID(created["id"]))
    assert row.context_window_tokens == 32768

    rejected = await client.patch(
        f"{BASE}/{connection_id}/models/{created['id']}",
        headers=user.headers,
        json={"context_window_tokens": None, "unexpected": 1},
    )
    assert rejected.status_code == 422


async def test_test_model_writes_back_verification_state(client, user, session, monkeypatch):
    """模型测试成功/失败/异常分别回写 verified、failed、incomplete 与错误信息。"""
    payload, connection = await _create_connection(client, user)
    model = await _add_model(client, user, connection["id"], "gpt-4o")
    url = f"{BASE}/{connection['id']}/models/{model['id']}/test"

    calls = _fake_provider(
        monkeypatch,
        result=ProviderTestResult(
            True, status="verified", capabilities={"chat": "verified", "tool_calling": "verified"}
        ),
    )
    ok = await client.post(url, headers=user.headers)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["status"] == "verified"
    assert body["capabilities"] == {"chat": "verified", "tool_calling": "verified"}
    assert body["verification_error"] is None
    assert body["last_tested_at"] is not None
    assert calls == [(PUBLIC_URL, payload["api_key"])]
    _expire(session)
    row = await session.get(ChatModel, uuid.UUID(model["id"]))
    assert row.status == "verified"

    _fake_provider(monkeypatch, result=ProviderTestResult(False, "认证失败", "failed"))
    failed = await client.post(url, headers=user.headers)
    assert failed.status_code == 200
    assert failed.json()["status"] == "failed"
    assert failed.json()["verification_error"] == "认证失败"

    _fake_provider(monkeypatch, error=RuntimeError("boom"))
    broken = await client.post(url, headers=user.headers)
    assert broken.status_code == 200
    assert broken.json()["status"] == "incomplete"
    assert broken.json()["verification_error"] == "连接暂时不可用"

    other = await _create_connection(client, user, name="另一个连接")
    mismatched = await client.post(
        f"{BASE}/{other[1]['id']}/models/{model['id']}/test", headers=user.headers
    )
    assert mismatched.status_code == 404


async def test_set_default_model_requires_verified_chat_capability(
    client, user, session, monkeypatch
):
    """未验证或 chat 能力未通过的模型不能设为默认；成功后写入用户默认模型。"""
    _, connection = await _create_connection(client, user)
    model = await _add_model(client, user, connection["id"], "gpt-4o")
    default_url = f"{BASE}/{connection['id']}/models/{model['id']}/default"

    rejected = await client.patch(default_url, headers=user.headers)
    assert rejected.status_code == 409
    assert "verified" in rejected.json()["message"].lower()

    _fake_provider(
        monkeypatch,
        result=ProviderTestResult(True, status="verified", capabilities={"chat": "verified"}),
    )
    await client.post(f"{BASE}/{connection['id']}/models/{model['id']}/test", headers=user.headers)

    accepted = await client.patch(default_url, headers=user.headers)
    assert accepted.status_code == 200
    assert accepted.json()["is_default"] is True
    _expire(session)
    user_row = await session.get(User, user.id)
    assert user_row.default_chat_model_id == uuid.UUID(model["id"])

    vision = await _add_model(client, user, connection["id"], "vision-only")
    _expire(session)
    row = await session.get(ChatModel, uuid.UUID(vision["id"]))
    row.status = "verified"
    row.capabilities = {"chat": "failed"}
    await session.commit()
    refused = await client.patch(
        f"{BASE}/{connection['id']}/models/{vision['id']}/default", headers=user.headers
    )
    assert refused.status_code == 409


async def test_available_models_lists_only_verified_chat_models(
    client, user, session, monkeypatch
):
    """available 只返回 active 连接下 verified 且 chat 能力通过的模型，并标记默认。"""
    _, active = await _create_connection(client, user, name="可用连接")
    _, removed = await _create_connection(client, user, name="待删除连接")
    verified = await _add_model(client, user, active["id"], "gpt-4o")
    await _add_model(client, user, active["id"], "gpt-4o-mini")
    await _add_model(client, user, removed["id"], "legacy-model")

    _fake_provider(
        monkeypatch,
        result=ProviderTestResult(True, status="verified", capabilities={"chat": "verified"}),
    )
    await client.post(
        f"{BASE}/{active['id']}/models/{verified['id']}/test", headers=user.headers
    )
    await client.delete(f"{BASE}/{removed['id']}", headers=user.headers)

    available = await client.get(f"{BASE}/available", headers=user.headers)
    assert available.status_code == 200
    assert [item["name"] for item in available.json()] == ["gpt-4o"]
    assert available.json()[0]["is_default"] is False

    await client.patch(
        f"{BASE}/{active['id']}/models/{verified['id']}/default", headers=user.headers
    )
    after_default = await client.get(f"{BASE}/available", headers=user.headers)
    assert [item["name"] for item in after_default.json()] == ["gpt-4o"]
    assert after_default.json()[0]["is_default"] is True


async def test_embedding_config_lifecycle(client, user, other_user, session):
    """embedding 配置初始未配置，保存后单一记录、密文可解密且不回显明文。"""
    initial = await client.get(f"{BASE}/embedding-config", headers=user.headers)
    assert initial.status_code == 200
    assert initial.json() == {
        "model_name": "text-embedding-v3",
        "status": "unconfigured",
        "verification_error": None,
        "last_tested_at": None,
        "configured": False,
        "source": "none",
    }

    first_key = f"sk-embed-{uuid.uuid4().hex}"
    saved = await client.patch(
        f"{BASE}/embedding-config", headers=user.headers, json={"api_key": first_key}
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["configured"] is True
    assert body["source"] == "user"
    assert body["status"] == "unverified"
    assert "api_key" not in body
    assert first_key not in saved.text

    _expire(session)
    rows = list(
        await session.scalars(
            select(EmbeddingConfig).where(EmbeddingConfig.user_id == user.id)
        )
    )
    assert len(rows) == 1
    assert decrypt_secret(rows[0].api_key_ciphertext, rows[0].api_key_nonce) == first_key

    second_key = f"sk-embed-{uuid.uuid4().hex}"
    replaced = await client.patch(
        f"{BASE}/embedding-config", headers=user.headers, json={"api_key": second_key}
    )
    assert replaced.status_code == 200
    _expire(session)
    rows = list(
        await session.scalars(
            select(EmbeddingConfig).where(EmbeddingConfig.user_id == user.id)
        )
    )
    assert len(rows) == 1
    assert decrypt_secret(rows[0].api_key_ciphertext, rows[0].api_key_nonce) == second_key

    other_view = await client.get(f"{BASE}/embedding-config", headers=other_user.headers)
    assert other_view.json()["configured"] is False
    assert other_view.json()["source"] == "none"


async def test_embedding_config_test_writes_back_status(client, user, monkeypatch):
    """embedding 测试成功标记 verified，provider 报错则标记 invalid 并记录原因。"""
    missing = await client.post(f"{BASE}/embedding-config/test", headers=user.headers)
    assert missing.status_code == 409

    await client.patch(
        f"{BASE}/embedding-config",
        headers=user.headers,
        json={"api_key": f"sk-embed-{uuid.uuid4().hex}"},
    )

    _fake_embedding_provider(monkeypatch)
    ok = await client.post(f"{BASE}/embedding-config/test", headers=user.headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "verified"
    assert ok.json()["verification_error"] is None
    assert ok.json()["last_tested_at"] is not None
    assert ok.json()["configured"] is True

    _fake_embedding_provider(monkeypatch, error=RuntimeError("invalid api key"))
    failed = await client.post(f"{BASE}/embedding-config/test", headers=user.headers)
    assert failed.status_code == 200
    assert failed.json()["status"] == "invalid"
    assert failed.json()["verification_error"] == "invalid api key"


async def test_embedding_verification_requeues_waiting_jobs(client, user, session, monkeypatch):
    """embedding 验证通过后，该用户 waiting_embedding 的任务被重新入队。"""
    await client.patch(
        f"{BASE}/embedding-config",
        headers=user.headers,
        json={"api_key": f"sk-embed-{uuid.uuid4().hex}"},
    )

    document = Document(user_id=user.id, scope="long_term", title="等待向量", filename="wait.md")
    session.add(document)
    await session.flush()
    version = DocumentVersion(
        document_id=document.id,
        version_no=1,
        original_filename="wait.md",
        mime_type="text/markdown",
        extension=".md",
        size_bytes=8,
        sha256="a" * 64,
        object_key=f"users/{user.id}/wait.md",
        status="waiting_embedding",
    )
    session.add(version)
    await session.flush()
    job = DocumentJob(document_version_id=version.id, stage="parsing", status="waiting_embedding")
    session.add(job)
    await session.commit()
    job_id, version_id = job.id, version.id

    dispatched: list[str] = []

    async def fake_dispatch(pending_job_id: str) -> None:
        dispatched.append(pending_job_id)

    monkeypatch.setattr("app.queue.dispatch_document_job", fake_dispatch)
    _fake_embedding_provider(monkeypatch)

    response = await client.post(f"{BASE}/embedding-config/test", headers=user.headers)
    assert response.status_code == 200
    assert response.json()["status"] == "verified"

    _expire(session)
    stored_job = await session.get(DocumentJob, job_id)
    stored_version = await session.get(DocumentVersion, version_id)
    assert stored_job.status == "queued"
    assert stored_job.stage == "parsing"
    assert stored_version.status == "queued"
    assert dispatched == [str(job_id)]


async def test_reranker_config_lifecycle(client, user, other_user, session):
    """reranker 配置默认来自项目设置；首次保存必须带 key，后续更新可复用旧 key。"""
    initial = await client.get(f"{BASE}/reranker-config", headers=user.headers)
    assert initial.status_code == 200
    assert initial.json() == {
        "base_url": None,
        "model_name": "",
        "status": "disabled",
        "verification_error": None,
        "last_tested_at": None,
        "configured": False,
        "source": "project",
    }

    missing_key = await client.patch(
        f"{BASE}/reranker-config",
        headers=user.headers,
        json={"base_url": PUBLIC_URL, "model_name": "bge-reranker-v2"},
    )
    assert missing_key.status_code == 422
    assert "required" in missing_key.json()["message"]

    invalid_url = await client.patch(
        f"{BASE}/reranker-config",
        headers=user.headers,
        json={"base_url": "http://127.0.0.1:9/v1", "api_key": "k", "model_name": "m"},
    )
    assert invalid_url.status_code == 422
    assert "private network" in invalid_url.json()["message"]

    key = f"rerank-{uuid.uuid4().hex}"
    saved = await client.patch(
        f"{BASE}/reranker-config",
        headers=user.headers,
        json={"base_url": PUBLIC_URL, "api_key": key, "model_name": "bge-reranker-v2"},
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["configured"] is True
    assert body["source"] == "user"
    assert body["status"] == "unverified"
    assert body["base_url"] == PUBLIC_URL
    assert body["model_name"] == "bge-reranker-v2"
    assert key not in saved.text

    _expire(session)
    rows = list(
        await session.scalars(
            select(RerankerConfig).where(RerankerConfig.user_id == user.id)
        )
    )
    assert len(rows) == 1
    assert decrypt_secret(rows[0].api_key_ciphertext, rows[0].api_key_nonce) == key

    kept = await client.patch(
        f"{BASE}/reranker-config",
        headers=user.headers,
        json={"base_url": PUBLIC_URL, "model_name": "bge-reranker-v3"},
    )
    assert kept.status_code == 200
    _expire(session)
    rows = list(
        await session.scalars(
            select(RerankerConfig).where(RerankerConfig.user_id == user.id)
        )
    )
    assert len(rows) == 1
    assert rows[0].model_name == "bge-reranker-v3"
    assert decrypt_secret(rows[0].api_key_ciphertext, rows[0].api_key_nonce) == key

    other_view = await client.get(f"{BASE}/reranker-config", headers=other_user.headers)
    assert other_view.json()["configured"] is False
    assert other_view.json()["source"] == "project"


async def test_reranker_config_test_writes_back_status(client, user, monkeypatch):
    """reranker 测试成功标记 verified，异常时标记 invalid 并保存错误信息。"""
    missing = await client.post(f"{BASE}/reranker-config/test", headers=user.headers)
    assert missing.status_code == 409

    await client.patch(
        f"{BASE}/reranker-config",
        headers=user.headers,
        json={
            "base_url": PUBLIC_URL,
            "api_key": f"rerank-{uuid.uuid4().hex}",
            "model_name": "bge-reranker-v2",
        },
    )

    async def fake_rerank(self, query, documents):
        return [(0, 0.9)]

    monkeypatch.setattr(RerankerProvider, "rerank", fake_rerank)
    ok = await client.post(f"{BASE}/reranker-config/test", headers=user.headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "verified"
    assert ok.json()["verification_error"] is None
    assert ok.json()["last_tested_at"] is not None

    async def broken_rerank(self, query, documents):
        raise RuntimeError("rerank service down")

    monkeypatch.setattr(RerankerProvider, "rerank", broken_rerank)
    failed = await client.post(f"{BASE}/reranker-config/test", headers=user.headers)
    assert failed.status_code == 200
    assert failed.json()["status"] == "invalid"
    assert failed.json()["verification_error"] == "rerank service down"


async def test_connections_and_utility_configs_are_user_scoped(client, user, other_user):
    """模型连接、模型与工具配置都按用户隔离，越权操作返回 404。"""
    _, connection = await _create_connection(client, user)
    connection_id = connection["id"]

    attempts = [
        ("PATCH", f"{BASE}/{connection_id}", {"json": {"name": "盗用"}}),
        ("DELETE", f"{BASE}/{connection_id}", {}),
        ("POST", f"{BASE}/{connection_id}/discover-models", {}),
        ("POST", f"{BASE}/{connection_id}/models", {"json": {"name": "x"}}),
        ("GET", f"{BASE}/{connection_id}/models", {}),
    ]
    for method, url, kwargs in attempts:
        response = await client.request(method, url, headers=other_user.headers, **kwargs)
        assert response.status_code == 404, f"{method} {url} -> {response.status_code}"

    assert (await client.get(BASE, headers=other_user.headers)).json() == []

    await client.patch(
        f"{BASE}/embedding-config",
        headers=user.headers,
        json={"api_key": f"sk-embed-{uuid.uuid4().hex}"},
    )
    await client.patch(
        f"{BASE}/reranker-config",
        headers=user.headers,
        json={
            "base_url": PUBLIC_URL,
            "api_key": f"rerank-{uuid.uuid4().hex}",
            "model_name": "bge-reranker-v2",
        },
    )

    other_embedding = await client.get(f"{BASE}/embedding-config", headers=other_user.headers)
    assert other_embedding.json()["configured"] is False
    other_reranker = await client.get(f"{BASE}/reranker-config", headers=other_user.headers)
    assert other_reranker.json()["configured"] is False

    user_embedding = await client.get(f"{BASE}/embedding-config", headers=user.headers)
    assert user_embedding.json()["configured"] is True
    user_reranker = await client.get(f"{BASE}/reranker-config", headers=user.headers)
    assert user_reranker.json()["configured"] is True
