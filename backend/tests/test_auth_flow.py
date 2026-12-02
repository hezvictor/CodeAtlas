"""认证链路的端到端测试：注册、登录、刷新、登出与令牌失效。"""

import pytest
from sqlalchemy import select

from app.auth import create_access_token, hash_refresh_token
from app.models import RefreshToken, User

pytestmark = pytest.mark.integration


async def test_register_returns_tokens_and_creates_user(client, session):
    """注册成功应返回可用令牌，并把用户以规范化邮箱落库。"""
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": "New.User@Example.com", "password": "super-secret-1", "nickname": "  小艾  "},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["user"]["email"] == "new.user@example.com"
    assert body["user"]["nickname"] == "小艾"

    user = await session.scalar(select(User).where(User.email == "new.user@example.com"))
    assert user is not None
    assert user.password_hash != "super-secret-1"


async def test_register_rejects_duplicate_email(client, user):
    """同一邮箱重复注册返回 409，而不是覆盖已有账号。"""
    response = await client.post(
        "/api/v1/auth/register",
        json={"email": user.email.upper(), "password": "another-secret-1", "nickname": "重复"},
    )

    assert response.status_code == 409
    assert response.json()["message"] == "Email already registered"


@pytest.mark.parametrize(
    "payload",
    [
        {"email": "not-an-email", "password": "super-secret-1", "nickname": "x"},
        {"email": "ok@example.com", "password": "short", "nickname": "x"},
        {"email": "ok@example.com", "password": "super-secret-1", "nickname": "   "},
    ],
)
async def test_register_validates_payload(client, payload):
    """邮箱格式、密码长度与昵称空白都在 schema 层被拒绝。"""
    response = await client.post("/api/v1/auth/register", json=payload)

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_login_success_and_failure(client, user):
    """正确密码换取新令牌，错误密码统一返回 401 且不泄露用户是否存在。"""
    ok = await client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": user.password}
    )
    assert ok.status_code == 200
    assert ok.json()["access_token"]

    bad = await client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": "wrong-password"}
    )
    assert bad.status_code == 401

    unknown = await client.post(
        "/api/v1/auth/login", json={"email": "ghost@example.com", "password": "wrong-password"}
    )
    assert unknown.status_code == 401


async def test_refresh_rotates_and_revokes_old_token(client, user):
    """刷新令牌只能使用一次：旧令牌被标记撤销，重复使用返回 401。"""
    first = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": user.refresh_token}
    )
    assert first.status_code == 200
    new_token = first.json()["refresh_token"]
    assert new_token != user.refresh_token

    replay = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": user.refresh_token}
    )
    assert replay.status_code == 401

    stored = await session_refresh_record(user.refresh_token)
    assert stored is not None and stored.revoked_at is not None


async def session_refresh_record(raw_token: str) -> RefreshToken | None:
    """按哈希查刷新令牌记录（测试内部的只读查询）。"""
    from app.db import session_factory

    async with session_factory() as session:
        return await session.scalar(
            select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(raw_token))
        )


async def test_logout_bumps_auth_version_and_kills_access_token(client, user):
    """登出应撤销刷新令牌并递增 auth_version，使已签发的 access token 立即失效。"""
    assert (await client.get("/api/v1/users/me", headers=user.headers)).status_code == 200

    logout = await client.post(
        "/api/v1/auth/logout", json={"refresh_token": user.refresh_token}
    )
    assert logout.status_code == 204

    # 会话内的旧令牌与新会话的旧令牌都必须失效。
    after = await client.get("/api/v1/users/me", headers=user.headers)
    assert after.status_code == 401


async def test_protected_route_requires_valid_bearer_token(client, user):
    """缺失令牌、畸形令牌、错误签名的令牌一律 401。"""
    assert (await client.get("/api/v1/users/me")).status_code == 401

    malformed = await client.get(
        "/api/v1/users/me", headers={"Authorization": "Bearer not-a-token"}
    )
    assert malformed.status_code == 401

    import jwt

    forged = jwt.encode(
        {"sub": str(user.id), "type": "access", "auth_version": 1}, "wrong-secret", algorithm="HS256"
    )
    forged_response = await client.get(
        "/api/v1/users/me", headers={"Authorization": f"Bearer {forged}"}
    )
    assert forged_response.status_code == 401


async def test_refresh_token_type_is_not_accepted_as_access_token(client, user):
    """refresh 令牌不能直接当 access 令牌使用（type 校验）。"""
    response = await client.get(
        "/api/v1/users/me", headers={"Authorization": f"Bearer {user.refresh_token}"}
    )
    assert response.status_code == 401


async def test_access_token_for_unknown_user_is_rejected(client):
    """令牌签名正确但用户不存在时同样返回 401。"""
    import uuid

    response = await client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {create_access_token(uuid.uuid4())}"},
    )
    assert response.status_code == 401
