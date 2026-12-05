"""Pydantic schema 与配置的补充分支测试。"""

import pytest
from pydantic import ValidationError

from app.config import Settings
from app.schemas import (
    ConversationCreate,
    ConversationUpdate,
    ModelConfigCreate,
    ModelConfigUpdate,
    ProblemCreate,
    ProblemUpdate,
    RemoteModelsRequest,
    RetryRequest,
    UserUpdate,
)


def _problem_payload(**overrides) -> dict:
    payload = {
        "title": "两数之和",
        "difficulty": "easy",
        "statement": "s",
        "input_description": "i",
        "output_description": "o",
        "constraints": "c",
    }
    payload.update(overrides)
    return payload


class TestSettingsRetentionBranch:
    def test_explicit_retention_is_not_overwritten(self):
        """显式配置的保留天数不能被 refresh_token_expire_days 覆盖。"""
        settings = Settings(refresh_token_retention_days=3, refresh_token_expire_days=11)
        assert settings.refresh_token_retention_days == 3


class TestSchemaOptionalValidators:
    def test_user_update_accepts_none_nickname(self):
        assert UserUpdate(nickname=None).nickname is None

    def test_user_update_strips_valid_nickname(self):
        assert UserUpdate(nickname="  新昵称  ").nickname == "新昵称"

    def test_user_update_blank_nickname_is_rejected(self):
        with pytest.raises(ValidationError):
            UserUpdate(nickname="   ")

    def test_conversation_create_normalizes_title(self):
        assert ConversationCreate(title="  新对话  ").title == "新对话"
        with pytest.raises(ValidationError):
            ConversationCreate(title="   ")

    def test_conversation_update_accepts_none_title(self):
        update = ConversationUpdate(title=None, pinned=True)
        assert update.title is None and update.pinned is True

    def test_conversation_update_strips_valid_title(self):
        assert ConversationUpdate(title="  新标题  ").title == "新标题"

    def test_conversation_update_blank_title_is_rejected(self):
        with pytest.raises(ValidationError):
            ConversationUpdate(title="   ")

    def test_retry_request_accepts_none_and_rejects_blank(self):
        assert RetryRequest(content=None).content is None
        with pytest.raises(ValidationError):
            RetryRequest(content="   ")

    def test_retry_request_strips_valid_content(self):
        assert RetryRequest(content="  继续  ").content == "继续"

    def test_problem_text_blank_after_strip_is_rejected(self):
        """长度校验只看到三个空格，去空白后必须再拦一次。"""
        with pytest.raises(ValidationError, match="value must not be blank"):
            ProblemCreate(**_problem_payload(statement="   "))

    def test_problem_explicit_supported_languages_are_kept(self):
        created = ProblemCreate(**_problem_payload(supported_languages=["cpp17"]))
        assert created.supported_languages == ["cpp17"]

    def test_problem_create_rejects_unsupported_languages(self):
        with pytest.raises(ValidationError, match="unsupported languages"):
            ProblemCreate(**_problem_payload(supported_languages=["rust"]))

    def test_problem_update_optional_tags_are_cleaned(self):
        update = ProblemUpdate(tags=["  dp ", "dp", ""])
        assert update.tags == ["dp"]

    def test_problem_update_explicit_none_languages_is_allowed(self):
        assert ProblemUpdate(supported_languages=None).supported_languages is None

    def test_problem_update_valid_languages_pass_through(self):
        assert ProblemUpdate(supported_languages=["python3"]).supported_languages == ["python3"]

    def test_problem_update_rejects_empty_languages(self):
        with pytest.raises(ValidationError, match="at least one supported language"):
            ProblemUpdate(supported_languages=[])

    def test_problem_update_rejects_unsupported_languages(self):
        with pytest.raises(ValidationError, match="unsupported languages"):
            ProblemUpdate(supported_languages=["rust"])

    def test_model_config_create_rejects_blank_field(self):
        with pytest.raises(ValidationError, match="value must not be blank"):
            ModelConfigCreate(kind="chat", name="  ", base_url="https://x/v1", model_name="m", api_key="k")

    def test_model_config_update_accepts_none(self):
        assert ModelConfigUpdate(name=None).name is None

    def test_model_config_update_strips_valid_name(self):
        assert ModelConfigUpdate(name="  连接  ").name == "连接"

    def test_model_config_update_rejects_blank_name(self):
        with pytest.raises(ValidationError, match="value must not be blank"):
            ModelConfigUpdate(name="   ")

    def test_remote_models_blank_url_is_rejected(self):
        with pytest.raises(ValidationError, match="value must not be blank"):
            RemoteModelsRequest(base_url="  ", api_key="sk-1")
