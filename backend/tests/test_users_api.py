"""用户资料 API 测试：资料读取/更新、改密与令牌失效、头像上传校验。"""

import asyncio
import base64

import boto3
import pytest
from sqlalchemy import select

from app.auth import hash_refresh_token
from app.config import get_settings
from app.models import RefreshToken, User

pytestmark = pytest.mark.integration

# 真实可解码的 1x1 PNG，用来走通“上传到 MinIO”的成功路径。
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _s3_client():
    settings = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        aws_access_key_id=settings.minio_root_user,
        aws_secret_access_key=settings.minio_root_password,
        region_name=settings.s3_region,
    )


async def test_get_me_returns_current_profile(client, user):
    """GET /users/me 应返回令牌对应用户的完整公开资料。"""
    response = await client.get("/api/v1/users/me", headers=user.headers)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(user.id)
    assert body["email"] == user.email
    assert body["nickname"] == user.nickname
    assert body["avatar_url"] is None
    assert body["created_at"]


async def test_get_me_requires_authentication(client):
    """未携带 Bearer 令牌访问 /users/me 返回 401，资料接口不对外匿名开放。"""
    response = await client.get("/api/v1/users/me")

    assert response.status_code == 401


async def test_patch_me_normalizes_nickname_and_email(client, session, user):
    """PATCH /users/me 会清理昵称首尾空白，并把邮箱统一转成小写后落库。"""
    response = await client.patch(
        "/api/v1/users/me",
        headers=user.headers,
        json={"nickname": "  新昵称  ", "email": "Changed.Address@Example.COM"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["nickname"] == "新昵称"
    assert body["email"] == "changed.address@example.com"

    stored = await session.scalar(
        select(User).where(User.id == user.id).execution_options(populate_existing=True)
    )
    assert stored.nickname == "新昵称"
    assert stored.email == "changed.address@example.com"

    # 再次读取也必须看到更新后的资料。
    refreshed = await client.get("/api/v1/users/me", headers=user.headers)
    assert refreshed.json()["nickname"] == "新昵称"
    assert refreshed.json()["email"] == "changed.address@example.com"


async def test_patch_me_rejects_duplicate_email(client, session, user, other_user):
    """把邮箱改成另一个已注册用户的邮箱返回 409，且当前用户资料保持不变。"""
    response = await client.patch(
        "/api/v1/users/me",
        headers=user.headers,
        json={"email": other_user.email.upper()},
    )

    assert response.status_code == 409
    assert response.json()["message"] == "Email already registered"

    unchanged = await client.get("/api/v1/users/me", headers=user.headers)
    assert unchanged.json()["email"] == user.email

    stored = await session.scalar(
        select(User).where(User.id == user.id).execution_options(populate_existing=True)
    )
    assert stored.email == user.email


async def test_patch_me_rejects_blank_nickname(client, user):
    """昵称只有空白字符时被 schema 拒绝为 422，而不是写入空昵称。"""
    response = await client.patch(
        "/api/v1/users/me", headers=user.headers, json={"nickname": "   "}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_patch_me_with_empty_body_returns_profile(client, user):
    """空 PATCH 不产生任何修改，并原样返回当前资料（UserUpdate 两项都可选）。"""
    response = await client.patch("/api/v1/users/me", headers=user.headers, json={})

    assert response.status_code == 200
    assert response.json()["email"] == user.email
    assert response.json()["nickname"] == user.nickname


async def test_me_is_scoped_to_token_owner(client, session, user, other_user):
    """每个令牌只能读到自己的资料；更新自己不会影响另一个用户的行。"""
    mine = await client.get("/api/v1/users/me", headers=user.headers)
    theirs = await client.get("/api/v1/users/me", headers=other_user.headers)

    assert mine.json()["id"] == str(user.id)
    assert theirs.json()["id"] == str(other_user.id)
    assert mine.json()["id"] != theirs.json()["id"]

    await client.patch(
        "/api/v1/users/me", headers=user.headers, json={"nickname": "只改自己"}
    )

    other_row = await session.scalar(
        select(User).where(User.id == other_user.id).execution_options(populate_existing=True)
    )
    assert other_row.nickname == other_user.nickname


async def test_change_password_requires_correct_current_password(client, session, user):
    """旧密码错误时改密返回 400，且原密码与旧令牌继续有效。"""
    response = await client.patch(
        "/api/v1/users/me/password",
        headers=user.headers,
        json={"current_password": "wrong-old-password", "new_password": "brand-new-secret-1"},
    )

    assert response.status_code == 400
    assert response.json()["message"] == "Current password is incorrect"

    # 原密码仍然能登录，说明改密没有落库。
    login = await client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": user.password}
    )
    assert login.status_code == 200
    assert (await client.get("/api/v1/users/me", headers=user.headers)).status_code == 200


async def test_change_password_rejects_too_short_new_password(client, user):
    """新密码不足 8 位被 schema 拒绝为 422，且不触发改密。"""
    response = await client.patch(
        "/api/v1/users/me/password",
        headers=user.headers,
        json={"current_password": user.password, "new_password": "short"},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_change_password_bumps_auth_version_and_revokes_tokens(client, session, user):
    """改密成功后 auth_version 递增：旧 access token 失效、旧 refresh token 被撤销。"""
    new_password = "brand-new-secret-1"
    response = await client.patch(
        "/api/v1/users/me/password",
        headers=user.headers,
        json={"current_password": user.password, "new_password": new_password},
    )
    assert response.status_code == 204

    # 旧 access token 因 auth_version 不匹配立即失效。
    stale = await client.get("/api/v1/users/me", headers=user.headers)
    assert stale.status_code == 401

    # 旧 refresh token 已被服务端撤销。
    replay = await client.post(
        "/api/v1/auth/refresh", json={"refresh_token": user.refresh_token}
    )
    assert replay.status_code == 401

    stored_user = await session.scalar(
        select(User).where(User.id == user.id).execution_options(populate_existing=True)
    )
    assert stored_user.auth_version == 2
    revoked = await session.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == hash_refresh_token(user.refresh_token)
        )
    )
    assert revoked is not None and revoked.revoked_at is not None

    # 旧密码不再能登录，新密码可以，并且新令牌可用。
    old_login = await client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": user.password}
    )
    assert old_login.status_code == 401

    new_login = await client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": new_password}
    )
    assert new_login.status_code == 200
    fresh_headers = {"Authorization": f"Bearer {new_login.json()['access_token']}"}
    assert (await client.get("/api/v1/users/me", headers=fresh_headers)).status_code == 200


async def test_avatar_upload_rejects_unsupported_content_type(client, user):
    """头像只接受 JPEG/PNG/WebP，GIF 在读取内容前就返回 400。"""
    response = await client.post(
        "/api/v1/users/me/avatar",
        headers=user.headers,
        files={"file": ("avatar.gif", b"GIF89a", "image/gif")},
    )

    assert response.status_code == 400
    assert response.json()["message"] == "Only JPEG, PNG, and WebP images are supported"


async def test_avatar_upload_rejects_fake_png_payload(client, user):
    """声明 image/png 但字节不是 PNG 魔数时返回 400，避免把任意文件当头像存储。"""
    response = await client.post(
        "/api/v1/users/me/avatar",
        headers=user.headers,
        files={"file": ("avatar.png", b"not-a-real-png", "image/png")},
    )

    assert response.status_code == 400
    assert response.json()["message"] == "Uploaded file is not a valid image"


async def test_avatar_upload_rejects_oversized_image(client, user):
    """超过 avatar_max_size_bytes 的头像返回 413，不会被读入完整内容。"""
    settings = get_settings()
    oversized = b"\x89PNG\r\n\x1a\n" + b"\x00" * (settings.avatar_max_size_bytes + 8)

    response = await client.post(
        "/api/v1/users/me/avatar",
        headers=user.headers,
        files={"file": ("big.png", oversized, "image/png")},
    )

    assert response.status_code == 413
    assert response.json()["message"] == "Avatar must be 2 MB or smaller"


async def test_avatar_upload_stores_object_and_public_url(client, user):
    """合法 PNG 上传成功：头像 URL 指向公共桶，MinIO 中确实存在该对象。"""
    settings = get_settings()
    response = await client.post(
        "/api/v1/users/me/avatar",
        headers=user.headers,
        files={"file": ("avatar.png", PNG_1X1, "image/png")},
    )

    assert response.status_code == 200, response.text
    avatar_url = response.json()["avatar_url"]
    bucket_marker = f"/{settings.avatar_bucket}/"
    assert avatar_url.startswith(settings.browser_s3_endpoint.rstrip("/") + bucket_marker)
    object_key = avatar_url.split(bucket_marker, 1)[1]
    assert object_key.startswith(f"avatars/{user.id}/") and object_key.endswith(".png")

    stored = await asyncio.to_thread(
        _s3_client().head_object, Bucket=settings.avatar_bucket, Key=object_key
    )
    assert stored["ContentType"] == "image/png"
    assert stored["ContentLength"] == len(PNG_1X1)

    profile = await client.get("/api/v1/users/me", headers=user.headers)
    assert profile.json()["avatar_url"] == avatar_url
