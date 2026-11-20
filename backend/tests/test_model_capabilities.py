import json

import httpx
import pytest

from app.providers.openai_compatible import OpenAICompatibleChatProvider


def install_transport(monkeypatch, handler):
    client_type = httpx.AsyncClient
    monkeypatch.setattr("app.providers.url_validation.socket.getaddrinfo",
                        lambda *_args, **_kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))])
    monkeypatch.setattr(
        "app.providers.openai_compatible.httpx.AsyncClient",
        lambda **kwargs: client_type(transport=httpx.MockTransport(handler), **kwargs),
    )


@pytest.mark.asyncio
async def test_chat_and_tool_probe_verify_full_capabilities(monkeypatch):
    requests = []

    def handle(request):
        body = json.loads(request.content)
        requests.append(body)
        if "tools" in body:
            return httpx.Response(200, json={"choices": [{"message": {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "probe-1", "type": "function",
                                "function": {"name": "codeatlas_probe", "arguments": "{}"}}],
            }}]})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OK"}}]})

    install_transport(monkeypatch, handle)
    result = await OpenAICompatibleChatProvider("https://example.test/v1", "secret").test_model("model")

    assert result.ok is True
    assert result.status == "verified"
    assert result.capabilities == {"chat": "verified", "tool_calling": "verified", "tool_result": "verified"}
    assert len(requests) == 3
    assert "tools" not in requests[0]
    assert requests[1]["tools"][0]["function"]["name"] == "codeatlas_probe"
    assert requests[2]["messages"][-1]["role"] == "tool"
    assert requests[2]["messages"][-1]["tool_call_id"] == "probe-1"


@pytest.mark.asyncio
async def test_model_that_ignores_the_probe_stays_chat_only(monkeypatch):
    def handle(request):
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OK"}}]})

    install_transport(monkeypatch, handle)
    result = await OpenAICompatibleChatProvider("https://example.test/v1", "secret").test_model("model")

    assert result.ok is True
    assert result.status == "verified"
    assert result.capabilities == {"chat": "verified", "tool_calling": "failed", "tool_result": "unknown"}


@pytest.mark.asyncio
async def test_tool_result_failure_keeps_chat_admitted(monkeypatch):
    def handle(request):
        body = json.loads(request.content)
        if any(message.get("role") == "tool" for message in body["messages"]):
            return httpx.Response(500, json={"error": {"message": "server error"}})
        if "tools" in body:
            return httpx.Response(200, json={"choices": [{"message": {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "probe-1", "type": "function",
                                "function": {"name": "codeatlas_probe", "arguments": "{}"}}],
            }}]})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OK"}}]})

    install_transport(monkeypatch, handle)
    result = await OpenAICompatibleChatProvider("https://example.test/v1", "secret").test_model("model")

    assert result.ok is True
    assert result.status == "verified"
    assert result.capabilities == {"chat": "verified", "tool_calling": "verified", "tool_result": "unknown"}


@pytest.mark.asyncio
async def test_tool_probe_rate_limit_is_unknown_not_unsupported(monkeypatch):
    def handle(request):
        if "tools" in json.loads(request.content):
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "OK"}}]})

    install_transport(monkeypatch, handle)
    result = await OpenAICompatibleChatProvider("https://example.test/v1", "secret").test_model("model")

    assert result.ok is True
    assert result.capabilities == {"chat": "verified", "tool_calling": "unknown", "tool_result": "unknown"}


@pytest.mark.asyncio
async def test_empty_chat_response_fails_connection_verification(monkeypatch):
    install_transport(monkeypatch, lambda request: httpx.Response(
        200, json={"choices": [{"message": {"role": "assistant", "content": ""}}]},
    ))
    result = await OpenAICompatibleChatProvider("https://example.test/v1", "secret").test_model("model")
    assert result.ok is False
    assert result.status == "failed"
    assert result.capabilities == {"chat": "failed"}


@pytest.mark.asyncio
async def test_rate_limit_is_incomplete_not_unsupported(monkeypatch):
    install_transport(monkeypatch, lambda request: httpx.Response(
        429, json={"error": {"message": "rate limited", "code": "rate_limit"}},
    ))
    result = await OpenAICompatibleChatProvider("https://example.test/v1", "secret").test_model("model")
    assert result.ok is False
    assert result.status == "incomplete"
    assert result.capabilities == {"chat": "unknown"}


@pytest.mark.asyncio
async def test_invalid_credentials_fail_connection_verification(monkeypatch):
    install_transport(monkeypatch, lambda request: httpx.Response(
        401, json={"error": {"message": "invalid key"}},
    ))
    result = await OpenAICompatibleChatProvider("https://example.test/v1", "secret").test_model("model")
    assert result.ok is False
    assert result.status == "failed"
    assert result.capabilities == {"chat": "failed"}


@pytest.mark.asyncio
async def test_provider_without_tools_can_pass_connection_verification(monkeypatch):
    def handle(request):
        if json.loads(request.content).get("tools"):
            return httpx.Response(400, json={"error": {
                "code": "unsupported_parameter", "param": "tools", "message": "tools are unsupported",
            }})
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    install_transport(monkeypatch, handle)
    result = await OpenAICompatibleChatProvider("https://example.test/v1", "secret").test_model("model")
    assert result.ok is True
    assert result.status == "verified"
    assert result.capabilities == {"chat": "verified", "tool_calling": "unsupported", "tool_result": "unknown"}


@pytest.mark.asyncio
@pytest.mark.parametrize("message", [
    {"role": "tool", "content": "wrong role"},
    {"role": "assistant", "content": None},
    {"role": "assistant", "content": {"text": "invalid content"}},
    {"role": "assistant", "tool_calls": {"id": "not a list"}},
    {"role": "assistant", "tool_calls": [{"id": "c", "type": "function", "function": {"name": "search_knowledge", "arguments": {"query": "q"}}}]},
])
async def test_malformed_native_protocol_is_rejected_before_next_model_turn(monkeypatch, message):
    install_transport(monkeypatch, lambda request: httpx.Response(200, json={"choices": [{"message": message}]}))
    with pytest.raises(ValueError):
        await OpenAICompatibleChatProvider("https://example.test/v1", "secret").complete([], "model")
