"""Real model-availability probes.

The connectivity probe (``GET /models``) only proves that the base URL and API
key work. It cannot detect a model that is listed but not activated, lacks
permission, or is unavailable. This module sends the smallest possible real
request per model kind so the settings page can verify usability before a card
is enabled.
"""

from __future__ import annotations

import httpx

from ..providers.openai_compatible import OpenAICompatibleChatProvider
from ..providers.reranker import RerankerProvider
from ..providers.url_validation import pin_provider_base_url


def _provider_detail(error: httpx.HTTPStatusError) -> str:
    try:
        payload = error.response.json()
        message = payload.get("message") or (payload.get("error") or {}).get("message") or ""
        return " ".join(str(message).split())[:200]
    except Exception:
        return ""


async def _probe_embedding(base_url: str, api_key: str, model: str) -> None:
    pinned, host, extensions = pin_provider_base_url(base_url)
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), trust_env=False) as client:
        response = await client.post(
            f"{pinned}/embeddings",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", **host},
            extensions=extensions,
            json={"model": model, "input": ["ping"]},
        )
        response.raise_for_status()
        data = response.json().get("data") or []
        embedding = data[0].get("embedding") if data else None
        if not isinstance(embedding, list) or not embedding:
            raise ValueError("embedding endpoint returned no vector")


async def _probe_reranker(base_url: str, api_key: str, model: str) -> None:
    rows = await RerankerProvider(base_url, api_key, model).rerank("ping", ["alpha", "beta"])
    if not rows:
        raise ValueError("reranker returned no results")


async def _probe_chat_usability(base_url: str, api_key: str, model_name: str) -> tuple[str, str | None]:
    try:
        await OpenAICompatibleChatProvider(base_url, api_key).probe_chat(model_name)
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        detail = _provider_detail(error)
        if status in {401, 403}:
            return "failed", "API Key 无效或无权调用该模型"
        if status == 404:
            return "failed", "模型或接口不存在，请检查模型名称"
        if status == 429:
            return "failed", "模型服务限流，请稍后重试"
        if status >= 500:
            return "failed", f"模型服务暂时不可用（HTTP {status}）"
        return "failed", f"模型调用失败（HTTP {status}）" + (f"：{detail}" if detail else "")
    except (httpx.HTTPError, TimeoutError, ConnectionError):
        return "failed", "调用模型超时或网络异常，请重试"
    except ValueError as error:
        return "failed", str(error)[:200] or "模型返回内容不合法"
    except Exception:
        return "failed", "模型可用性验证失败"
    return "verified", None


async def probe_model(kind: str, base_url: str, api_key: str, model_name: str) -> tuple[str, str | None]:
    """Return ``("verified", None)`` or ``("failed", reason)`` for a real call.

    Kept as the plain usability probe used by older callers/tests. The settings
    page uses :func:`probe_model_capabilities` so tool support is measured in a
    second, independent round-trip.
    """
    try:
        if kind == "chat":
            return await _probe_chat_usability(base_url, api_key, model_name)
        if kind == "embedding":
            await _probe_embedding(base_url, api_key, model_name)
        elif kind == "reranker":
            await _probe_reranker(base_url, api_key, model_name)
        else:
            raise ValueError("unknown model kind")
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        detail = _provider_detail(error)
        if status in {401, 403}:
            return "failed", "API Key 无效或无权调用该模型"
        if status == 404:
            return "failed", "模型或接口不存在，请检查模型名称"
        if status == 429:
            return "failed", "模型服务限流，请稍后重试"
        if status >= 500:
            return "failed", f"模型服务暂时不可用（HTTP {status}）"
        return "failed", f"模型调用失败（HTTP {status}）" + (f"：{detail}" if detail else "")
    except (httpx.HTTPError, TimeoutError, ConnectionError):
        return "failed", "调用模型超时或网络异常，请重试"
    except ValueError as error:
        return "failed", str(error)[:200] or "模型返回内容不合法"
    except Exception:
        return "failed", "模型可用性验证失败"
    return "verified", None


async def probe_model_capabilities(
    kind: str, base_url: str, api_key: str, model_name: str
) -> tuple[str, str | None, str, str | None]:
    """Return ``(usability_status, usability_error, tool_capability, tool_error)``.

    Tool probing never downgrades a model that is usable for plain chat: a
    chat-only model remains enabled but is labelled and never receives tools.
    """
    usability, usability_error = await probe_model(kind, base_url, api_key, model_name)
    if kind != "chat" or usability != "verified":
        return usability, usability_error, "unknown", None
    try:
        capability, tool_error = await OpenAICompatibleChatProvider(base_url, api_key).probe_tools(model_name)
    except Exception:
        capability, tool_error = "unknown", "工具能力探测失败，请重试"
    return usability, usability_error, capability, tool_error
