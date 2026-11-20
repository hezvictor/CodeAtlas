import pytest


def test_user_schemas_support_profile_and_password_changes():
    from app.schemas import PasswordUpdate, UserUpdate
    assert UserUpdate(nickname=" Alice ").nickname == "Alice"
    assert UserUpdate(nickname=None).nickname is None
    assert PasswordUpdate(current_password="old", new_password="new-password").new_password == "new-password"

def test_user_nickname_rejects_whitespace_only_values():
    from pydantic import ValidationError

    from app.schemas import RegisterRequest, UserUpdate
    for factory in (lambda: UserUpdate(nickname="   "), lambda: RegisterRequest(email="a@b.com", password="password123", nickname="  ")):
        try:
            factory()
        except ValidationError:
            continue
        raise AssertionError("whitespace-only nickname must be rejected")


def test_avatar_bucket_policy_allows_only_anonymous_reads():
    import json

    from app.routers.users import avatar_bucket_policy

    statement = json.loads(avatar_bucket_policy("codeatlas-avatars"))["Statement"][0]
    assert statement["Effect"] == "Allow"
    assert statement["Action"] == ["s3:GetObject"]
    assert statement["Resource"] == ["arn:aws:s3:::codeatlas-avatars/*"]


@pytest.mark.asyncio
async def test_avatar_bucket_gets_public_read_policy_even_when_it_exists():
    from app.routers.users import ensure_avatar_bucket

    calls = []

    class Client:
        class exceptions:
            class ClientError(Exception):
                pass

        def head_bucket(self, Bucket):
            calls.append(("head", Bucket))

        def put_bucket_policy(self, Bucket, Policy):
            calls.append(("policy", Bucket))

    await ensure_avatar_bucket(Client(), "codeatlas-avatars")
    assert calls == [("head", "codeatlas-avatars"), ("policy", "codeatlas-avatars")]


@pytest.mark.asyncio
async def test_avatar_upload_survives_a_bucket_policy_failure():
    from app.routers.users import ensure_avatar_bucket

    class Client:
        class exceptions:
            class ClientError(Exception):
                pass

        def head_bucket(self, Bucket):
            return None

        def put_bucket_policy(self, Bucket, Policy):
            raise RuntimeError("policy not allowed")

    await ensure_avatar_bucket(Client(), "codeatlas-avatars")


@pytest.mark.asyncio
async def test_avatar_bucket_is_created_when_missing():
    from app.routers.users import ensure_avatar_bucket

    calls = []

    class Client:
        class exceptions:
            class ClientError(Exception):
                pass

        def head_bucket(self, Bucket):
            raise Client.exceptions.ClientError("missing")

        def create_bucket(self, Bucket):
            calls.append(("create", Bucket))

        def put_bucket_policy(self, Bucket, Policy):
            calls.append(("policy", Bucket))

    await ensure_avatar_bucket(Client(), "codeatlas-avatars")
    assert calls == [("create", "codeatlas-avatars"), ("policy", "codeatlas-avatars")]
