"""用户资料与认证路由补充测试。

覆盖头像桶初始化/旧对象清理失败、资料更新与改密的事务副作用、注册/登录/
刷新/登出的重复邮箱、过期令牌、缺失用户与 IntegrityError 分支。头像上传使用
真实 MinIO 测试桶，其余外部依赖均为替身。
"""

import base64
import io
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.datastructures import Headers, UploadFile

from app.auth import hash_refresh_token
from app.config import get_settings
from app.models import RefreshToken, User
from app.routers import auth, users
from app.schemas import (
    LoginRequest,
    LogoutRequest,
    PasswordUpdate,
    RefreshRequest,
    RegisterRequest,
    UserUpdate,
)

pytestmark = pytest.mark.integration

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #
def _request(runtime, host="127.0.0.1"):
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(runtime=runtime)),
        client=SimpleNamespace(host=host),
    )


def _png_upload(name="avatar.png"):
    return UploadFile(
        file=io.BytesIO(PNG_1X1),
        filename=name,
        headers=Headers({"content-type": "image/png"}),
    )


@pytest.fixture
def no_rate_limit(monkeypatch):
    """认证测试不关心限流；替换为无副作用的空实现。"""

    async def _noop(request, scope):
        return None

    monkeypatch.setattr(auth, "enforce_rate_limit", _noop)


class _FakeS3Client:
    """替身 boto3 S3 客户端，用于头像桶与旧对象删除分支。"""

    class exceptions:  # noqa: N801 - 模拟 boto3 的嵌套异常命名空间
        class ClientError(Exception):
            pass

    def __init__(self, *, head_error=False, policy_error=False, delete_error=False):
        self.head_error = head_error
        self.policy_error = policy_error
        self.delete_error = delete_error
        self.created = []
        self.policies = []
        self.put = []
        self.deleted = []

    def head_bucket(self, Bucket):
        if self.head_error:
            raise self.exceptions.ClientError("missing")
        return {}

    def create_bucket(self, Bucket):
        self.created.append(Bucket)
        return {}

    def put_bucket_policy(self, Bucket, Policy):
        if self.policy_error:
            raise RuntimeError("policy denied")
        self.policies.append((Bucket, Policy))
        return {}

    def put_object(self, Bucket, Key, Body, ContentType):
        self.put.append((Bucket, Key, Body, ContentType))
        return {}

    def delete_object(self, Bucket, Key):
        self.deleted.append((Bucket, Key))
        if self.delete_error:
            raise RuntimeError("cannot delete")
        return {}


# --------------------------------------------------------------------------- #
# 头像桶辅助函数
# --------------------------------------------------------------------------- #
async def test_ensure_avatar_bucket_creates_missing_bucket_and_tolerates_policy_failure():
    """桶不存在时创建；策略写入失败只告警不阻断。"""
    client = _FakeS3Client(head_error=True, policy_error=True)
    await users.ensure_avatar_bucket(client, "agent-test-avatars")
    assert client.created == ["agent-test-avatars"]
    assert client.policies == []

    existing = _FakeS3Client(head_error=False, policy_error=False)
    await users.ensure_avatar_bucket(existing, "agent-test-avatars")
    assert existing.created == []
    assert [policy[0] for policy in existing.policies] == ["agent-test-avatars"]


async def test_avatar_bucket_policy_allows_anonymous_get():
    """桶策略 JSON 只授予 s3:GetObject 匿名读。"""
    import json

    policy = json.loads(users.avatar_bucket_policy("bucket-x"))
    statement = policy["Statement"][0]
    assert statement["Effect"] == "Allow"
    assert statement["Action"] == ["s3:GetObject"]
    assert statement["Resource"] == ["arn:aws:s3:::bucket-x/*"]


# --------------------------------------------------------------------------- #
# 用户资料 / 改密
# --------------------------------------------------------------------------- #
async def test_get_user_missing_returns_404(session):
    """不存在的用户 id 返回 404。"""
    with pytest.raises(Exception) as error:
        await users.get_user(uuid.uuid4(), session)
    assert error.value.status_code == 404


async def test_me_and_avatar_validation_branches(session, user):
    """me 直接返回资料；头像魔数/类型/大小校验各自返回 400/413。"""
    profile = await users.me(uid=user.id, session=session)
    assert profile.id == user.id and profile.email == user.email

    with pytest.raises(Exception) as bad_signature:
        users.validate_avatar_bytes("image/png", b"not-a-png")
    assert bad_signature.value.status_code == 400

    with pytest.raises(Exception) as bad_type:
        await users.upload_avatar(
            file=UploadFile(
                file=io.BytesIO(b"GIF89a"),
                filename="a.gif",
                headers=Headers({"content-type": "image/gif"}),
            ),
            uid=user.id,
            session=session,
        )
    assert bad_type.value.status_code == 400
    assert "JPEG" in bad_type.value.detail

    settings = get_settings()
    oversized = b"\x89PNG\r\n\x1a\n" + b"\x00" * (settings.avatar_max_size_bytes + 4)
    with pytest.raises(Exception) as too_large:
        await users.upload_avatar(
            file=UploadFile(
                file=io.BytesIO(oversized),
                filename="big.png",
                headers=Headers({"content-type": "image/png"}),
            ),
            uid=user.id,
            session=session,
        )
    assert too_large.value.status_code == 413


async def test_update_me_partial_updates(session, user):
    """只更新昵称或只更新邮箱的分支都保留另一字段。"""
    nickname_only = await users.update_me(
        UserUpdate(nickname="只改昵称"), uid=user.id, session=session
    )
    assert nickname_only.nickname == "只改昵称"
    assert nickname_only.email == user.email

    email_only = await users.update_me(
        UserUpdate(email=f"only-{uuid.uuid4().hex[:8]}@example.com"),
        uid=user.id,
        session=session,
    )
    assert email_only.nickname == "只改昵称"
    assert email_only.email.startswith("only-")


async def test_update_me_email_nickname_and_duplicate(session, user, other_user):
    """更新邮箱会转小写，改昵称会去空白；重复邮箱返回 409 且不改动。"""
    updated = await users.update_me(
        UserUpdate(email="Mixed.Case@Example.COM", nickname="  新昵称  "),
        uid=user.id,
        session=session,
    )
    assert updated.email == "mixed.case@example.com"
    assert updated.nickname == "新昵称"

    stored = await session.get(User, user.id, populate_existing=True)
    assert stored.email == "mixed.case@example.com"

    with pytest.raises(Exception) as duplicate:
        await users.update_me(UserUpdate(email=other_user.email), uid=user.id, session=session)
    assert duplicate.value.status_code == 409
    assert duplicate.value.detail == "Email already registered"


async def test_update_password_rejects_wrong_and_revokes_tokens(session, user):
    """旧密码错误时 400；成功时递增 auth_version 并撤销全部未撤销刷新令牌。"""
    with pytest.raises(Exception) as wrong:
        await users.update_password(
            PasswordUpdate(current_password="wrong-password", new_password="new-secret-123"),
            uid=user.id,
            session=session,
        )
    assert wrong.value.status_code == 400

    raw = "raw-refresh-token-for-password-test"
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_refresh_token(raw),
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
    )
    await session.commit()

    assert (
        await users.update_password(
            PasswordUpdate(current_password=user.password, new_password="new-secret-123"),
            uid=user.id,
            session=session,
        )
        is None
    )

    session.expire_all()
    stored = await session.get(User, user.id, populate_existing=True)
    assert stored.auth_version == 2
    token = await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(raw))
        .execution_options(populate_existing=True)
    )
    assert token.revoked_at is not None


# --------------------------------------------------------------------------- #
# 头像上传
# --------------------------------------------------------------------------- #
async def test_upload_avatar_stores_object_and_returns_user(session, user):
    """直接调用头像上传：写入 MinIO 并返回带公共 URL 的用户资料。"""
    settings = get_settings()
    result = await users.upload_avatar(file=_png_upload(), uid=user.id, session=session)

    assert result.avatar_url.startswith(settings.browser_s3_endpoint.rstrip("/"))
    assert f"/{settings.avatar_bucket}/avatars/{user.id}/" in result.avatar_url
    assert result.avatar_url.endswith(".png")

    stored = await session.get(User, user.id, populate_existing=True)
    assert stored.avatar_url == result.avatar_url


async def test_upload_avatar_deletes_previous_object(session, user):
    """再次上传头像时删除旧对象，旧 URL 指向的对象不再存在。"""
    import asyncio

    import boto3

    settings = get_settings()
    client = boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        aws_access_key_id=settings.minio_root_user,
        aws_secret_access_key=settings.minio_root_password,
        region_name=settings.s3_region,
    )
    # 先上传一次建立旧对象，再上传第二次应删除第一个对象。
    first = await users.upload_avatar(file=_png_upload("first.png"), uid=user.id, session=session)
    first_url = first.avatar_url
    first_key = first_url.split(f"/{settings.avatar_bucket}/", 1)[1]

    second = await users.upload_avatar(file=_png_upload("second.png"), uid=user.id, session=session)
    assert second.avatar_url != first_url

    with pytest.raises(ClientError):
        await asyncio.to_thread(
            client.head_object, Bucket=settings.avatar_bucket, Key=first_key
        )


async def test_upload_avatar_tolerates_old_object_delete_failure(session, user, monkeypatch):
    """删除旧头像对象失败只记录告警，新头像仍然保存成功。"""
    settings = get_settings()
    fake = _FakeS3Client(delete_error=True)
    monkeypatch.setattr(users.boto3, "client", lambda *args, **kwargs: fake)

    row = await session.get(User, user.id, populate_existing=True)
    row.avatar_url = (
        f"{settings.browser_s3_endpoint.rstrip('/')}/{settings.avatar_bucket}"
        f"/avatars/{user.id}/old.png"
    )
    await session.commit()

    result = await users.upload_avatar(file=_png_upload(), uid=user.id, session=session)
    assert result.avatar_url.endswith(".png")
    assert fake.deleted
    assert fake.deleted[0][1] == f"avatars/{user.id}/old.png"
    stored = await session.get(User, user.id, populate_existing=True)
    assert stored.avatar_url == result.avatar_url


# --------------------------------------------------------------------------- #
# 认证：注册 / 登录 / 刷新 / 登出
# --------------------------------------------------------------------------- #
async def test_register_creates_user_and_issues_tokens(session, runtime, no_rate_limit):
    """注册成功创建用户、默认题库副本与刷新令牌，并返回可用访问令牌。"""
    email = f"fresh-{uuid.uuid4().hex[:10]}@example.com"
    result = await auth.register(
        RegisterRequest(email=email, password="fresh-secret-1", nickname=" 新用户 "),
        _request(runtime),
        session,
    )
    assert result.token_type == "bearer"
    assert result.user.email == email
    assert result.user.nickname == "新用户"
    assert result.access_token
    assert result.refresh_token

    stored = await session.scalar(
        select(User).where(User.email == email).execution_options(populate_existing=True)
    )
    assert stored is not None
    token = await session.scalar(
        select(RefreshToken).where(RefreshToken.user_id == stored.id)
    )
    assert token is not None and token.revoked_at is None


async def test_register_rejects_duplicate_and_maps_integrity_error(
    session, user, runtime, monkeypatch, no_rate_limit
):
    """重复邮箱 409；事务提交时的唯一约束冲突同样映射为 409。"""
    with pytest.raises(Exception) as duplicate:
        await auth.register(
            RegisterRequest(email=user.email, password="another-secret-1", nickname="重复"),
            _request(runtime),
            session,
        )
    assert duplicate.value.status_code == 409

    async def failing_commit():
        raise IntegrityError("INSERT", {}, Exception("duplicate key"))

    monkeypatch.setattr(session, "commit", failing_commit)
    with pytest.raises(Exception) as conflict:
        await auth.register(
            RegisterRequest(
                email=f"race-{uuid.uuid4().hex[:8]}@example.com",
                password="another-secret-1",
                nickname="竞态",
            ),
            _request(runtime),
            session,
        )
    assert conflict.value.status_code == 409
    monkeypatch.undo()
    assert (
        await session.scalar(
            select(User).where(User.email.like("race-%@example.com"))
        )
    ) is None


async def test_login_returns_tokens_and_rejects_bad_credentials(
    session, user, runtime, no_rate_limit
):
    """正确密码返回令牌；错误密码与不存在的邮箱都 401。"""
    ok = await auth.login(
        LoginRequest(email=user.email, password=user.password), _request(runtime), session
    )
    assert ok.token_type == "bearer"
    assert ok.user.id == user.id
    assert ok.refresh_token

    with pytest.raises(Exception) as wrong:
        await auth.login(
            LoginRequest(email=user.email, password="wrong-password"), _request(runtime), session
        )
    assert wrong.value.status_code == 401

    with pytest.raises(Exception) as unknown:
        await auth.login(
            LoginRequest(email="ghost@example.com", password="wrong-password"),
            _request(runtime),
            session,
        )
    assert unknown.value.status_code == 401


async def test_refresh_rejects_invalid_revoked_and_expired_tokens(
    session, user, runtime, no_rate_limit
):
    """不存在的、已撤销的、已过期的刷新令牌都返回 401。"""
    with pytest.raises(Exception) as unknown:
        await auth.refresh(
            RefreshRequest(refresh_token="never-issued"), _request(runtime), session
        )
    assert unknown.value.status_code == 401

    revoked_raw = "revoked-token"
    expired_raw = "expired-token"
    session.add_all(
        [
            RefreshToken(
                user_id=user.id,
                token_hash=hash_refresh_token(revoked_raw),
                expires_at=datetime.now(UTC) + timedelta(days=1),
                revoked_at=datetime.now(UTC),
            ),
            RefreshToken(
                user_id=user.id,
                token_hash=hash_refresh_token(expired_raw),
                expires_at=datetime.now(UTC) - timedelta(minutes=1),
            ),
        ]
    )
    await session.commit()

    for token in (revoked_raw, expired_raw):
        with pytest.raises(Exception) as error:
            await auth.refresh(RefreshRequest(refresh_token=token), _request(runtime), session)
        assert error.value.status_code == 401


async def test_refresh_rejects_missing_user(session, user, runtime, monkeypatch, no_rate_limit):
    """令牌有效但用户已被删除时返回 401。"""
    raw = "orphan-token"
    session.add(
        RefreshToken(
            user_id=user.id,
            token_hash=hash_refresh_token(raw),
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )
    await session.commit()

    real_get = session.get

    async def fake_get(model, pk, *args, **kwargs):
        if model is User:
            return None
        return await real_get(model, pk, *args, **kwargs)

    monkeypatch.setattr(session, "get", fake_get)
    with pytest.raises(Exception) as error:
        await auth.refresh(RefreshRequest(refresh_token=raw), _request(runtime), session)
    assert error.value.status_code == 401


async def test_refresh_rotates_token(session, user, runtime, no_rate_limit):
    """有效刷新令牌换发新令牌并撤销旧记录。"""
    raw, token_hash, expires = auth.create_refresh_token()
    session.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=expires))
    await session.commit()

    result = await auth.refresh(RefreshRequest(refresh_token=raw), _request(runtime), session)
    assert result.refresh_token != raw
    assert result.user.id == user.id

    session.expire_all()
    old = await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(raw))
        .execution_options(populate_existing=True)
    )
    assert old.revoked_at is not None
    new = await session.scalar(
        select(RefreshToken).where(
            RefreshToken.token_hash == hash_refresh_token(result.refresh_token)
        )
    )
    assert new is not None


async def test_logout_revokes_tokens_and_bumps_auth_version(session, user, runtime):
    """登出撤销当前令牌、递增 auth_version 并撤销该用户全部未撤销令牌。"""
    raw_a, hash_a, expires_a = auth.create_refresh_token()
    raw_b, hash_b, expires_b = auth.create_refresh_token()
    session.add_all(
        [
            RefreshToken(user_id=user.id, token_hash=hash_a, expires_at=expires_a),
            RefreshToken(user_id=user.id, token_hash=hash_b, expires_at=expires_b),
        ]
    )
    await session.commit()

    assert await auth.logout(LogoutRequest(refresh_token=raw_a), session) is None

    session.expire_all()
    stored_user = await session.get(User, user.id, populate_existing=True)
    assert stored_user.auth_version == 2
    tokens = (
        await session.scalars(
            select(RefreshToken)
            .where(RefreshToken.user_id == user.id)
            .execution_options(populate_existing=True)
        )
    ).all()
    assert all(token.revoked_at is not None for token in tokens)


async def test_logout_ignores_unknown_token_and_missing_user(
    session, user, runtime, monkeypatch
):
    """未知令牌不产生副作用；令牌对应用户不存在时也不报错。"""
    assert await auth.logout(LogoutRequest(refresh_token="unknown-token"), session) is None

    raw, token_hash, expires = auth.create_refresh_token()
    session.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=expires))
    await session.commit()

    real_get = session.get

    async def fake_get(model, pk, *args, **kwargs):
        if model is User:
            return None
        return await real_get(model, pk, *args, **kwargs)

    monkeypatch.setattr(session, "get", fake_get)
    assert await auth.logout(LogoutRequest(refresh_token=raw), session) is None

    session.expire_all()
    stored = await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == token_hash)
        .execution_options(populate_existing=True)
    )
    assert stored.revoked_at is not None
