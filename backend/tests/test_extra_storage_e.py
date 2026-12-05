"""对象存储补充测试（真实 MinIO + 异常分支）。"""

import uuid

import pytest
from botocore.exceptions import ClientError

from app.storage.s3 import S3Storage

pytestmark = pytest.mark.integration


class TestS3DeleteErrors:
    async def test_non_idempotent_delete_error_is_raised(self, monkeypatch):
        """非「对象/桶不存在」的删除失败必须上抛，否则清理任务会误判成功。"""
        storage = S3Storage()

        def boom(**_kwargs):
            raise ClientError({"Error": {"Code": "AccessDenied"}}, "DeleteObject")

        monkeypatch.setattr(storage.client, "delete_object", boom)

        with pytest.raises(ClientError) as error:
            await storage.delete(f"tests/{uuid.uuid4().hex}.txt")

        assert error.value.response["Error"]["Code"] == "AccessDenied"

    async def test_missing_key_error_is_swallowed(self, monkeypatch):
        """部分 S3 实现删除不存在的键会报 NoSuchKey，这仍应视为幂等成功。"""
        storage = S3Storage()

        def gone(**_kwargs):
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "DeleteObject")

        monkeypatch.setattr(storage.client, "delete_object", gone)

        assert await storage.delete(f"tests/{uuid.uuid4().hex}.txt") is None


class TestS3BucketEnsuring:
    async def test_bucket_is_created_when_head_fails(self, monkeypatch):
        """head_bucket 404 时补建桶，保证首次上传可用。"""
        storage = S3Storage()
        created: list[str] = []

        def head(**_kwargs):
            raise ClientError({"Error": {"Code": "404"}}, "HeadBucket")

        def create(**kwargs):
            created.append(kwargs["Bucket"])

        monkeypatch.setattr(storage.client, "head_bucket", head)
        monkeypatch.setattr(storage.client, "create_bucket", create)

        await storage.ensure_bucket("agent-test-documents-e")

        assert created == ["agent-test-documents-e"]


class TestS3CopyObject:
    async def test_copy_object_duplicates_content(self):
        storage = S3Storage()
        source = f"tests/{uuid.uuid4().hex}.txt"
        destination = f"tests/{uuid.uuid4().hex}.txt"
        await storage.put_bytes(source, b"copy payload", "text/plain")

        await storage.copy_object(source, destination)

        assert await storage.get_bytes(destination) == b"copy payload"


class TestS3PrefixOperations:
    async def test_list_prefix_returns_every_key_across_pages(self):
        storage = S3Storage()
        prefix = f"tests/prefix-{uuid.uuid4().hex}/"
        keys = [f"{prefix}a.txt", f"{prefix}b.txt"]
        for key in keys:
            await storage.put_bytes(key, b"payload", "text/plain")

        listed = await storage.list_prefix(prefix)

        assert sorted(listed) == sorted(keys)

    async def test_delete_prefix_removes_all_objects(self):
        storage = S3Storage()
        prefix = f"tests/cleanup-{uuid.uuid4().hex}/"
        keys = [f"{prefix}a.txt", f"{prefix}b.txt", f"{prefix}c.txt"]
        for key in keys:
            await storage.put_bytes(key, b"payload", "text/plain")

        await storage.delete_prefix(prefix)

        assert await storage.list_prefix(prefix) == []

    async def test_delete_prefix_without_objects_is_a_noop(self):
        storage = S3Storage()
        prefix = f"tests/empty-{uuid.uuid4().hex}/"

        await storage.delete_prefix(prefix)

        assert await storage.list_prefix(prefix) == []


class TestS3PresignedWithoutFilename:
    async def test_no_content_disposition_without_filename(self):
        """不传文件名时不要伪造 attachment 头，浏览器应内联打开。"""
        storage = S3Storage()
        key = f"tests/{uuid.uuid4().hex}.md"
        await storage.put_bytes(key, b"content", "text/markdown")

        url = await storage.presigned_get(key, expires=60)

        assert "Signature=" in url
        assert "response-content-disposition" not in url.lower()
