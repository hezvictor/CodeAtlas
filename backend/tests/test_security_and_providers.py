"""凭据加密、URL 校验与模型 Provider 的单元测试（外部 HTTP 全部打桩）。"""

import base64
import json

import httpx
import pytest
from botocore.exceptions import ClientError
from cryptography.exceptions import InvalidTag

from app.config import get_settings
from app.providers import embedding as embedding_module
from app.providers import openai_compatible as oc_module
from app.providers import reranker as reranker_module
from app.providers.embedding import (
    EmbeddingProvider,
    UserEmbeddingProvider,
    embedding_batch_limit,
    processing_error,
    validate_embedding_vectors,
)
from app.providers.openai_compatible import OpenAICompatibleChatProvider
from app.providers.url_validation import _is_private_host, pin_provider_base_url
from app.security.provider_credentials import decrypt_secret, encrypt_secret


class TestProviderCredentials:
    def test_roundtrip_returns_original_secret(self):
        """加密后可还原原文，且每次的 nonce 不同。"""
        first = encrypt_secret("sk-secret-value")
        second = encrypt_secret("sk-secret-value")

        assert decrypt_secret(first.ciphertext, first.nonce) == "sk-secret-value"
        assert first.nonce != second.nonce
        assert first.ciphertext != second.ciphertext

    def test_ciphertext_is_not_plaintext(self):
        """落库字段不能包含明文密钥。"""
        secret = "sk-very-identifiable-value"
        encrypted = encrypt_secret(secret)
        decoded = base64.urlsafe_b64decode(encrypted.ciphertext)
        assert secret.encode() not in decoded

    def test_empty_secret_is_rejected(self):
        with pytest.raises(ValueError, match="must not be empty"):
            encrypt_secret("")

    def test_missing_master_key_raises(self, monkeypatch):
        """未配置主密钥时不能静默降级成明文。"""
        monkeypatch.delenv("MODEL_CREDENTIAL_ENCRYPTION_KEY", raising=False)
        with pytest.raises(RuntimeError, match="MODEL_CREDENTIAL_ENCRYPTION_KEY"):
            encrypt_secret("value")

    def test_tampered_ciphertext_fails_authentication(self):
        """篡改密文必须解密失败，而不是返回错误明文。"""
        encrypted = encrypt_secret("value")
        raw = bytearray(base64.urlsafe_b64decode(encrypted.ciphertext))
        raw[0] ^= 0xFF
        tampered = base64.urlsafe_b64encode(bytes(raw)).decode()
        with pytest.raises(InvalidTag):
            decrypt_secret(tampered, encrypted.nonce)


class TestProviderUrlValidation:
    def test_private_hosts_are_detected(self):
        """回环、内网、链路本地与保留地址都视为私网。"""
        for host in ["localhost", "127.0.0.1", "10.1.2.3", "192.168.1.1", "169.254.1.1", "::1", "db.internal"]:
            assert _is_private_host(host), host

    def test_public_host_is_not_private(self):
        assert not _is_private_host("8.8.8.8")

    def test_private_literal_requires_explicit_opt_in(self, monkeypatch):
        with pytest.raises(ValueError, match="private network"):
            pin_provider_base_url("http://127.0.0.1:8000/v1")

        monkeypatch.setenv("CODEATLAS_ALLOW_LOCAL_PROVIDER_URLS", "1")
        normalized, headers, extensions = pin_provider_base_url("http://127.0.0.1:8000/v1/")
        assert normalized == "http://127.0.0.1:8000/v1"
        assert headers == {"Host": "127.0.0.1:8000"}
        assert extensions == {"sni_hostname": "127.0.0.1"}

    def test_credentials_in_url_are_rejected(self, monkeypatch):
        monkeypatch.setenv("CODEATLAS_ALLOW_LOCAL_PROVIDER_URLS", "1")
        with pytest.raises(ValueError, match="must not contain credentials"):
            pin_provider_base_url("http://user:pass@127.0.0.1:8000/v1")

    def test_non_http_scheme_is_rejected(self):
        with pytest.raises(ValueError, match="http or https"):
            pin_provider_base_url("file:///etc/passwd")

    def test_public_hostname_is_resolved_and_pinned(self, monkeypatch):
        """域名解析成具体 IP 后固定连接，防止 DNS 重绑定。"""
        monkeypatch.setattr(
            "app.providers.url_validation.socket.getaddrinfo",
            lambda *args, **kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))],
        )
        normalized, headers, extensions = pin_provider_base_url("https://api.example.com/v1/")
        assert normalized == "https://93.184.216.34/v1"
        assert headers == {"Host": "api.example.com"}
        assert extensions == {"sni_hostname": "api.example.com"}

    def test_resolving_to_private_address_is_rejected(self, monkeypatch):
        monkeypatch.setattr(
            "app.providers.url_validation.socket.getaddrinfo",
            lambda *args, **kwargs: [(2, 1, 6, "", ("10.0.0.5", 443))],
        )
        with pytest.raises(ValueError, match="private network"):
            pin_provider_base_url("https://rebind.example.com/v1")

    def test_unresolvable_host_is_rejected(self, monkeypatch):
        def boom(*args, **kwargs):
            raise OSError("no such host")

        monkeypatch.setattr("app.providers.url_validation.socket.getaddrinfo", boom)
        with pytest.raises(ValueError, match="could not be resolved"):
            pin_provider_base_url("https://missing.example.com/v1")


class TestEmbeddingHelpers:
    def test_batch_limit_follows_model_restrictions(self):
        """百炼 text-embedding-v3/v4 单批最多 10 条，其余模型最多 25 条。"""
        assert embedding_batch_limit("text-embedding-v3", 100) == 10
        assert embedding_batch_limit("text-embedding-v4", 3) == 3
        assert embedding_batch_limit("other-model", 100) == 25
        assert embedding_batch_limit("other-model", 0) == 1

    def test_vector_validation_rejects_count_mismatch(self):
        with pytest.raises(ValueError, match="count mismatch"):
            validate_embedding_vectors([[0.0] * 3], expected_count=2, dimensions=3)

    def test_vector_validation_rejects_dimension_mismatch(self):
        with pytest.raises(ValueError, match="dimension mismatch"):
            validate_embedding_vectors([[0.0] * 2], expected_count=1, dimensions=3)

    def test_vector_validation_passes_through(self):
        vectors = [[0.0, 1.0]]
        assert validate_embedding_vectors(vectors, 1, 2) is vectors

    def _http_error(self, status: int, payload: dict | None = None) -> httpx.HTTPStatusError:
        request = httpx.Request("POST", "https://example.com/embeddings")
        response = httpx.Response(
            status, request=request, json=payload or {"error": {"code": "InvalidApiKey", "message": "bad"}}
        )
        return httpx.HTTPStatusError("failed", request=request, response=response)

    def test_http_401_is_mapped_to_credential_message(self):
        code, message, retryable = processing_error(self._http_error(401))
        assert code == "EMBEDDING_HTTP_401"
        assert "配置或权限无效" in message
        assert retryable is False

    def test_http_429_and_5xx_are_retryable(self):
        for status in (429, 500, 503):
            _, _, retryable = processing_error(self._http_error(status))
            assert retryable is True, status

    def test_http_error_message_never_leaks_response_body(self):
        """错误文案只允许出现清洗后的 provider code，不能回显原始响应。"""
        _, message, _ = processing_error(
            self._http_error(400, {"error": {"code": "Bad<Thing>", "message": "secret prompt text"}})
        )
        assert "secret prompt text" not in message
        assert "<" not in message

    def test_timeout_is_retryable(self):
        code, _, retryable = processing_error(httpx.ReadTimeout("timed out"))
        assert code == "SERVICE_UNAVAILABLE"
        assert retryable is True

    def test_missing_source_object_is_not_retryable(self):
        error = ClientError({"Error": {"Code": "NoSuchKey"}, "ResponseMetadata": {"HTTPStatusCode": 404}}, "GetObject")
        code, _, retryable = processing_error(error)
        assert code == "SOURCE_FILE_MISSING"
        assert retryable is False

    def test_storage_5xx_is_retryable(self):
        error = ClientError({"Error": {"Code": "InternalError"}, "ResponseMetadata": {"HTTPStatusCode": 503}}, "PutObject")
        code, _, retryable = processing_error(error)
        assert code == "SOURCE_STORAGE_ERROR"
        assert retryable is True

    def test_value_errors_are_translated_for_users(self):
        code, message, retryable = processing_error(ValueError("embedding dimension mismatch: expected 1024"))
        assert code == "INVALID_DOCUMENT"
        assert "向量维度" in message
        assert retryable is False

    def test_unknown_error_uses_generic_message(self):
        code, message, _ = processing_error(RuntimeError("boom with api key sk-secret"))
        assert code == "DOCUMENT_PROCESSING_FAILED"
        assert "sk-secret" not in message


def _install_mock_transport(monkeypatch, module, handler):
    """把模块内 httpx.AsyncClient 换成走 MockTransport 的等价实现。

    ``module.httpx`` 就是全局 httpx 模块，因此在替换前必须先抓住原始类，
    否则工厂函数会递归调用自己。
    """
    original_client = httpx.AsyncClient

    def factory(**kwargs):
        kwargs.pop("transport", None)
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", factory)


class TestEmbeddingProvider:
    async def test_empty_input_returns_no_vectors(self):
        assert await EmbeddingProvider()._embed_batches(
            [], api_key="k", model="text-embedding-v3", base_url="https://x", settings=get_settings()
        ) == []

    async def test_blank_input_is_rejected_before_request(self):
        with pytest.raises(ValueError, match="is empty"):
            await EmbeddingProvider()._embed_batches(
                ["ok", "   "], api_key="k", model="text-embedding-v3", base_url="https://x", settings=get_settings()
            )

    async def test_too_long_input_is_rejected(self):
        settings = get_settings().model_copy(update={"embedding_max_input_chars": 5})
        with pytest.raises(ValueError, match="exceeds"):
            await EmbeddingProvider()._embed_batches(
                ["x" * 6], api_key="k", model="m", base_url="https://x", settings=settings
            )

    async def test_batches_are_ordered_by_provider_index(self, monkeypatch):
        """服务端返回顺序打乱时，按 index 还原，向量不能张冠李戴。"""
        settings = get_settings().model_copy(update={"embedding_dimensions": 2, "embedding_batch_size": 10})
        requests: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            requests.append(body)
            data = [
                {"index": index, "embedding": [float(index), 1.0]}
                for index in reversed(range(len(body["input"])))
            ]
            return httpx.Response(200, json={"data": data})

        _install_mock_transport(monkeypatch, embedding_module, handler)
        vectors = await EmbeddingProvider()._embed_batches(
            ["a", "b", "c"], api_key="k", model="text-embedding-v3", base_url="https://x", settings=settings
        )

        assert vectors == [[0.0, 1.0], [1.0, 1.0], [2.0, 1.0]]
        assert requests[0]["input"] == ["a", "b", "c"]
        assert requests[0]["model"] == "text-embedding-v3"

    async def test_retries_transient_failures_then_succeeds(self, monkeypatch):
        settings = get_settings().model_copy(
            update={
                "embedding_dimensions": 1,
                "embedding_max_retries": 2,
                "embedding_retry_base_delay_seconds": 0.0,
                "embedding_retry_max_delay_seconds": 0.0,
            }
        )
        attempts = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["count"] += 1
            if attempts["count"] == 1:
                return httpx.Response(503, json={"error": {"message": "busy"}})
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

        _install_mock_transport(monkeypatch, embedding_module, handler)
        vectors = await EmbeddingProvider()._embed_batches(
            ["a"], api_key="k", model="m", base_url="https://x", settings=settings
        )
        assert vectors == [[1.0]]
        assert attempts["count"] == 2

    async def test_client_errors_are_not_retried(self, monkeypatch):
        settings = get_settings().model_copy(update={"embedding_dimensions": 1, "embedding_max_retries": 3})
        attempts = {"count": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            attempts["count"] += 1
            return httpx.Response(400, json={"error": {"message": "bad input"}})

        _install_mock_transport(monkeypatch, embedding_module, handler)
        with pytest.raises(httpx.HTTPStatusError):
            await EmbeddingProvider()._embed_batches(
                ["a"], api_key="k", model="m", base_url="https://x", settings=settings
            )
        assert attempts["count"] == 1

    async def test_user_provider_without_config_raises(self, session):
        """未配置凭证时不能回退到任何项目级默认密钥。"""
        import uuid

        provider = UserEmbeddingProvider(session, uuid.uuid4())
        with pytest.raises(RuntimeError, match="not configured"):
            await provider.embed_documents(["a"])


def _chat_response(message: dict, usage: dict | None = None) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": message}], "usage": usage or {}})


class TestOpenAICompatibleProvider:
    @pytest.fixture(autouse=True)
    def _allow_local(self, monkeypatch):
        # 这些用例只测协议解析，不做真实 DNS/私网校验。
        monkeypatch.setenv("CODEATLAS_ALLOW_LOCAL_PROVIDER_URLS", "1")

    async def test_complete_normalizes_text_parts(self, monkeypatch):
        """content 为分段数组时拼成单个字符串，角色强制为 assistant。"""
        def handler(request: httpx.Request) -> httpx.Response:
            assert request.url.path.endswith("/chat/completions")
            return _chat_response(
                {"role": "assistant", "content": [{"type": "text", "text": "你"}, {"type": "text", "text": "好"}]}
            )

        _install_mock_transport(monkeypatch, oc_module, handler)
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")
        turn = await provider.complete([{"role": "user", "content": "hi"}], "m")

        assert turn.message["content"] == "你好"
        assert turn.message["role"] == "assistant"

    async def test_complete_rejects_empty_message(self, monkeypatch):
        """既无正文又无工具调用时视为协议错误。"""
        _install_mock_transport(monkeypatch, oc_module, lambda request: _chat_response({"role": "assistant", "content": "  "}))
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        with pytest.raises(ValueError, match="MODEL_TOOL_PROTOCOL_ERROR"):
            await provider.complete([{"role": "user", "content": "hi"}], "m")

    async def test_complete_rejects_non_assistant_role(self, monkeypatch):
        _install_mock_transport(monkeypatch, oc_module, lambda request: _chat_response({"role": "user", "content": "hi"}))
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        with pytest.raises(ValueError, match="MODEL_TOOL_PROTOCOL_ERROR"):
            await provider.complete([{"role": "user", "content": "hi"}], "m")

    async def test_complete_rejects_duplicate_tool_call_ids(self, monkeypatch):
        """重复的 tool_call id 会让工具结果串线，必须拒绝。"""
        message = {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "same", "type": "function", "function": {"name": "f", "arguments": "{}"}},
                {"id": "same", "type": "function", "function": {"name": "f", "arguments": "{}"}},
            ],
        }
        _install_mock_transport(monkeypatch, oc_module, lambda request: _chat_response(message))
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        with pytest.raises(ValueError, match="MODEL_TOOL_PROTOCOL_ERROR"):
            await provider.complete([{"role": "user", "content": "hi"}], "m")

    async def test_list_models_skips_entries_without_id(self, monkeypatch):
        _install_mock_transport(
            monkeypatch,
            oc_module,
            lambda request: httpx.Response(200, json={"data": [{"id": "a"}, {"id": ""}, {"no": "id"}]}),
        )
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        models = await provider.list_models()
        assert [model.name for model in models] == ["a"]

    async def test_test_model_marks_full_capabilities(self, monkeypatch):
        """基础对话 + 工具探针都通过时，capabilities 全部 verified。"""
        calls = {"index": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["index"] += 1
            body = json.loads(request.content)
            if body.get("tools"):
                return _chat_response(
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {"id": "call-1", "type": "function", "function": {"name": "codeatlas_probe", "arguments": "{}"}}
                        ],
                    }
                )
            return _chat_response({"role": "assistant", "content": "OK"})

        _install_mock_transport(monkeypatch, oc_module, handler)
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        result = await provider.test_model("m")
        assert result.ok is True
        assert result.status == "verified"
        assert result.capabilities == {
            "chat": "verified",
            "tool_calling": "verified",
            "tool_result": "verified",
        }

    async def test_test_model_reports_auth_failure(self, monkeypatch):
        _install_mock_transport(monkeypatch, oc_module, lambda request: httpx.Response(401, json={"error": "nope"}))
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        result = await provider.test_model("m")
        assert result.ok is False
        assert result.status == "failed"
        assert "HTTP 401" in (result.error or "")

    async def test_test_model_reports_transient_server_error(self, monkeypatch):
        _install_mock_transport(monkeypatch, oc_module, lambda request: httpx.Response(503, json={}))
        provider = OpenAICompatibleChatProvider("http://127.0.0.1:9000/v1", "k")

        result = await provider.test_model("m")
        assert result.ok is False
        assert result.status == "incomplete"


class TestRerankerProvider:
    async def test_empty_documents_short_circuits(self):
        provider = reranker_module.RerankerProvider("http://127.0.0.1:9000/v1", "k", "m")
        assert await provider.rerank("q", []) == []

    async def test_parses_scores_and_indexes(self, monkeypatch):
        monkeypatch.setenv("CODEATLAS_ALLOW_LOCAL_PROVIDER_URLS", "1")
        _install_mock_transport(
            monkeypatch,
            reranker_module,
            lambda request: httpx.Response(
                200, json={"results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "score": 0.1}]}
            ),
        )
        provider = reranker_module.RerankerProvider("http://127.0.0.1:9000/v1", "k", "m")

        assert await provider.rerank("q", ["a", "b"]) == [(1, 0.9), (0, 0.1)]
