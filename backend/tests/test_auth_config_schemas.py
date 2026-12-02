"""密码/JWT 基础件、配置守卫与 Pydantic schema 的单元测试。"""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from pydantic import ValidationError

from app.auth import (
    create_access_token,
    create_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from app.config import Settings, get_settings, validate_embedding_dimension


class TestPasswordHashing:
    def test_hash_is_verifiable_and_salted(self):
        """同一密码两次哈希不同（加盐），但都能验证通过。"""
        first = hash_password("hunter2-hunter2")
        second = hash_password("hunter2-hunter2")

        assert first != second
        assert verify_password("hunter2-hunter2", first)
        assert verify_password("hunter2-hunter2", second)

    def test_plaintext_is_not_stored(self):
        hashed = hash_password("plain-secret-value")
        assert "plain-secret-value" not in hashed

    def test_wrong_password_and_garbage_hash_return_false(self):
        """验证失败返回 False 而不是抛异常，避免把 500 暴露成账号探测面。"""
        hashed = hash_password("right-password")
        assert verify_password("wrong-password", hashed) is False
        assert verify_password("whatever", "not-a-valid-argon2-hash") is False


class TestTokens:
    def test_access_token_carries_required_claims(self):
        user_id = uuid.uuid4()
        token = create_access_token(user_id, auth_version=7)
        payload = jwt.decode(token, get_settings().jwt_secret_key, algorithms=["HS256"])

        assert payload["sub"] == str(user_id)
        assert payload["type"] == "access"
        assert payload["auth_version"] == 7
        assert payload["jti"]
        assert payload["exp"] > payload["iat"]

    def test_access_token_has_unique_jti_per_issue(self):
        """每次签发的 jti 不同，便于后续做令牌吊销。"""
        user_id = uuid.uuid4()
        first = jwt.decode(create_access_token(user_id), get_settings().jwt_secret_key, algorithms=["HS256"])
        second = jwt.decode(create_access_token(user_id), get_settings().jwt_secret_key, algorithms=["HS256"])
        assert first["jti"] != second["jti"]

    def test_refresh_token_is_random_and_hashed_for_storage(self):
        """刷新令牌落库只存 sha256，原文不可从库中还原。"""
        raw, stored_hash, expires = create_refresh_token()
        other_raw, other_hash, _ = create_refresh_token()

        assert raw != other_raw
        assert stored_hash == hashlib.sha256(raw.encode()).hexdigest()
        assert stored_hash == hash_refresh_token(raw)
        assert raw not in stored_hash
        assert expires > datetime.now(UTC) + timedelta(days=1)

    def test_access_token_expires_per_settings(self):
        token = create_access_token(uuid.uuid4())
        payload = jwt.decode(token, get_settings().jwt_secret_key, algorithms=["HS256"])
        expected = timedelta(minutes=get_settings().access_token_expire_minutes)
        assert abs((payload["exp"] - payload["iat"]) - expected.total_seconds()) < 5


class TestEmbeddingDimensionGuard:
    def test_accepts_matching_vector_type(self):
        validate_embedding_dimension(1024, "vector(1024)")

    def test_accepts_whitespace_and_case(self):
        validate_embedding_dimension(1536, " VECTOR(1536) ")

    def test_rejects_mismatch_with_actionable_message(self):
        """维度不一致必须启动即失败，否则检索会静默返回错误结果。"""
        with pytest.raises(RuntimeError, match="Embedding dimension mismatch"):
            validate_embedding_dimension(1024, "vector(1536)")


class TestSettingsGuards:
    def _production_kwargs(self, **overrides) -> dict:
        base = {
            "app_env": "production",
            "jwt_secret_key": "x" * 48,
            "model_credential_encryption_key": "y" * 48,
            "minio_root_password": "z" * 24,
            "frontend_url": "https://codeatlas.example.com",
        }
        base.update(overrides)
        return base

    def test_production_accepts_hardened_values(self):
        settings = Settings(**self._production_kwargs())
        assert settings.app_env == "production"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"jwt_secret_key": "short"},
            {"jwt_secret_key": "replace-with-a-long-random-secret"},
            {"minio_root_password": "codeatlas-dev-password"},
            {"frontend_url": "http://localhost:3000"},
            {"model_credential_encryption_key": "too-short"},
            {"model_credential_encryption_key": "replace-with-another-long-random-secret"},
        ],
    )
    def test_production_rejects_development_defaults(self, overrides):
        """生产环境不允许沿用开发默认值，必须启动即失败。"""
        with pytest.raises(ValidationError):
            Settings(**self._production_kwargs(**overrides))

    def test_development_allows_defaults(self):
        settings = Settings(app_env="development")
        assert settings.app_env == "development"

    @pytest.mark.parametrize("field", ["embedding_dimensions", "embedding_batch_size", "chat_history_max_messages"])
    def test_positive_limits_are_enforced(self, field):
        with pytest.raises(ValidationError):
            Settings(**{field: 0})

    def test_negative_auth_rate_limit_is_rejected(self):
        with pytest.raises(ValidationError):
            Settings(auth_rate_limit_per_minute=-1)

    def test_blank_jwt_secret_is_rejected(self):
        with pytest.raises(ValidationError):
            Settings(jwt_secret_key="   ")

    def test_unsupported_document_extension_is_rejected(self):
        """允许列表只能收窄在已知 MIME 表内。"""
        with pytest.raises(ValidationError):
            Settings(allowed_document_extensions={".exe"})

    def test_refresh_retention_defaults_to_expire_days(self):
        settings = Settings(refresh_token_expire_days=11)
        assert settings.refresh_token_retention_days == 11


class TestSchemas:
    def test_register_normalizes_nickname_and_rejects_blank(self):
        from app.schemas import RegisterRequest

        assert RegisterRequest(email="a@example.com", password="12345678", nickname="  昵称  ").nickname == "昵称"
        with pytest.raises(ValidationError):
            RegisterRequest(email="a@example.com", password="12345678", nickname="   ")

    def test_conversation_create_validates_mode_and_forbids_extra(self):
        from app.schemas import ConversationCreate

        assert ConversationCreate().mode == "normal"
        with pytest.raises(ValidationError):
            ConversationCreate(mode="unknown")
        with pytest.raises(ValidationError):
            ConversationCreate(unexpected_field=1)

    def test_conversation_update_requires_at_least_one_field(self):
        from app.schemas import ConversationUpdate

        with pytest.raises(ValidationError):
            ConversationUpdate()
        assert ConversationUpdate(pinned=True).pinned is True

    def test_bulk_request_limits_ids(self):
        from app.schemas import BulkConversationRequest

        with pytest.raises(ValidationError):
            BulkConversationRequest(conversation_ids=[], action="delete")

    def test_chat_request_strips_content_and_validates_language(self):
        from app.schemas import ChatRequest

        assert ChatRequest(content="  hi  ").content == "hi"
        with pytest.raises(ValidationError):
            ChatRequest(content="   ")
        with pytest.raises(ValidationError):
            ChatRequest(content="hi", solution_language="rust")

    def test_problem_requires_supported_language(self):
        from app.schemas import ProblemCreate

        payload = {
            "title": "两数之和",
            "difficulty": "easy",
            "statement": "s",
            "input_description": "i",
            "output_description": "o",
            "constraints": "c",
        }
        with pytest.raises(ValidationError):
            ProblemCreate(**payload, supported_languages=[])
        created = ProblemCreate(**payload)
        assert created.supported_languages == ["cpp", "java", "python"]

    def test_problem_update_requires_a_field(self):
        from app.schemas import ProblemUpdate

        with pytest.raises(ValidationError):
            ProblemUpdate()

    def test_problem_tags_are_trimmed_and_deduplicated(self):
        from app.schemas import ProblemCreate

        payload = {
            "title": "t",
            "difficulty": "easy",
            "statement": "s",
            "input_description": "i",
            "output_description": "o",
            "constraints": "c",
            "tags": ["  dp ", "dp", "", "贪心"],
        }
        assert ProblemCreate(**payload).tags == ["dp", "贪心"]

    def test_model_config_create_trims_text(self):
        from app.schemas import ModelConfigCreate

        created = ModelConfigCreate(kind="chat", name=" conn ", base_url=" https://api.example.com/v1 ", model_name=" m ", api_key=" sk-1 ")
        assert created.name == "conn"
        assert created.base_url == "https://api.example.com/v1"
        assert created.model_name == "m"
        assert created.api_key == "sk-1"

    def test_model_config_context_window_bounds(self):
        from app.schemas import ModelConfigCreate

        assert ModelConfigCreate(kind="chat", name="n", base_url="https://x/v1", model_name="m", api_key="k", context_window_tokens=256).context_window_tokens == 256
        with pytest.raises(ValidationError):
            ModelConfigCreate(kind="chat", name="n", base_url="https://x/v1", model_name="m", api_key="k", context_window_tokens=128)
        with pytest.raises(ValidationError):
            ModelConfigCreate(kind="embedding", name="n", base_url="https://x/v1", model_name="m", api_key="k", context_window_tokens=4096)

    def test_model_config_update_requires_at_least_one_field(self):
        from app.schemas import ModelConfigUpdate

        with pytest.raises(ValidationError):
            ModelConfigUpdate()
        with pytest.raises(ValidationError):
            ModelConfigUpdate(name="   ")

    def test_remote_models_request_trims_text(self):
        from app.schemas import RemoteModelsRequest

        payload = RemoteModelsRequest(base_url=" https://api.example.com/v1 ", api_key=" sk-1 ")
        assert payload.base_url == "https://api.example.com/v1"
        assert payload.api_key == "sk-1"

    def test_message_response_requires_position(self):
        from app.schemas import MessageResponse

        assert "position" in MessageResponse.model_fields
