"""模型配置路由补充测试。

覆盖 provider 探测的真实异常映射、更新接口的字段级分支、测试/可用性探测的
并发变更保护、启用时互斥与 IntegrityError、删除/停用与远端模型列表，以及
所有权隔离的 404。所有外部 HTTP 调用均为替身，不发生真实网络请求。
"""

import uuid

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import ModelConfig
from app.routers import model_configs as mc
from app.schemas import (
    ModelConfigCreate,
    ModelConfigUpdate,
    RemoteModelsRequest,
)
from app.security.provider_credentials import decrypt_secret

pytestmark = pytest.mark.integration

BASE = "/api/v1/model-configs"
PUBLIC_URL = "https://8.8.8.8/v1"


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #
def _payload(kind="chat", **overrides) -> dict:
    payload = {
        "kind": kind,
        "name": f"卡片-{uuid.uuid4().hex[:8]}",
        "base_url": PUBLIC_URL,
        "model_name": "test-model",
        "api_key": f"sk-{uuid.uuid4().hex}",
    }
    payload.update(overrides)
    return payload


async def _create(client, user, **overrides) -> dict:
    response = await client.post(BASE, headers=user.headers, json=_payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


async def _create_direct(session, user, **overrides) -> ModelConfig:
    config = await mc.create_config(
        ModelConfigCreate(**_payload(**overrides)), user_id=user.id, session=session
    )
    return await session.get(ModelConfig, config.id, populate_existing=True)


async def _mark_ready(session, config_id, *, status="verified", usability="verified"):
    row = await session.get(ModelConfig, uuid.UUID(str(config_id)), populate_existing=True)
    row.status, row.usability_status = status, usability
    await session.commit()


def _http_status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", PUBLIC_URL + "/models")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError("boom", request=request, response=response)


class _FakeProvider:
    """替身 OpenAI 兼容 provider，按需抛出真实 httpx 异常类型。"""

    error: Exception | None = None
    models: list[str] = ["m-1"]

    def __init__(self, base_url, api_key, timeout_seconds=None):
        self.base_url = base_url
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    async def list_models(self):
        if self.error is not None:
            raise self.error
        return list(self.models)


# --------------------------------------------------------------------------- #
# probe_connection 的异常映射
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("error", "expected_status", "expected_text"),
    [
        (_http_status_error(404), "unsupported", "不支持 GET /models"),
        (_http_status_error(405), "unsupported", "不支持 GET /models"),
        (_http_status_error(401), "failed", "API Key 无效"),
        (_http_status_error(403), "failed", "API Key 无效"),
        (_http_status_error(500), "failed", "HTTP 500"),
        (httpx.ConnectTimeout("timeout"), "failed", "超时"),
        (RuntimeError("boom"), "failed", "连接验证失败"),
    ],
)
async def test_probe_connection_maps_provider_failures(
    monkeypatch, error, expected_status, expected_text
):
    """probe_connection 把 HTTP 状态、网络异常与未知异常映射为稳定中文提示。"""
    _FakeProvider.error = error
    _FakeProvider.models = []
    monkeypatch.setattr(mc, "OpenAICompatibleChatProvider", _FakeProvider)

    status, message, names = await mc.probe_connection(PUBLIC_URL, "sk-test")
    assert status == expected_status
    assert expected_text in (message or "")
    assert names == []


async def test_probe_connection_returns_models_on_success(monkeypatch):
    """GET /models 成功时返回 verified 与服务商模型清单。"""
    _FakeProvider.error = None
    _FakeProvider.models = ["alpha", "beta"]
    monkeypatch.setattr(mc, "OpenAICompatibleChatProvider", _FakeProvider)

    status, message, names = await mc.probe_connection(PUBLIC_URL, "sk-test")
    assert (status, message, names) == ("verified", None, ["alpha", "beta"])


# --------------------------------------------------------------------------- #
# CRUD
# --------------------------------------------------------------------------- #
async def test_owned_config_missing_returns_404(session, user):
    """不存在的配置读取所有权校验返回 404。"""
    with pytest.raises(Exception) as error:
        await mc.owned_config(uuid.uuid4(), user.id, session)
    assert error.value.status_code == 404


async def test_list_configs_filters_by_kind(session, user):
    """列表可按 kind 过滤，未过滤时返回全部。"""
    chat = await _create_direct(session, user, kind="chat")
    embedding = await _create_direct(session, user, kind="embedding")

    all_rows = await mc.list_configs(kind=None, user_id=user.id, session=session)
    assert {row.id for row in all_rows} == {chat.id, embedding.id}

    chats = await mc.list_configs(kind="chat", user_id=user.id, session=session)
    assert [row.id for row in chats] == [chat.id]
    assert chats[0].has_api_key is True


async def test_create_rejects_unsafe_base_url_direct(session, user):
    """create_config 对不安全的 base_url 直接抛 422。"""
    payload = ModelConfigCreate(**_payload(base_url="http://127.0.0.1/v1"))
    with pytest.raises(Exception) as error:
        await mc.create_config(payload, user_id=user.id, session=session)
    assert error.value.status_code == 422


async def test_update_rejects_null_api_key_and_non_chat_context_window(session, user):
    """更新时 api_key 显式 null 与非 chat 卡片带上下文窗口都被拒绝。"""
    chat = await _create_direct(session, user, kind="chat")
    with pytest.raises(Exception) as null_key:
        await mc.update_config(
            chat.id, ModelConfigUpdate(api_key=None), user_id=user.id, session=session
        )
    assert null_key.value.status_code == 422

    embedding = await _create_direct(session, user, kind="embedding")
    with pytest.raises(Exception) as context_error:
        await mc.update_config(
            embedding.id,
            ModelConfigUpdate(context_window_tokens=4096),
            user_id=user.id,
            session=session,
        )
    assert context_error.value.status_code == 422


async def test_update_rejects_invalid_base_url(session, user):
    """更新 base_url 时不安全地址被拒绝，原值保持不变。"""
    config = await _create_direct(session, user)
    with pytest.raises(Exception) as error:
        await mc.update_config(
            config.id,
            ModelConfigUpdate(base_url="http://10.0.0.1/v1"),
            user_id=user.id,
            session=session,
        )
    assert error.value.status_code == 422
    stored = await session.get(ModelConfig, config.id, populate_existing=True)
    assert stored.base_url == PUBLIC_URL


async def test_update_field_branches(session, user):
    """分别更新名称、模型名、密钥与上下文窗口，凭据变化会重置验证状态。"""
    config = await _create_direct(session, user, context_window_tokens=8000)
    await _mark_ready(session, config.id)
    enabled = await mc.enable_config(config.id, user_id=user.id, session=session)
    assert enabled.enabled is True

    # 仅名称变化：不重置验证状态。
    renamed = await mc.update_config(
        config.id, ModelConfigUpdate(name="新名字"), user_id=user.id, session=session
    )
    assert renamed.name == "新名字"
    assert renamed.enabled is True
    assert renamed.status == "verified"

    # 仅上下文窗口变化：不重置验证状态。
    resized = await mc.update_config(
        config.id, ModelConfigUpdate(context_window_tokens=16000), user_id=user.id, session=session
    )
    assert resized.context_window_tokens == 16000
    assert resized.enabled is True

    # 模型名变化：凭据变化，重置并禁用。
    changed_model = await mc.update_config(
        config.id, ModelConfigUpdate(model_name="another-model"), user_id=user.id, session=session
    )
    assert changed_model.model_name == "another-model"
    assert changed_model.enabled is False
    assert changed_model.status == "unverified"
    assert changed_model.usability_status == "unverified"
    assert changed_model.verification_error is None

    # base_url 变化同样重置。
    await _mark_ready(session, config.id)
    await mc.enable_config(config.id, user_id=user.id, session=session)
    moved = await mc.update_config(
        config.id, ModelConfigUpdate(base_url="https://8.8.4.4/v1"), user_id=user.id, session=session
    )
    assert moved.base_url == "https://8.8.4.4/v1"
    assert moved.enabled is False
    assert moved.status == "unverified"

    # 密钥变化：密文更新且可解密回新 key。
    new_key = "sk-new-secret"
    rotated = await mc.update_config(
        config.id, ModelConfigUpdate(api_key=new_key), user_id=user.id, session=session
    )
    assert rotated.has_api_key is True
    stored = await session.get(ModelConfig, config.id, populate_existing=True)
    assert decrypt_secret(stored.api_key_ciphertext, stored.api_key_nonce) == new_key


async def test_delete_config_removes_row(session, user):
    """删除配置后数据库不再存在该行。"""
    config = await _create_direct(session, user)
    config_id = config.id
    assert await mc.delete_config(config_id, user_id=user.id, session=session) is None
    assert await session.get(ModelConfig, config_id) is None


# --------------------------------------------------------------------------- #
# 连接测试与可用性测试
# --------------------------------------------------------------------------- #
async def test_test_config_writes_status_and_disables_on_failure(session, user, monkeypatch):
    """连接测试写入 verified/failed，失败时禁用卡片。"""
    calls = []

    async def fake_probe(base_url, api_key):
        calls.append((base_url, api_key))
        return "verified", None, []

    monkeypatch.setattr(mc, "probe_connection", fake_probe)
    config = await _create_direct(session, user)
    await _mark_ready(session, config.id)
    await mc.enable_config(config.id, user_id=user.id, session=session)

    ok = await mc.test_config(config.id, user_id=user.id, session=session)
    assert ok.status == "verified"
    assert ok.last_tested_at is not None
    assert calls[0][0] == PUBLIC_URL

    async def failed_probe(base_url, api_key):
        return "failed", "API Key 无效或无权限", []

    monkeypatch.setattr(mc, "probe_connection", failed_probe)
    failed = await mc.test_config(config.id, user_id=user.id, session=session)
    assert failed.status == "failed"
    assert failed.verification_error == "API Key 无效或无权限"
    assert failed.enabled is False


async def test_test_config_detects_concurrent_credential_change(session, user, monkeypatch):
    """探测期间凭据被并发修改时返回 409，不覆盖新凭据的测试结果。"""
    from app.db import session_factory

    config = await _create_direct(session, user)

    async def mutating_probe(base_url, api_key):
        async with session_factory() as other:
            row = await other.get(ModelConfig, config.id, populate_existing=True)
            row.base_url = "https://8.8.4.4/v1"
            await other.commit()
        return "verified", None, []

    monkeypatch.setattr(mc, "probe_connection", mutating_probe)
    with pytest.raises(Exception) as error:
        await mc.test_config(config.id, user_id=user.id, session=session)
    assert error.value.status_code == 409


async def test_verify_model_updates_usability(session, user, monkeypatch):
    """可用性测试写入 usability_* 字段，失败时禁用卡片。"""
    config = await _create_direct(session, user)
    await _mark_ready(session, config.id)
    await mc.enable_config(config.id, user_id=user.id, session=session)

    async def verified(kind, base_url, api_key, model_name):
        assert (kind, base_url, model_name) == ("chat", PUBLIC_URL, "test-model")
        return "verified", None, "verified", None

    monkeypatch.setattr(mc, "probe_model_capabilities", verified)
    result = await mc.verify_model(config.id, user_id=user.id, session=session)
    assert result.usability_status == "verified"
    assert result.usability_error is None
    assert result.usability_tested_at is not None

    async def failed(kind, base_url, api_key, model_name):
        return "failed", "模型未开通", "unknown", None

    monkeypatch.setattr(mc, "probe_model_capabilities", failed)
    failed_result = await mc.verify_model(config.id, user_id=user.id, session=session)
    assert failed_result.usability_status == "failed"
    assert failed_result.usability_error == "模型未开通"
    assert failed_result.enabled is False


async def test_verify_model_detects_concurrent_change(session, user, monkeypatch):
    """可用性探测期间模型名被修改时返回 409。"""
    from app.db import session_factory

    config = await _create_direct(session, user)

    async def mutating_probe(kind, base_url, api_key, model_name):
        async with session_factory() as other:
            row = await other.get(ModelConfig, config.id, populate_existing=True)
            row.api_key_ciphertext = "new-ciphertext"
            await other.commit()
        return "verified", None, "verified", None

    monkeypatch.setattr(mc, "probe_model_capabilities", mutating_probe)
    with pytest.raises(Exception) as error:
        await mc.verify_model(config.id, user_id=user.id, session=session)
    assert error.value.status_code == 409


# --------------------------------------------------------------------------- #
# 启用 / 停用
# --------------------------------------------------------------------------- #
async def test_enable_requires_tests_and_disables_siblings(session, user):
    """启用需要连接与可用性都通过；启用后同 kind 的其它卡片被停用。"""
    first = await _create_direct(session, user, name="first")
    second = await _create_direct(session, user, name="second")

    with pytest.raises(Exception) as untested:
        await mc.enable_config(first.id, user_id=user.id, session=session)
    assert untested.value.status_code == 409

    await _mark_ready(session, first.id, usability="unverified")
    with pytest.raises(Exception) as usability:
        await mc.enable_config(first.id, user_id=user.id, session=session)
    assert usability.value.status_code == 409

    await _mark_ready(session, first.id)
    await _mark_ready(session, second.id)
    enabled_first = await mc.enable_config(first.id, user_id=user.id, session=session)
    assert enabled_first.enabled is True
    enabled_second = await mc.enable_config(second.id, user_id=user.id, session=session)
    assert enabled_second.enabled is True

    session.expire_all()
    rows = (
        await session.scalars(
            select(ModelConfig)
            .where(ModelConfig.user_id == user.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert [row.enabled for row in rows].count(True) == 1
    assert next(row for row in rows if row.id == first.id).enabled is False


async def test_enable_maps_integrity_error_to_conflict(session, user, monkeypatch):
    """提交时触发唯一约束冲突时回滚并返回 409。"""
    config = await _create_direct(session, user)
    await _mark_ready(session, config.id)

    async def failing_commit():
        raise IntegrityError("INSERT", {}, Exception("unique violation"))

    monkeypatch.setattr(session, "commit", failing_commit)
    with pytest.raises(Exception) as error:
        await mc.enable_config(config.id, user_id=user.id, session=session)
    assert error.value.status_code == 409
    assert "启用失败" in error.value.detail


async def test_disable_config_turns_off(session, user):
    """停用接口把 enabled 置 False。"""
    config = await _create_direct(session, user)
    await _mark_ready(session, config.id)
    await mc.enable_config(config.id, user_id=user.id, session=session)
    disabled = await mc.disable_config(config.id, user_id=user.id, session=session)
    assert disabled.enabled is False


# --------------------------------------------------------------------------- #
# 远端模型
# --------------------------------------------------------------------------- #
async def test_remote_models_unsaved_and_saved(session, user, monkeypatch):
    """未保存与已保存卡片的远端模型列表都走统一探测。"""
    async def fake_probe(base_url, api_key):
        return "verified", None, ["m-1", "m-2"]

    monkeypatch.setattr(mc, "probe_connection", fake_probe)
    unsaved = await mc.remote_models_unsaved(
        RemoteModelsRequest(base_url=PUBLIC_URL, api_key="sk-test"), user_id=user.id
    )
    assert unsaved.items == ["m-1", "m-2"]

    config = await _create_direct(session, user)
    saved = await mc.remote_models_saved(config.id, user_id=user.id, session=session)
    assert saved.items == ["m-1", "m-2"]


async def test_remote_models_unsaved_rejects_unsafe_url():
    """未保存卡片的 base_url 也经过安全校验。"""
    with pytest.raises(Exception) as error:
        await mc.remote_models_unsaved(
            RemoteModelsRequest(base_url="http://127.0.0.1/v1", api_key="sk-test"),
            user_id=uuid.uuid4(),
        )
    assert error.value.status_code == 422


async def test_remote_models_saved_scoped_to_owner(client, user, other_user):
    """他人配置的远端模型接口返回 404，不泄露配置。"""
    config = await _create(client, user)
    response = await client.post(f"{BASE}/{config['id']}/remote-models", headers=other_user.headers)
    assert response.status_code == 404
