from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True, slots=True)
class ModelTurn:
    """One assistant turn, including optional OpenAI-style tool calls."""

    message: dict
    usage: dict = field(default_factory=dict)

    @property
    def content(self) -> str:
        value = self.message.get("content")
        return value if isinstance(value, str) else ""

    @property
    def tool_calls(self) -> list[dict]:
        calls = self.message.get("tool_calls") or []
        return calls if isinstance(calls, list) else []


class ChatProvider(Protocol):
    async def list_models(self) -> list[str]: ...

    async def complete(
        self,
        messages: list[dict],
        model: str,
        *,
        stop_event: asyncio.Event | None = None,
        max_tokens: int = 4096,
    ) -> str: ...

    async def complete_turn(
        self,
        messages: list[dict],
        model: str,
        *,
        tools: list[dict] | None = None,
        stop_event: asyncio.Event | None = None,
        max_tokens: int = 4096,
    ) -> ModelTurn: ...
