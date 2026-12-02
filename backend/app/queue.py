import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

try:
    from arq import create_pool
    from arq.connections import RedisSettings
except ImportError:  # Keep API imports usable when the optional worker runtime is absent.
    create_pool = None
    RedisSettings = None
from sqlalchemy import select, update

from .config import get_settings
from .db import session_factory
from .models import Document, DocumentJob, DocumentVersion, ModelConfig

logger = logging.getLogger(__name__)
_DISPATCH_LEASE_SECONDS = 30


async def enqueue_document_job(job_id: str) -> None:
    if create_pool is None:
        raise RuntimeError("document worker dependencies are not installed")
    settings = RedisSettings.from_dsn(get_settings().redis_url) if RedisSettings else get_settings().redis_url
    pool = await create_pool(settings)
    try:
        await pool.enqueue_job("process_document", job_id, _job_id=f"document-job:{job_id}:{uuid4()}")
    finally:
        await pool.aclose()


async def _record_dispatch(job_id: str, error: Exception | None = None) -> None:
    async with session_factory() as session:
        job = await session.get(DocumentJob, job_id)
        if not job:
            return
        job.dispatch_attempts += 1
        job.last_dispatch_at = datetime.now(UTC)
        job.last_dispatch_error = str(error)[:500] if error else None
        await session.commit()


async def dispatch_document_job(job_id: str) -> None:
    try:
        await enqueue_document_job(job_id)
    except Exception as error:
        await _record_dispatch(job_id, error)
        raise
    await _record_dispatch(job_id)


async def dispatch_pending_document_jobs(_ctx=None) -> dict[str, int]:
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=_DISPATCH_LEASE_SECONDS)
    async with session_factory() as session:
        job_ids = (
            await session.scalars(
                select(DocumentJob.id).where(
                    DocumentJob.status == "queued",
                    DocumentJob.available_at <= now,
                    (DocumentJob.last_dispatch_at.is_(None) | (DocumentJob.last_dispatch_at < cutoff)),
                )
            )
        ).all()

    dispatched = 0
    failed = 0
    for job_id in job_ids:
        try:
            await dispatch_document_job(str(job_id))
            dispatched += 1
        except Exception:
            failed += 1
            logger.exception("document job dispatch failed", extra={"job_id": str(job_id)})
    return {"dispatched": dispatched, "failed": failed}


async def resume_waiting_embedding_jobs(_ctx=None) -> int:
    """Requeue documents that were parked until an embedding card was enabled.

    The model configuration page only changes configuration rows; this worker
    cron is what converts a newly enabled embedding card into document work.
    """
    now = datetime.now(UTC)
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(DocumentJob, DocumentVersion)
                .join(DocumentVersion, DocumentJob.document_version_id == DocumentVersion.id)
                .join(Document, DocumentVersion.document_id == Document.id)
                .join(
                    ModelConfig,
                    (ModelConfig.user_id == Document.user_id)
                    & (ModelConfig.kind == "embedding")
                    & ModelConfig.enabled.is_(True),
                )
                .where(
                    DocumentJob.status == "waiting_embedding",
                    Document.deleted_at.is_(None),
                    DocumentVersion.cleanup_pending.is_(False),
                    DocumentVersion.extension.in_(get_settings().allowed_document_extensions),
                )
                .limit(100)
            )
        ).all()
        ids = []
        for job, version in rows:
            job.status, job.stage = "queued", "parsing"
            job.available_at, job.error_message = now, None
            if version.status != "indexed":
                version.status = "queued"
            ids.append(str(job.id))
        await session.commit()

    dispatched = 0
    for job_id in ids:
        try:
            await dispatch_document_job(job_id)
            dispatched += 1
        except Exception:
            logger.exception("waiting embedding job dispatch failed", extra={"job_id": job_id})
    return dispatched


async def recover_stale_document_jobs(_ctx=None) -> int:
    timeout = get_settings().document_job_timeout_seconds
    cutoff = datetime.now(UTC) - timedelta(seconds=timeout)
    async with session_factory() as session:
        result = await session.execute(
            update(DocumentJob)
            .where(DocumentJob.status == "running", DocumentJob.locked_at < cutoff)
            .values(
                status="queued",
                available_at=datetime.now(UTC),
                locked_at=None,
                locked_by=None,
                last_dispatch_at=None,
            )
        )
        await session.commit()
        return result.rowcount or 0
