"""Sandbox client tests using httpx.MockTransport."""

import httpx
import pytest

from app.judge.sandbox import SandboxClient, SandboxError


def make_client(handler) -> SandboxClient:
    client = SandboxClient(base_url="http://sandbox", token="token")
    client.client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://sandbox",
        headers={"Authorization": "Bearer token"},
    )
    return client


async def test_version_run_fetch_and_delete():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/version":
            return httpx.Response(200, json={"buildVersion": "v1.0"})
        if request.url.path == "/run":
            return httpx.Response(200, json=[{"status": "Accepted", "time": 1}])
        if request.url.path == "/file/abc":
            if request.method == "DELETE":
                return httpx.Response(200)
            return httpx.Response(200, content=b"data")
        return httpx.Response(404)

    client = make_client(handler)
    assert (await client.version())["buildVersion"] == "v1.0"
    assert (await client.run({"args": ["true"]}))["status"] == "Accepted"
    assert await client.fetch_file("abc") == b"data"
    await client.delete_file("abc")
    await client.close()
    assert ("POST", "/run") in calls


async def test_run_rejects_empty_and_invalid_results():
    def empty(_request):
        return httpx.Response(200, json=[])

    client = make_client(empty)
    with pytest.raises(SandboxError, match="empty"):
        await client.run({"args": ["true"]})
    await client.close()

    def invalid(_request):
        return httpx.Response(200, json={"not": "a list"})

    client = make_client(invalid)
    with pytest.raises(SandboxError):
        await client.run({"args": ["true"]})
    await client.close()


async def test_http_errors_become_sandbox_errors():
    def handler(_request):
        return httpx.Response(500, text="boom")

    client = make_client(handler)
    with pytest.raises(SandboxError, match="sandbox request failed"):
        await client.run({"args": ["true"]})
    with pytest.raises(SandboxError, match="fetch"):
        await client.fetch_file("abc")
    await client.delete_file("abc")  # cleanup is best effort
    await client.close()
