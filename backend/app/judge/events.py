"""Redis fan-out for live submission updates."""

from __future__ import annotations

import json
import logging
from typing import Any
from uuid import UUID

import redis.asyncio as redis

from ..config import get_settings

logger = logging.getLogger(__name__)


def channel_for(submission_id: UUID | str) -> str:
    return f"codeatlas:judge:{submission_id}"


class JudgeEvents:
    def __init__(self):
        # The API subscribes through RuntimeResources.ephemeral, so both sides
        # must use the same (non-persistent) Redis server.
        self.client = redis.from_url(
            get_settings().ephemeral_redis_url, decode_responses=True
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def publish(self, submission_id: UUID | str, event: str, data: dict[str, Any]) -> None:
        try:
            await self.client.publish(
                channel_for(submission_id),
                json.dumps({"event": event, "data": data}, ensure_ascii=False, default=str),
            )
        except Exception:
            # The submission is still written to PostgreSQL. A dropped event only
            # means the browser falls back to polling.
            logger.warning("failed to publish judge event", exc_info=True)
