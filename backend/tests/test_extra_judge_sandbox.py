"""补充 ``app/judge/sandbox.py`` 的异常与鉴权分支测试。"""

import httpx
import pytest

from app.judge.sandbox import SandboxClient, SandboxError


def make_client(handler, token: str = "token") -> SandboxClient:
    client = SandboxClient(base_url="http://sandbox", token=token)
    client.client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://sandbox",
        headers={"Authorization": f"Bearer {token}"} if token else {},
    )
    return client


async def test_run_rejects_non_dict_result():
    """go-judge 返回数组但元素不是对象时视为协议错误。"""

    def handler(_request):
        return httpx.Response(200, json=[1])

    client = make_client(handler)
    try:
        with pytest.raises(SandboxError, match="invalid result"):
            await client.run({"args": ["true"]})
    finally:
        await client.close()


async def test_delete_file_swallows_transport_errors():
    """删除缓存文件是 best effort：连接错误不能向上抛出。"""

    def handler(request: httpx.Request):
        raise httpx.ConnectError("sandbox offline", request=request)

    client = make_client(handler)
    try:
        assert await client.delete_file("abc") is None
    finally:
        await client.close()


async def test_empty_token_sends_no_authorization_header():
    """未配置 token 时不发送 Authorization 头。"""
    client = SandboxClient(base_url="http://sandbox", token="")
    try:
        assert "authorization" not in {key.lower() for key in client.client.headers}
        assert client.base_url == "http://sandbox"
    finally:
        await client.close()


async def test_configured_token_sends_bearer_header():
    """配置 token 时使用 Bearer 鉴权，并去掉 URL 末尾斜杠。"""
    client = SandboxClient(base_url="http://sandbox/", token="secret")
    try:
        assert client.base_url == "http://sandbox"
        assert client.client.headers["authorization"] == "Bearer secret"
    finally:
        await client.close()
