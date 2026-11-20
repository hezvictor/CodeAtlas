"""Fixed-window rate limiting for the authentication endpoints."""

import logging

from fastapi import HTTPException, Request

from .config import get_settings

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 60


def client_ip(request: Request) -> str:
    # Only the transport peer is trusted: X-Forwarded-For is caller-controlled unless a
    # reverse proxy overwrites it, so honouring it here would let anyone bypass the limit.
    return request.client.host if request.client else "unknown"


async def enforce_rate_limit(request: Request, scope: str) -> None:
    settings = get_settings()
    if not settings.rate_limit_enabled or settings.auth_rate_limit_per_minute <= 0:
        return
    try:
        redis = request.app.state.runtime.queue
        key = f"codeatlas:ratelimit:{scope}:{client_ip(request)}"
        count = await redis.incr(key)
        if count == 1:
            await redis.expire(key, WINDOW_SECONDS)
        if count > settings.auth_rate_limit_per_minute:
            raise HTTPException(429, {"code": "RATE_LIMITED", "message": "请求过于频繁，请稍后重试"})
    except HTTPException:
        raise
    except Exception:
        # Rate limiting must never make authentication unavailable.
        logger.warning("rate limit check unavailable", extra={"scope": scope})
