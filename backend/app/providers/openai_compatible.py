from __future__ import annotations

import asyncio

import httpx

from .url_validation import pin_provider_base_url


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
        """Send one tiny completion to prove the model is actually callable.

        Unlike ``list_models`` this catches "listed but not activated" models.
        """
        body = {"model": model, "messages": [{"role": "user", "content": "ping"}], "stream": False, "max_tokens": 16}
        base_url, host, extensions = pin_provider_base_url(self.base_url)
        async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=10), trust_env=False) as client:
            response = await client.post(f"{base_url}/chat/completions", headers={**self.headers, **host},
                                         extensions=extensions, json=body)
            response.raise_for_status()
            if not response.json().get("choices"):
                raise ValueError("provider returned no choices")

    async def complete(self, messages: list[dict], model: str, *, stop_event: asyncio.Event | None = None,
                       max_tokens: int = 4096) -> str:
        body = {"model": model, "messages": messages, "stream": False, "max_tokens": max_tokens}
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
                content = message.get("content")
                if isinstance(content, list):
                    if any(not isinstance(part, dict) or not isinstance(part.get("text"), str) for part in content):
                        raise ValueError("provider returned invalid message content")
                    content = "".join(part["text"] for part in content)
                if not isinstance(content, str) or not content.strip():
                    raise ValueError("provider returned empty message content")
                return content
            finally:
                for task in (request, stopped):
                    if task and not task.done():
                        task.cancel()
                await asyncio.gather(*(t for t in (request, stopped) if t), return_exceptions=True)
