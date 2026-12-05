"""Provider 层补充测试：chat 协议、Embedding 客户端、OpenAI 兼容客户端与 URL 校验。"""

import asyncio
import json

import httpx
import pytest
from botocore.exceptions import ClientError

from app.config import get_settings
from app.models import ModelConfig, User
from app.providers import embedding as embedding_module
from app.providers import openai_compatible as oc_module
from app.providers.chat import ChatProvider
from app.providers.embedding import (
    EmbeddingProvider,
    UserEmbeddingProvider,
    processing_error,
)
from app.providers.openai_compatible import OpenAICompatibleChatProvider
from app.providers.url_validation import pin_provider_base_url, validate_provider_base_url
from app.security.provider_credentials import encrypt_secret


def _install_mock_transport(monkeypatch, module, handler):
    """把模块内 httpx.AsyncClient 换成走 MockTransport 的等价实现。"""
    original_client = httpx.AsyncClient

    def factory(**kwargs):
        kwargs.pop("transport", None)
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", factory)


class TestChatProtocol:
    def test_protocol_import_exposes_runtime_checkable_shape(self):
        """ChatProvider 只声明协议；实现类不需要继承也能被识别（结构化类型）。"""
        assert ChatProvider is not None
        assert "complete" in dir(ChatProvider)


class TestProcessingErrorVariants:
    def _http_error(self, status: int, payload) -> httpx.HTTPStatusError:
        request = httpx.Request("POST", "https://example.com/embeddings")
        response = httpx.Response(status, request=request, json=payload)
        return httpx.HTTPStatusError("failed", request=request, response=response)

    def test_non_json_error_body_falls_back_to_generic_label(self):
        """Provider 返回非 JSON 时不能因为解析错误而崩掉错误分类。"""
        request = httpx.Request("POST", "https://example.com/embeddings")
        response = httpx.Response(400, request=request, content=b"<html>bad gateway</html>")
        error = httpx.HTTPStatusError("failed", request=request, response=response)

        code, message, retryable = processing_error(error)

        assert code == "EMBEDDING_HTTP_400"
        assert message == "向量服务请求失败（HTTP 400）"
        assert retryable is False

    def test_batch_limit_message_is_classified(self):
        code, message, retryable = processing_error(
            self._http_error(400, {"error": {"code": "BatchSizeExceeded", "message": "batch size too large"}})
        )
        assert code == "EMBEDDING_HTTP_400"
        assert "批次" in message
        assert "BatchSizeExceeded" in message
        assert retryable is False

    def test_input_length_message_is_classified(self):
        _, message, _ = processing_error(
            self._http_error(400, {"error": {"code": "InvalidParameter", "message": "input token length exceeded"}})
        )
        assert "输入长度" in message

    def test_count_mismatch_value_error_is_translated(self):
        code, message, retryable = processing_error(ValueError("embedding count mismatch: expected 2, got 1"))
        assert code == "INVALID_DOCUMENT"
        assert "数量" in message
        assert retryable is False

    def test_empty_input_value_error_is_translated(self):
        _, message, _ = processing_error(ValueError("embedding input 0 is empty"))
        assert "文本块为空" in message

    def test_storage_client_error_without_status_is_not_retryable(self):
        code, _, retryable = processing_error(ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject"))
        assert code == "SOURCE_STORAGE_ERROR"
        assert retryable is False


class TestEmbeddingRetryBudget:
    async def test_zero_attempt_budget_reports_missing_response(self, monkeypatch):
        """重试预算为 0（等价于不发起请求）时必须显式失败，而不是静默返回空。"""
        settings = get_settings().model_copy(update={"embedding_max_retries": -1})

        def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 不应被调用
            raise AssertionError("no HTTP request expected")

        _install_mock_transport(monkeypatch, embedding_module, handler)
        with pytest.raises(RuntimeError, match="did not return a response"):
            await EmbeddingProvider()._embed_batches(
                ["hello"], api_key="k", model="m", base_url="https://x", settings=settings
            )


class TestUserEmbeddingProviderCredentials:
    async def _seed_config(self, session, *, status="verified") -> tuple[User, ModelConfig]:
        user = User(email="embed-user@example.com", nickname="e", password_hash="x")
        session.add(user)
        await session.flush()
        encrypted = encrypt_secret("sk-embedding-key")
        config = ModelConfig(
            user_id=user.id, kind="embedding", name="embed", base_url="https://api.example.com/v1",
            model_name="text-embedding-v3", api_key_ciphertext=encrypted.ciphertext,
            api_key_nonce=encrypted.nonce, enabled=True, status=status,
        )
        session.add(config)
        await session.commit()
        return user, config

    async def test_embed_query_decrypts_config_and_calls_embeddings(self, session, monkeypatch):
        """embed_query 必须从用户启用的卡片解密密钥，并按维度校验返回向量。"""
        user, _ = await self._seed_config(session)
        dimensions = get_settings().embedding_dimensions
        vector = [float(index) for index in range(dimensions)]
        requests: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(json.loads(request.content))
            assert request.headers["Authorization"] == "Bearer sk-embedding-key"
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": vector}]})

        _install_mock_transport(monkeypatch, embedding_module, handler)

        result = await UserEmbeddingProvider(session, user.id).embed_query("hello")

        assert result == vector
        assert requests == [{"model": "text-embedding-v3", "input": ["hello"]}]

    async def test_embed_documents_uses_full_settings_and_returns_all_vectors(self, session, monkeypatch):
        """embed_documents 走同样的凭证解析，但保留配置里的批量/重试预算。"""
        user, _ = await self._seed_config(session)
        dimensions = get_settings().embedding_dimensions
        seen: list[list[str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            seen.append(body["input"])
            return httpx.Response(
                200,
                json={"data": [{"index": index, "embedding": [0.0] * dimensions}
                               for index in range(len(body["input"]))]},
            )

        _install_mock_transport(monkeypatch, embedding_module, handler)

        vectors = await UserEmbeddingProvider(session, user.id).embed_documents(["a", "b"])

        assert len(vectors) == 2
        assert seen == [["a", "b"]]


class TestOpenAICompatibleProbeAndErrors:
    @pytest.fixture(autouse=True)
    def _allow_local(self, monkeypatch):
        monkeypatch.setenv("CODEATLAS_ALLOW_LOCAL_PROVIDER_URLS", "1")

    async def test_probe_chat_sends_tiny_completion(self, monkeypatch):
        """探针请求必须真的打 /chat/completions 且带模型名，否则无法发现未激活模型。"""
        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith("/chat/completions")
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "pong"}}]})

        _install_mock_transport(monkeypatch, oc_module, handler)
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        assert await provider.probe_chat("qwen-max") is None
        assert captured[0]["model"] == "qwen-max"
        assert captured[0]["messages"] == [{"role": "user", "content": "ping"}]
        assert captured[0]["stream"] is False
        assert captured[0]["max_tokens"] == 16

    async def test_probe_chat_rejects_empty_choices(self, monkeypatch):
        _install_mock_transport(monkeypatch, oc_module, lambda request: httpx.Response(200, json={"choices": []}))
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        with pytest.raises(ValueError, match="provider returned no choices"):
            await provider.probe_chat("m")

    async def test_complete_rejects_missing_message_object(self, monkeypatch):
        _install_mock_transport(
            monkeypatch,
            oc_module,
            lambda request: httpx.Response(200, json={"choices": [{"message": "text"}]}),
        )
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        with pytest.raises(ValueError, match="no valid message"):
            await provider.complete([{"role": "user", "content": "hi"}], "m")

    async def test_complete_rejects_invalid_content_parts(self, monkeypatch):
        _install_mock_transport(
            monkeypatch,
            oc_module,
            lambda request: httpx.Response(
                200, json={"choices": [{"message": {"role": "assistant", "content": [{"type": "image_url"}]}}]}
            ),
        )
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        with pytest.raises(ValueError, match="invalid message content"):
            await provider.complete([{"role": "user", "content": "hi"}], "m")

    async def test_pre_set_stop_event_cancels_completion(self, monkeypatch):
        """停止信号在请求返回前已置位时，必须抛出 CancelledError 而不是继续等待。"""
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "late"}}]})

        _install_mock_transport(monkeypatch, oc_module, handler)
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")
        stop = asyncio.Event()
        stop.set()

        with pytest.raises(asyncio.CancelledError):
            await provider.complete([{"role": "user", "content": "hi"}], "m", stop_event=stop)

    async def test_unset_stop_event_is_cancelled_at_the_end(self, monkeypatch):
        """正常完成后仍要取消未触发的 stop 任务，避免任务泄漏。"""
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

        _install_mock_transport(monkeypatch, oc_module, handler)
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")
        stop = asyncio.Event()

        assert await provider.complete([{"role": "user", "content": "hi"}], "m", stop_event=stop) == "ok"
        assert not stop.is_set()


class TestToolCallingRoundTrip:
    @pytest.fixture(autouse=True)
    def _allow_local(self, monkeypatch):
        monkeypatch.setenv("CODEATLAS_ALLOW_LOCAL_PROVIDER_URLS", "1")

    async def test_complete_turn_accepts_tool_call_with_null_content(self, monkeypatch):
        captured: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call-1", "type": "function",
                                "function": {"name": "codeatlas_probe", "arguments": "{}"}}],
            }}]})

        _install_mock_transport(monkeypatch, oc_module, handler)
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")
        turn = await provider.complete_turn(
            [{"role": "user", "content": "hi"}], "m",
            tools=[{"type": "function", "function": {"name": "codeatlas_probe", "parameters": {}}}],
        )

        assert captured[0]["tools"][0]["function"]["name"] == "codeatlas_probe"
        assert turn.content == ""
        assert turn.tool_calls[0]["id"] == "call-1"
        with pytest.raises(ValueError, match="empty message content"):
            await provider.complete([{"role": "user", "content": "hi"}], "m")

    async def test_probe_tools_verifies_a_real_round_trip(self, monkeypatch):
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads(request.content))
            if len(bodies) == 1:
                return httpx.Response(200, json={"choices": [{"message": {
                    "role": "assistant", "content": None,
                    "tool_calls": [{"id": "probe-1", "type": "function",
                                    "function": {"name": "codeatlas_probe", "arguments": "{}"}}],
                }}]})
            return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]})

        _install_mock_transport(monkeypatch, oc_module, handler)
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")
        capability, error = await provider.probe_tools("m")

        assert (capability, error) == ("verified", None)
        assert bodies[1]["messages"][-1] == {"role": "tool", "tool_call_id": "probe-1", "content": '{"ok": true}'}

    async def test_probe_tools_marks_model_that_answers_without_calling(self, monkeypatch):
        _install_mock_transport(
            monkeypatch, oc_module,
            lambda request: httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "不需要工具"}}]}),
        )
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")
        assert (await provider.probe_tools("m"))[0] == "unsupported"

    async def test_probe_tools_keeps_transient_failure_retryable(self, monkeypatch):
        _install_mock_transport(
            monkeypatch, oc_module,
            lambda request: httpx.Response(500, json={"error": {"message": "upstream"}}),
        )
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")
        assert (await provider.probe_tools("m"))[0] == "unknown"


class TestProviderUrlProductionGuard:
    def test_plain_http_is_rejected_in_production(self, monkeypatch):
        """生产环境禁止明文 HTTP，即使主机名是公网地址。"""
        monkeypatch.setenv("APP_ENV", "production")
        monkeypatch.delenv("CODEATLAS_ALLOW_LOCAL_PROVIDER_URLS", raising=False)

        with pytest.raises(ValueError, match="must use https in production"):
            pin_provider_base_url("http://api.example.com/v1")

    def test_validate_provider_base_url_returns_normalized_url(self, monkeypatch):
        """只做校验的入口返回去掉末尾斜杠的规范 URL。"""
        monkeypatch.setenv("CODEATLAS_ALLOW_LOCAL_PROVIDER_URLS", "1")

        assert validate_provider_base_url("http://127.0.0.1:8000/v1/") == "http://127.0.0.1:8000/v1"
