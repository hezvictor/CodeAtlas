"""对象存储（MinIO）与文档键生成规则的测试。"""

import uuid

import pytest

from app.config import get_settings
from app.storage.s3 import S3Storage, object_key_for

pytestmark = pytest.mark.integration


class TestObjectKeyLayout:
    def test_groups_by_user_kind_document_and_version(self):
        key = object_key_for("u1", "code", "d1", 3, "notes.md")
        assert key == "users/u1/kinds/code/documents/d1/versions/3/notes.md"

    def test_unknown_kind_falls_back_to_material(self):
        assert "/kinds/material/" in object_key_for("u1", "notes", "d1", 1, "a.md")

    def test_path_traversal_and_control_characters_are_neutralised(self):
        """文件名里的目录分隔符与不可见字符不能改变存储路径层级。"""
        key = object_key_for("u1", "material", "d1", 1, "../../etc/passwd\x00.txt")
        assert key == "users/u1/kinds/material/documents/d1/versions/1/passwd_.txt"
        assert ".." not in key

    def test_blank_filename_gets_default(self):
        assert object_key_for("u1", "material", "d1", 1, "").endswith("/document")

    def test_long_filename_is_truncated(self):
        key = object_key_for("u1", "material", "d1", 1, "a" * 400 + ".md")
        assert len(key.split("/")[-1]) <= 255


class TestS3StorageAgainstMinio:
    async def test_put_get_delete_roundtrip(self):
        """真实 MinIO 上写入→读回→删除，验证对象存储接线正确。"""
        storage = S3Storage()
        key = f"tests/{uuid.uuid4().hex}.txt"
        payload = b"hello codeatlas"

        await storage.put_bytes(key, payload, "text/plain")
        assert await storage.get_bytes(key) == payload

        await storage.delete(key)
        from botocore.exceptions import ClientError

        with pytest.raises(ClientError):
            await storage.get_bytes(key)

    async def test_delete_missing_object_is_idempotent(self):
        """删除不存在的对象不报错，保证清理任务可重复执行。"""
        await S3Storage().delete(f"tests/missing-{uuid.uuid4().hex}.txt")

    async def test_presigned_url_points_at_browser_endpoint(self):
        """浏览器拿到的预签名 URL 必须用对外地址，而不是容器内地址。"""
        storage = S3Storage()
        key = f"tests/{uuid.uuid4().hex}.md"
        await storage.put_bytes(key, b"content", "text/markdown")

        url = await storage.presigned_get(key, expires=120, filename="报告 v1.md")

        settings = get_settings()
        assert url.startswith(settings.browser_s3_endpoint.rstrip("/"))
        assert settings.s3_bucket in url
        assert "Signature=" in url
        assert "response-content-disposition" in url.lower()
