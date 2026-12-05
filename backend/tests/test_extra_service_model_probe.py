"""model_probe 单元测试：所有外部 HTTP 调用都用替身，绝不发起真实网络请求。"""

import json

import httpx
import pytest

from app.services import model_probe

pytestmark = pytest.mark.integration

PROVIDER_URL = "https://api.example.com/v1"


def _request() -> httpx.Request:
    return httpx.Request("POST", f"{PROVIDER_URL}/chat/completions")


def _http_error(status: int, payload=None, *, raw: bytes | None = None) -> httpx.HTTPStatusError:
    request = _request()
    if raw is not None:
        response = httpx.Response(status, request=request, content=raw)
    else:
        response = httpx.Response(status, request=request, json=payload or {})
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


class _FakeClient:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.calls: list[tuple[str, dict]] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        return self.response


def _patch_client(monkeypatch, *, response=None, error=None) -> _FakeClient:
    client = _FakeClient(response, error)
    monkeypatch.setattr(model_probe.httpx, "AsyncClient", lambda *args, **kwargs: client)
    monkeypatch.setattr(
        model_probe,
        "pin_provider_base_url",
        lambda value: (
            f"{PROVIDER_URL}",
            {"Host": "api.example.com"},
            {"sni_hostname": "api.example.com"},
        ),
    )
    return client


class TestProviderDetail:
    def test_reads_top_level_message(self):
        error = _http_error(400, {"message": "  bad   key "})
        assert model_probe._provider_detail(error) == "bad key"

    def test_reads_nested_error_message(self):
        error = _http_error(403, {"error": {"message": "denied"}})
        assert model_probe._provider_detail(error) == "denied"

    def test_returns_empty_when_payload_has_no_message(self):
        assert model_probe._provider_detail(_http_error(400, {})) == ""

    def test_returns_empty_when_body_is_not_json(self):
        error = _http_error(502, raw=b"<html>bad gateway</html>")
        assert model_probe._provider_detail(error) == ""


class TestProbeEmbedding:
    async def test_embedding_success_posts_minimal_payload(self, monkeypatch):
        response = httpx.Response(
            200, request=_request(), json={"data": [{"embedding": [0.1, 0.2]}]}
        )
        client = _patch_client(monkeypatch, response=response)

        await model_probe._probe_embedding(PROVIDER_URL, "sk-test", "embed-1")

        assert len(client.calls) == 1
        url, kwargs = client.calls[0]
        assert url.endswith("/embeddings")
        assert kwargs["json"] == {"model": "embed-1", "input": ["ping"]}
        assert kwargs["headers"]["Authorization"] == "Bearer sk-test"
        assert kwargs["extensions"] == {"sni_hostname": "api.example.com"}

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"data": []},
            {"data": [{"embedding": []}]},
            {"data": [{"embedding": "not-a-list"}]},
        ],
    )
    async def test_embedding_without_vector_is_rejected(self, monkeypatch, payload):
        response = httpx.Response(200, request=_request(), json=payload)
        _patch_client(monkeypatch, response=response)

        with pytest.raises(ValueError, match="no vector"):
            await model_probe._probe_embedding(PROVIDER_URL, "sk-test", "embed-1")

    async def test_embedding_http_error_is_propagated(self, monkeypatch):
        error = _http_error(401, {"message": "invalid key"})
        _patch_client(monkeypatch, error=error)

        with pytest.raises(httpx.HTTPStatusError):
            await model_probe._probe_embedding(PROVIDER_URL, "sk-test", "embed-1")


class TestProbeReranker:
    async def test_reranker_success(self, monkeypatch):
        calls = []

        class _Provider:
            def __init__(self, base_url, api_key, model):
                calls.append((base_url, api_key, model))

            async def rerank(self, query, documents):
                calls.append((query, documents))
                return [(0, 0.9)]

        monkeypatch.setattr(model_probe, "RerankerProvider", _Provider)

        await model_probe._probe_reranker(PROVIDER_URL, "sk-test", "rerank-1")

        assert calls[0] == (PROVIDER_URL, "sk-test", "rerank-1")
        assert calls[1] == ("ping", ["alpha", "beta"])

    async def test_reranker_without_results_is_rejected(self, monkeypatch):
        class _Provider:
            def __init__(self, *args, **kwargs):
                pass

            async def rerank(self, query, documents):
                return []

        monkeypatch.setattr(model_probe, "RerankerProvider", _Provider)

        with pytest.raises(ValueError, match="no results"):
            await model_probe._probe_reranker(PROVIDER_URL, "sk-test", "rerank-1")


class TestProbeModel:
    async def test_chat_success_is_verified(self, monkeypatch):
        probed: list[str] = []

        class _Provider:
            def __init__(self, base_url, api_key):
                probed.append((base_url, api_key))

            async def probe_chat(self, model):
                probed.append(model)

        monkeypatch.setattr(model_probe, "OpenAICompatibleChatProvider", _Provider)

        assert await model_probe.probe_model(
            "chat", PROVIDER_URL, "sk-test", "chat-1"
        ) == ("verified", None)
        assert "chat-1" in probed

    @pytest.mark.parametrize("kind", ["embedding", "reranker"])
    async def test_other_kinds_success_is_verified(self, monkeypatch, kind):
        async def _ok(*args, **kwargs):
            return None

        monkeypatch.setattr(model_probe, "_probe_embedding", _ok)
        monkeypatch.setattr(model_probe, "_probe_reranker", _ok)

        assert await model_probe.probe_model(
            kind, PROVIDER_URL, "sk-test", "model-1"
        ) == ("verified", None)

    async def test_unknown_kind_fails(self):
        assert await model_probe.probe_model(
            "image", PROVIDER_URL, "sk-test", "model-1"
        ) == ("failed", "unknown model kind")

    @pytest.mark.parametrize(
        ("status", "payload", "expected"),
        [
            (401, {"message": "bad key"}, "API Key 无效或无权调用该模型"),
            (403, {}, "API Key 无效或无权调用该模型"),
            (404, {}, "模型或接口不存在，请检查模型名称"),
            (429, {}, "模型服务限流，请稍后重试"),
            (500, {}, "模型服务暂时不可用（HTTP 500）"),
            (503, {}, "模型服务暂时不可用（HTTP 503）"),
            (400, {"message": "boom"}, "模型调用失败（HTTP 400）：boom"),
            (418, {}, "模型调用失败（HTTP 418）"),
        ],
    )
    async def test_http_status_mapping(self, monkeypatch, status, payload, expected):
        error = _http_error(status, payload)

        class _Provider:
            def __init__(self, *args, **kwargs):
                pass

            async def probe_chat(self, model):
                raise error

        monkeypatch.setattr(model_probe, "OpenAICompatibleChatProvider", _Provider)

        assert await model_probe.probe_model(
            "chat", PROVIDER_URL, "sk-test", "chat-1"
        ) == ("failed", expected)

    @pytest.mark.parametrize(
        "error",
        [
            httpx.ConnectError("boom"),
            TimeoutError("timed out"),
            ConnectionError("reset"),
        ],
    )
    async def test_network_errors_share_one_message(self, monkeypatch, error):
        class _Provider:
            def __init__(self, *args, **kwargs):
                pass

            async def probe_chat(self, model):
                raise error

        monkeypatch.setattr(model_probe, "OpenAICompatibleChatProvider", _Provider)

        assert await model_probe.probe_model(
            "chat", PROVIDER_URL, "sk-test", "chat-1"
        ) == ("failed", "调用模型超时或网络异常，请重试")

    @pytest.mark.parametrize(
        ("message", "expected"),
        [("bad payload", "bad payload"), ("", "模型返回内容不合法")],
    )
    async def test_value_errors_are_surfaced(self, monkeypatch, message, expected):
        class _Provider:
            def __init__(self, *args, **kwargs):
                pass

            async def probe_chat(self, model):
                raise ValueError(message)

        monkeypatch.setattr(model_probe, "OpenAICompatibleChatProvider", _Provider)

        assert await model_probe.probe_model(
            "chat", PROVIDER_URL, "sk-test", "chat-1"
        ) == ("failed", expected)

    async def test_unexpected_exception_has_generic_message(self, monkeypatch):
        class _Provider:
            def __init__(self, *args, **kwargs):
                pass

            async def probe_chat(self, model):
                raise RuntimeError("unexpected")

        monkeypatch.setattr(model_probe, "OpenAICompatibleChatProvider", _Provider)

        assert await model_probe.probe_model(
            "chat", PROVIDER_URL, "sk-test", "chat-1"
        ) == ("failed", "模型可用性验证失败")


class TestProbeModelCapabilities:
    async def test_tool_capability_is_reported_separately(self, monkeypatch):
        class _Provider:
            def __init__(self, *args, **kwargs):
                pass

            async def probe_chat(self, model):
                return None

            async def probe_tools(self, model):
                return "verified", None

        monkeypatch.setattr(model_probe, "OpenAICompatibleChatProvider", _Provider)

        assert await model_probe.probe_model_capabilities(
            "chat", PROVIDER_URL, "sk-test", "chat-1"
        ) == ("verified", None, "verified", None)

    async def test_chat_only_model_is_still_usable(self, monkeypatch):
        class _Provider:
            def __init__(self, *args, **kwargs):
                pass

            async def probe_chat(self, model):
                return None

            async def probe_tools(self, model):
                return "unsupported", "模型不会调用工具"

        monkeypatch.setattr(model_probe, "OpenAICompatibleChatProvider", _Provider)

        assert await model_probe.probe_model_capabilities(
            "chat", PROVIDER_URL, "sk-test", "chat-1"
        ) == ("verified", None, "unsupported", "模型不会调用工具")

    async def test_failed_chat_does_not_probe_tools(self, monkeypatch):
        class _Provider:
            def __init__(self, *args, **kwargs):
                pass

            async def probe_chat(self, model):
                raise httpx.HTTPStatusError(
                    "bad", request=httpx.Request("POST", PROVIDER_URL),
                    response=httpx.Response(401, request=httpx.Request("POST", PROVIDER_URL)),
                )

            async def probe_tools(self, model):
                raise AssertionError("must not run")

        monkeypatch.setattr(model_probe, "OpenAICompatibleChatProvider", _Provider)

        assert await model_probe.probe_model_capabilities(
            "chat", PROVIDER_URL, "sk-test", "chat-1"
        ) == ("failed", "API Key 无效或无权调用该模型", "unknown", None)

    async def test_non_chat_kind_has_no_tool_probe(self, monkeypatch):
        async def _ok(*args, **kwargs):
            return None

        monkeypatch.setattr(model_probe, "_probe_embedding", _ok)

        assert await model_probe.probe_model_capabilities(
            "embedding", PROVIDER_URL, "sk-test", "embed-1"
        ) == ("verified", None, "unknown", None)


def test_probe_embedding_json_is_serialisable():
    """确认测试里构造的错误响应仍是合法 JSON，避免断言建立在坏数据上。"""
    assert json.loads(_http_error(400, {"message": "x"}).response.text) == {"message": "x"}
