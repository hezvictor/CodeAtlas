import asyncio
import re
from functools import partial
from pathlib import PurePath

import boto3
from botocore.config import Config

from ..config import get_settings


def object_key_for(user_id: str, kind: str, document_id: str, version_no: int, filename: str) -> str:
    safe_name = PurePath(filename).name
    safe_name = re.sub(r"[\x00-\x1f/\\]", "_", safe_name)[:255] or "document"
    bucket = kind if kind in {"material", "code"} else "material"
    return f"users/{user_id}/kinds/{bucket}/documents/{document_id}/versions/{version_no}/{safe_name}"


class S3Storage:
    def __init__(self, settings=None):
        settings = settings or get_settings()
        self.bucket = settings.s3_bucket
        credentials = {
            "aws_access_key_id": settings.minio_root_user,
            "aws_secret_access_key": settings.minio_root_password,
            "region_name": settings.s3_region,
            "config": Config(connect_timeout=10, read_timeout=30, retries={"max_attempts": 2}),
        }
        self.client = boto3.client("s3", endpoint_url=settings.s3_endpoint, **credentials)
        browser_endpoint = getattr(settings, "browser_s3_endpoint", "") or settings.s3_endpoint
        self.browser_client = (
            self.client
            if browser_endpoint == settings.s3_endpoint
            else boto3.client("s3", endpoint_url=browser_endpoint, **credentials)
        )

    async def ensure_bucket(self, bucket: str | None = None) -> None:
        bucket = bucket or self.bucket
        try:
            await asyncio.to_thread(partial(self.client.head_bucket, Bucket=bucket))
        except self.client.exceptions.ClientError:
            await asyncio.to_thread(partial(self.client.create_bucket, Bucket=bucket))

    async def put_bytes(
        self, key: str, data: bytes, content_type: str, bucket: str | None = None
    ) -> None:
        bucket = bucket or self.bucket
        await self.ensure_bucket(bucket)
        await asyncio.to_thread(
            partial(
                self.client.put_object,
                Bucket=bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )
        )

    async def get_bytes(self, key: str, bucket: str | None = None) -> bytes:
        bucket = bucket or self.bucket
        response = await asyncio.to_thread(
            partial(self.client.get_object, Bucket=bucket, Key=key)
        )
        return await asyncio.to_thread(response["Body"].read)

    async def delete(self, key: str, bucket: str | None = None) -> None:
        bucket = bucket or self.bucket
        try:
            await asyncio.to_thread(
                partial(self.client.delete_object, Bucket=bucket, Key=key)
            )
        except self.client.exceptions.ClientError as error:
            if error.response.get("Error", {}).get("Code") not in {"NoSuchKey", "NoSuchBucket"}:
                raise

    async def copy_object(
        self, source_key: str, destination_key: str, bucket: str | None = None
    ) -> None:
        bucket = bucket or self.bucket
        await asyncio.to_thread(
            partial(
                self.client.copy_object,
                Bucket=bucket,
                Key=destination_key,
                CopySource={"Bucket": bucket, "Key": source_key},
            )
        )

    async def list_prefix(self, prefix: str, bucket: str | None = None) -> list[str]:
        bucket = bucket or self.bucket
        keys: list[str] = []
        paginator = self.client.get_paginator("list_objects_v2")

        def _collect() -> None:
            for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
                for item in page.get("Contents", []):
                    keys.append(item["Key"])

        await asyncio.to_thread(_collect)
        return keys

    async def delete_prefix(self, prefix: str, bucket: str | None = None) -> None:
        bucket = bucket or self.bucket
        keys = await self.list_prefix(prefix, bucket)
        if not keys:
            return
        for start in range(0, len(keys), 1000):
            chunk = keys[start : start + 1000]
            await asyncio.to_thread(
                partial(
                    self.client.delete_objects,
                    Bucket=bucket,
                    Delete={"Objects": [{"Key": key} for key in chunk], "Quiet": True},
                )
            )

    async def presigned_get(
        self,
        key: str,
        expires: int = 300,
        filename: str | None = None,
        bucket: str | None = None,
    ) -> str:
        from urllib.parse import quote

        bucket = bucket or self.bucket
        params = {"Bucket": bucket, "Key": key}
        if filename:
            params["ResponseContentDisposition"] = (
                "attachment; filename*=UTF-8''" + quote(filename, safe="")
            )
        return await asyncio.to_thread(
            partial(
                self.browser_client.generate_presigned_url,
                "get_object",
                Params=params,
                ExpiresIn=expires,
            )
        )
