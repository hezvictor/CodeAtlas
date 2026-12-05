from __future__ import annotations

import asyncio
import json

import httpx

from .chat import ModelTurn
from .url_validation import pin_provider_base_url

# A single no-argument tool used only by the capability probe. A model that can
# call it and then answer after receiving the tool result is safe to expose to
# the real problem-bank tools.
PROBE_TOOL = [
    {
        "type": "function",
        "function": {
            "name": "codeatlas_probe",
            "description": "连接检测专用工具。收到请求时调用它并回传 ok。",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    }
]
PROBE_INSTRUCTION = "请调用 codeatlas_probe 工具，不要直接回答。"


class OpenAICompatibleChatProvider:
    def __init__(self, base_url: str, api_key: str, timeout_seconds: float = 120):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = httpx.Timeout(timeout_seconds, connect=10)

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    async def list_models(self) -> list[str]:
        base_url, host, extensions = pin_provider_base_url(self.base_url)
        async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
            response = await client.get(f"{base_url}/models", headers={**self.headers, **host}, extensions=extensions)
            response.raise_for_status()
            items = response.json().get("data") or []
        return [str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")]

    async def probe_chat(self, model: str) -> None:
        """Send one tiny completion to prove the model is actually callable."""
        body = {"model": model, "messages": [{"role": "user", "content": "ping"}], "stream": False, "max_tokens": 16}
        base_url, host, extensions = pin_provider_base_url(self.base_url)
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), trust_env=False) as client:
            response = await client.post(f"{base_url}/chat/completions", headers={**self.headers, **host},
                                         extensions=extensions, json=body)
            response.raise_for_status()
            if not response.json().get("choices"):
                raise ValueError("provider returned no choices")

    async def probe_tools(self, model: str) -> tuple[str, str | None]:
        """Prove a real tool round-trip, not just that ``tools`` is accepted.

        Returns ``(capability, error)`` where capability is one of
        ``verified``, ``unsupported``, ``failed`` or ``unknown``. A transient
        failure stays ``unknown`` so the settings page can retry later.
        """
        messages: list[dict] = [{"role": "user", "content": PROBE_INSTRUCTION}]
        try:
            turn = await self.complete_turn(messages, model, tools=PROBE_TOOL, max_tokens=256)
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status in {400, 404, 405, 422}:
                return "unsupported", "服务商或模型未开放工具调用"
            if status in {408, 429} or status >= 500:
                return "unknown", f"工具能力探测暂时不可用（HTTP {status}）"
            return "failed", f"工具能力探测失败（HTTP {status}）"
        except (httpx.HTTPError, TimeoutError, ConnectionError):
            return "unknown", "工具能力探测超时或网络异常，请重试"
        except (ValueError, KeyError, TypeError):
            return "failed", "模型未返回合法的工具调用"
        calls = turn.tool_calls
        if len(calls) != 1 or (calls[0].get("function") or {}).get("name") != "codeatlas_probe":
            return "unsupported", "模型不会调用探测工具"

        messages.extend([
            turn.message,
            {"role": "tool", "tool_call_id": calls[0]["id"], "content": json.dumps({"ok": True})},
        ])
        try:
            final = await self.complete_turn(messages, model, max_tokens=256)
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status in {408, 429} or status >= 500:
                return "unknown", f"工具结果回传探测暂时不可用（HTTP {status}）"
            return "failed", f"工具结果回传失败（HTTP {status}）"
        except (httpx.HTTPError, TimeoutError, ConnectionError):
            return "unknown", "工具结果回传探测超时，请重试"
        except (ValueError, KeyError, TypeError):
            return "failed", "模型未能在工具结果后给出回答"
        if not final.content.strip():
            return "failed", "模型未能在工具结果后给出回答"
        return "verified", None

    async def complete(self, messages: list[dict], model: str, *, stop_event: asyncio.Event | None = None,
                       max_tokens: int = 4096) -> str:
        turn = await self.complete_turn(messages, model, stop_event=stop_event, max_tokens=max_tokens)
        if turn.tool_calls or not turn.content.strip():
            raise ValueError("provider returned empty message content")
        return turn.content

    async def complete_turn(
        self,
        messages: list[dict],
        model: str,
        *,
        tools: list[dict] | None = None,
        stop_event: asyncio.Event | None = None,
        max_tokens: int = 4096,
    ) -> ModelTurn:
        body: dict = {"model": model, "messages": messages, "stream": False, "max_tokens": max_tokens}
        if tools:
            body["tools"] = tools
        base_url, host, extensions = pin_provider_base_url(self.base_url)
        async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
            request = asyncio.create_task(client.post(f"{base_url}/chat/completions", headers={**self.headers, **host},
                                                      extensions=extensions, json=body))
            stopped = asyncio.create_task(stop_event.wait()) if stop_event else None
            try:
                if stopped:
                    done, _ = await asyncio.wait({request, stopped}, return_when=asyncio.FIRST_COMPLETED)
                    if stopped in done:
                        raise asyncio.CancelledError
                response = await request
                response.raise_for_status()
                data = response.json()
                choices = data.get("choices") or []
                if not choices or not isinstance(choices[0].get("message"), dict):
                    raise ValueError("provider returned no valid message")
                message = dict(choices[0]["message"])
                if message.get("role", "assistant") != "assistant":
                    raise ValueError("provider returned an invalid assistant message")
                message["role"] = "assistant"
                content = message.get("content")
                if isinstance(content, list):
                    if any(not isinstance(part, dict) or not isinstance(part.get("text"), str) for part in content):
                        raise ValueError("provider returned invalid message content")
                    content = "".join(part["text"] for part in content)
                if content is not None and not isinstance(content, str):
                    raise ValueError("provider returned empty message content")
                message["content"] = content
                calls = message.get("tool_calls") or []
                if not isinstance(calls, list):
                    raise ValueError("provider returned invalid message content")
                identifiers: set[str] = set()
                for index, call in enumerate(calls):
                    if not isinstance(call, dict):
                        raise ValueError("provider returned invalid message content")
                    function = call.get("function")
                    identifier = call.get("id")
                    if (not isinstance(identifier, str) or not identifier or identifier in identifiers
                            or call.get("type") != "function" or not isinstance(function, dict)
                            or not isinstance(function.get("name"), str)):
                        raise ValueError("provider returned invalid message content")
                    arguments = function.get("arguments")
                    if isinstance(arguments, dict):
                        # A few compatible providers return an object instead of
                        # the OpenAI-specified JSON string; normalise it.
                        calls[index] = {**call, "function": {**function, "arguments": json.dumps(arguments, ensure_ascii=False)}}
                    elif not isinstance(arguments, str):
                        raise ValueError("provider returned invalid message content")
                    identifiers.add(identifier)
                if calls:
                    message["tool_calls"] = [
                        {
                            "id": call["id"],
                            "type": "function",
                            "function": {
                                "name": call["function"]["name"],
                                "arguments": call["function"]["arguments"],
                            },
                        }
                        for call in calls
                    ]
                if calls and not content:
                    message["content"] = None
                if not calls and not (content or "").strip():
                    raise ValueError("provider returned empty message content")
                return ModelTurn(message, data.get("usage") or {})
            finally:
                for task in (request, stopped):
                    if task and not task.done():
                        task.cancel()
                await asyncio.gather(*(t for t in (request, stopped) if t), return_exceptions=True)
