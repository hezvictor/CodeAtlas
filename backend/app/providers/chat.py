from __future__ import annotations

import asyncio
from typing import Protocol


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
