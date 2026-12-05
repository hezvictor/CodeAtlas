"""Thin async client for the go-judge REST API.

The worker is the only process that talks to the sandbox. It never executes
user code itself; all compile/run calls are HTTP requests to go-judge.
"""

from __future__ import annotations

from typing import Any

import httpx

from ..config import get_settings

ENV = [
    "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME=/w",
    "LANG=C.UTF-8",
    "PYTHONIOENCODING=utf-8",
    "PYTHONDONTWRITEBYTECODE=1",
    "TMPDIR=/tmp",
]


class SandboxError(RuntimeError):
    """The sandbox could not be reached or returned an invalid response."""


class SandboxClient:
    def __init__(self, base_url: str | None = None, token: str | None = None):
        settings = get_settings()
        self.base_url = (base_url or settings.judge_sandbox_url).rstrip("/")
        self.token = token if token is not None else settings.judge_sandbox_token
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=httpx.Timeout(connect=5.0, read=120.0, write=30.0, pool=5.0),
        )

    async def close(self) -> None:
        await self.client.aclose()

    async def version(self) -> dict[str, Any]:
        response = await self.client.get("/version")
        response.raise_for_status()
        return response.json()

    async def run(self, cmd: dict[str, Any]) -> dict[str, Any]:
        try:
            response = await self.client.post("/run", json={"cmd": [cmd]})
            response.raise_for_status()
            payload = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise SandboxError(f"sandbox request failed: {error}") from error
        if not isinstance(payload, list) or not payload:
            raise SandboxError("sandbox returned an empty result")
        result = payload[0]
        if not isinstance(result, dict):
            raise SandboxError("sandbox returned an invalid result")
        return result

    async def fetch_file(self, file_id: str) -> bytes:
        try:
            response = await self.client.get(f"/file/{file_id}")
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise SandboxError(f"failed to fetch sandbox file: {error}") from error
        return response.content

    async def delete_file(self, file_id: str) -> None:
        try:
            await self.client.delete(f"/file/{file_id}")
        except httpx.HTTPError:
            # Cache cleanup is best effort; a stale file is removed by go-judge's
            # file-timeout setting.
            return
