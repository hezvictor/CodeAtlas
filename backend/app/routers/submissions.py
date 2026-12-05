from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import status as http_status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session, session_factory
from ..dependencies import current_user_id
from ..judge import status
from ..judge.events import channel_for
from ..judge.languages import list_languages
from ..schemas import (
    LanguageInfo,
    ProblemStatistics,
    SubmissionCreate,
    SubmissionCreated,
    SubmissionDetail,
    SubmissionPage,
    SubmissionRun,
)
from ..services import submissions as service
from ..services.problems import get_owned_problem

logger = logging.getLogger(__name__)
router = APIRouter(tags=["submissions"])


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _snapshot(detail: SubmissionDetail) -> dict:
    return {
        "id": str(detail.id),
        "status": detail.status,
        "score": detail.score,
        "time_ms": detail.time_ms,
        "memory_kb": detail.memory_kb,
        "message": detail.message,
        "cases": [case.model_dump(mode="json") for case in detail.cases],
    }


@router.post(
    "/submissions",
    response_model=SubmissionCreated,
    status_code=http_status.HTTP_202_ACCEPTED,
)
async def create_submission(
    payload: SubmissionCreate,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    submission = await service.create_submission(session, user_id, payload)
    return SubmissionCreated(id=submission.id, status=submission.status)


@router.post(
    "/submissions/run",
    response_model=SubmissionCreated,
    status_code=http_status.HTTP_202_ACCEPTED,
)
async def run_submission(
    payload: SubmissionRun,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    submission = await service.create_submission(
        session, user_id, payload, run=True, input_text=payload.input
    )
    return SubmissionCreated(id=submission.id, status=submission.status)


@router.get("/submissions", response_model=SubmissionPage)
async def list_submissions(
    problem_id: str | None = Query(default=None),
    status_value: int | None = Query(default=None, alias="status"),
    submission_type: str | None = Query(
        default="submit", alias="type", pattern="^(submit|run)$"
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    return await service.list_submissions(
        session,
        user_id,
        problem_id=problem_id,
        status_value=status_value,
        submission_type=submission_type,
        page=page,
        page_size=page_size,
    )


@router.get("/submissions/{submission_id}", response_model=SubmissionDetail)
async def get_submission(
    submission_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    from uuid import UUID

    try:
        identifier = UUID(submission_id)
    except ValueError:
        raise HTTPException(
            404, {"code": "SUBMISSION_NOT_FOUND", "message": "提交不存在"}
        ) from None
    return await service.get_submission(session, identifier, user_id)


@router.get("/submissions/{submission_id}/stream")
async def stream_submission(
    submission_id: str,
    request: Request,
    user_id=Depends(current_user_id),
):
    from uuid import UUID

    try:
        identifier = UUID(submission_id)
    except ValueError:
        raise HTTPException(
            404, {"code": "SUBMISSION_NOT_FOUND", "message": "提交不存在"}
        ) from None

    async with session_factory() as session:
        detail = await service.get_submission(session, identifier, user_id)
    initial = _snapshot(detail)
    runtime = getattr(request.app.state, "runtime", None)
    redis = getattr(runtime, "ephemeral", None)

    async def generator():
        yield _sse("snapshot", initial)
        if status.is_terminal(detail.status):
            return
        pubsub = None
        last_payload = json.dumps(initial, sort_keys=True, default=str)
        try:
            if redis is not None:
                pubsub = redis.pubsub()
                await pubsub.subscribe(channel_for(identifier))
            while True:
                if pubsub is not None:
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True, timeout=1.0
                    )
                    if message:
                        raw = message.get("data")
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8", errors="replace")
                        try:
                            parsed = json.loads(raw)
                        except (TypeError, ValueError):
                            parsed = None
                        if isinstance(parsed, dict) and "event" in parsed:
                            yield _sse(parsed["event"], parsed.get("data") or {})
                            if parsed["event"] == "done":
                                return
                            continue
                else:
                    await asyncio.sleep(1.0)
                async with session_factory() as poll_session:
                    current = await service.get_submission(poll_session, identifier, user_id)
                payload = _snapshot(current)
                encoded = json.dumps(payload, sort_keys=True, default=str)
                if encoded != last_payload:
                    last_payload = encoded
                    yield _sse("snapshot", payload)
                if status.is_terminal(current.status):
                    return
        except Exception:
            logger.warning("submission SSE failed", exc_info=True)
        finally:
            if pubsub is not None:
                try:
                    await pubsub.unsubscribe(channel_for(identifier))
                    await pubsub.aclose()
                except Exception:
                    pass

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/submissions/{submission_id}/rejudge", status_code=http_status.HTTP_202_ACCEPTED)
async def rejudge_submission(
    submission_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    from uuid import UUID

    try:
        identifier = UUID(submission_id)
    except ValueError:
        raise HTTPException(
            404, {"code": "SUBMISSION_NOT_FOUND", "message": "提交不存在"}
        ) from None
    await service.rejudge_submission(session, identifier, user_id)
    return {"queued": 1}


@router.post("/problems/{problem_id}/rejudge")
async def rejudge_problem(
    problem_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    count = await service.rejudge_problem(session, problem.id, user_id)
    return {"queued": count}


@router.get("/problems/{problem_id}/statistics", response_model=ProblemStatistics)
async def problem_statistics(
    problem_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    return await service.statistics(session, problem.id, user_id)


@router.get("/languages", response_model=list[LanguageInfo])
async def languages():
    return [
        LanguageInfo(
            id=language.id,
            name=language.name,
            version=language.version,
            source_file=language.source_file,
            time_rate=language.time_rate,
            memory_rate=language.memory_rate,
        )
        for language in list_languages()
    ]
