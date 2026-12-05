"""Model configuration API integration tests.

Every provider probe is stubbed; no external network request is made.
"""

import uuid

import pytest
from sqlalchemy import select

from app.models import ModelConfig
from app.routers import model_configs
from app.security.provider_credentials import decrypt_secret

pytestmark = pytest.mark.integration

BASE = "/api/v1/model-configs"
PUBLIC_URL = "https://8.8.8.8/v1"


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


async def _create(client, user, **overrides):
    payload = _payload(**overrides)
    response = await client.post(BASE, headers=user.headers, json=payload)
    assert response.status_code == 201, response.text
    return payload, response.json()


def _patch_probe(monkeypatch, *, status="verified", error=None, models=None):
    calls = []

    async def fake_probe(base_url, api_key):
        calls.append((base_url, api_key))
        return status, error, list(models or [])

    monkeypatch.setattr(model_configs, "probe_connection", fake_probe)
    return calls


def _patch_usability(monkeypatch, *, status="verified", error=None):
    calls = []

    async def fake_probe(kind, base_url, api_key, model_name):
        calls.append((kind, base_url, model_name))
        return status, error, "unknown", None

    monkeypatch.setattr(model_configs, "probe_model_capabilities", fake_probe)
    return calls


async def _mark_ready(session, config_id, status="verified", usability="verified"):
    row = await session.get(ModelConfig, uuid.UUID(config_id))
    row.status = status
    row.usability_status = usability
    await session.commit()


async def test_create_encrypts_key_and_never_returns_plaintext(client, user, session):
    payload, body = await _create(client, user, base_url=PUBLIC_URL + "/")
    assert body["base_url"] == PUBLIC_URL
    assert body["has_api_key"] is True
    assert body["enabled"] is False
    assert body["status"] == "unverified"
    assert body["usability_status"] == "unverified"
    assert "api_key" not in body

    stored = await session.get(ModelConfig, uuid.UUID(body["id"]))
    assert payload["api_key"] not in stored.api_key_ciphertext
    assert decrypt_secret(stored.api_key_ciphertext, stored.api_key_nonce) == payload["api_key"]


async def test_create_rejects_unsafe_base_url(client, user):
    response = await client.post(BASE, headers=user.headers, json=_payload(base_url="http://127.0.0.1/v1"))
    assert response.status_code == 422


async def test_create_rejects_context_window_for_non_chat(client, user):
    response = await client.post(BASE, headers=user.headers, json=_payload(kind="embedding", context_window_tokens=4096))
    assert response.status_code == 422


async def test_list_is_scoped_to_the_user(client, user, other_user):
    _, first = await _create(client, user, name="mine")
    await _create(client, other_user, name="theirs")
    response = await client.get(BASE, headers=user.headers)
    assert response.status_code == 200
    assert [item["name"] for item in response.json()] == ["mine"]
    assert first["has_api_key"] is True


async def test_update_name_keeps_status_but_credentials_reset_and_disable(client, user, session):
    _, created = await _create(client, user)
    await _mark_ready(session, created["id"])
    enabled = await client.post(f"{BASE}/{created['id']}/enable", headers=user.headers)
    assert enabled.status_code == 200 and enabled.json()["enabled"] is True

    renamed = await client.patch(f"{BASE}/{created['id']}", headers=user.headers, json={"name": "新名字"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "新名字"
    assert renamed.json()["enabled"] is True
    assert renamed.json()["status"] == "verified"
    assert renamed.json()["usability_status"] == "verified"

    changed = await client.patch(f"{BASE}/{created['id']}", headers=user.headers, json={"model_name": "another-model"})
    assert changed.status_code == 200
    assert changed.json()["enabled"] is False
    assert changed.json()["status"] == "unverified"
    assert changed.json()["verification_error"] is None
    assert changed.json()["usability_status"] == "unverified"
    assert changed.json()["usability_tested_at"] is None


async def test_update_without_changes_is_rejected(client, user):
    _, created = await _create(client, user)
    response = await client.patch(f"{BASE}/{created['id']}", headers=user.headers, json={})
    assert response.status_code == 422


async def test_enable_requires_a_tested_card(client, user):
    _, created = await _create(client, user)
    response = await client.post(f"{BASE}/{created['id']}/enable", headers=user.headers)
    assert response.status_code == 409
    assert "测试" in response.json()["message"]


async def test_test_endpoint_writes_status_without_enabling(client, user, monkeypatch):
    _, created = await _create(client, user)
    calls = _patch_probe(monkeypatch, status="verified")

    response = await client.post(f"{BASE}/{created['id']}/test", headers=user.headers)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "verified"
    assert body["enabled"] is False
    assert body["last_tested_at"] is not None
    assert calls and calls[0][0] == PUBLIC_URL


async def test_failed_test_disables_an_enabled_card(client, user, session, monkeypatch):
    _, created = await _create(client, user)
    await _mark_ready(session, created["id"])
    assert (await client.post(f"{BASE}/{created['id']}/enable", headers=user.headers)).status_code == 200

    _patch_probe(monkeypatch, status="failed", error="API Key 无效或无权限")
    response = await client.post(f"{BASE}/{created['id']}/test", headers=user.headers)
    assert response.status_code == 200
    assert response.json()["status"] == "failed"
    assert response.json()["enabled"] is False


async def test_unsupported_provider_can_be_enabled_after_usability_check(client, user, monkeypatch):
    _, created = await _create(client, user)
    _patch_probe(monkeypatch, status="unsupported", error="服务商不支持 GET /models")
    _patch_usability(monkeypatch, status="verified")
    tested = await client.post(f"{BASE}/{created['id']}/test", headers=user.headers)
    assert tested.json()["status"] == "unsupported"
    verified = await client.post(f"{BASE}/{created['id']}/verify-model", headers=user.headers)
    assert verified.json()["usability_status"] == "verified"
    enabled = await client.post(f"{BASE}/{created['id']}/enable", headers=user.headers)
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True


async def test_enable_requires_usability_test(client, user, session):
    _, created = await _create(client, user)
    await _mark_ready(session, created["id"], usability="unverified")
    response = await client.post(f"{BASE}/{created['id']}/enable", headers=user.headers)
    assert response.status_code == 409
    assert "可用性" in response.json()["message"]


async def test_verify_model_sends_one_real_probe(client, user, monkeypatch):
    _, created = await _create(client, user)
    calls = _patch_usability(monkeypatch, status="verified")
    response = await client.post(f"{BASE}/{created['id']}/verify-model", headers=user.headers)
    assert response.status_code == 200
    body = response.json()
    assert body["usability_status"] == "verified"
    assert body["usability_error"] is None
    assert body["usability_tested_at"] is not None
    assert body["enabled"] is False
    assert calls == [("chat", PUBLIC_URL, "test-model")]


async def test_failed_usability_test_disables_an_enabled_card(client, user, session, monkeypatch):
    _, created = await _create(client, user)
    await _mark_ready(session, created["id"])
    assert (await client.post(f"{BASE}/{created['id']}/enable", headers=user.headers)).status_code == 200

    _patch_usability(monkeypatch, status="failed", error="模型未开通")
    response = await client.post(f"{BASE}/{created['id']}/verify-model", headers=user.headers)
    assert response.status_code == 200
    assert response.json()["usability_status"] == "failed"
    assert response.json()["usability_error"] == "模型未开通"
    assert response.json()["enabled"] is False


async def test_only_one_card_per_kind_can_be_enabled(client, user, session):
    _, first = await _create(client, user, name="first")
    _, second = await _create(client, user, name="second")
    _, embedding = await _create(client, user, kind="embedding", name="embedding")
    for item in (first, second, embedding):
        await _mark_ready(session, item["id"])

    assert (await client.post(f"{BASE}/{first['id']}/enable", headers=user.headers)).json()["enabled"] is True
    assert (await client.post(f"{BASE}/{second['id']}/enable", headers=user.headers)).json()["enabled"] is True
    session.expire_all()
    chat_rows = (await session.scalars(select(ModelConfig).where(ModelConfig.kind == "chat"))).all()
    assert [item.enabled for item in chat_rows].count(True) == 1
    assert next(item for item in chat_rows if item.name == "first").enabled is False

    assert (await client.post(f"{BASE}/{embedding['id']}/enable", headers=user.headers)).json()["enabled"] is True
    session.expire_all()
    chat_rows = (await session.scalars(select(ModelConfig).where(ModelConfig.kind == "chat"))).all()
    embedding_rows = (await session.scalars(select(ModelConfig).where(ModelConfig.kind == "embedding"))).all()
    assert [item.enabled for item in chat_rows].count(True) == 1
    assert [item.enabled for item in embedding_rows].count(True) == 1


async def test_disable_and_delete_enabled_card(client, user, session):
    _, created = await _create(client, user)
    await _mark_ready(session, created["id"])
    await client.post(f"{BASE}/{created['id']}/enable", headers=user.headers)
    disabled = await client.post(f"{BASE}/{created['id']}/disable", headers=user.headers)
    assert disabled.status_code == 200 and disabled.json()["enabled"] is False

    deleted = await client.delete(f"{BASE}/{created['id']}", headers=user.headers)
    assert deleted.status_code == 204
    session.expire_all()
    assert await session.get(ModelConfig, uuid.UUID(created["id"])) is None


async def test_remote_models_supports_unsaved_and_saved_cards(client, user, monkeypatch):
    _patch_probe(monkeypatch, status="verified", models=["m-1", "m-2"])
    unsaved = await client.post(f"{BASE}/remote-models", headers=user.headers, json={"base_url": PUBLIC_URL, "api_key": "sk-test"})
    assert unsaved.status_code == 200
    assert unsaved.json() == {"items": ["m-1", "m-2"], "error": None}

    _, created = await _create(client, user)
    saved = await client.post(f"{BASE}/{created['id']}/remote-models", headers=user.headers)
    assert saved.status_code == 200
    assert saved.json()["items"] == ["m-1", "m-2"]


async def test_remote_models_reports_provider_error(client, user, monkeypatch):
    _patch_probe(monkeypatch, status="unsupported", error="服务商不支持 GET /models", models=[])
    response = await client.post(f"{BASE}/remote-models", headers=user.headers, json={"base_url": PUBLIC_URL, "api_key": "sk-test"})
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert "不支持" in response.json()["error"]


async def test_cards_are_user_scoped(client, user, other_user):
    _, created = await _create(client, user)
    for method, path, body in (
        ("patch", f"{BASE}/{created['id']}", {"name": "hijack"}),
        ("delete", f"{BASE}/{created['id']}", None),
        ("post", f"{BASE}/{created['id']}/test", None),
        ("post", f"{BASE}/{created['id']}/verify-model", None),
        ("post", f"{BASE}/{created['id']}/enable", None),
        ("post", f"{BASE}/{created['id']}/remote-models", None),
    ):
        kwargs = {"headers": other_user.headers}
        if body is not None:
            kwargs["json"] = body
        response = await getattr(client, method)(path, **kwargs)
        assert response.status_code == 404, (method, path, response.text)
