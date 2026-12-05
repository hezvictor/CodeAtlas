from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..dependencies import current_user_id
from ..schemas import ProblemDetail, ProblemShareCreate, ProblemShareResponse
from ..services import problem_shares
from ..services.problems import get_owned_problem, problem_detail

router = APIRouter(tags=["problem-shares"])


def _share_response(share) -> ProblemShareResponse:
    return ProblemShareResponse(
        id=share.id,
        code=share.code,
        display_code=problem_shares.display_code(share.code),
        include_testdata=share.include_testdata,
        testdata_size_bytes=share.testdata_size_bytes,
        import_count=share.import_count,
        created_at=share.created_at,
        expires_at=share.expires_at,
    )


@router.post("/problems/{problem_id}/share", response_model=ProblemShareResponse, status_code=201)
async def create_share(
    problem_id: str,
    payload: ProblemShareCreate,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    try:
        share = await problem_shares.create_share(
            session, user_id, problem,
            include_testdata=payload.include_testdata,
            expires_in_days=payload.expires_in_days,
        )
    except ValueError as error:
        await session.rollback()
        if str(error) == "SHARE_TOO_LARGE":
            raise HTTPException(422, {"code": "SHARE_TOO_LARGE", "message": "测试数据超过分享大小上限，请只分享题面"}) from None
        raise HTTPException(409, {"code": "SHARE_CODE_COLLISION", "message": "分享码生成失败，请重试"}) from None
    await session.commit()
    await session.refresh(share)
    return _share_response(share)


@router.get("/problems/{problem_id}/shares", response_model=list[ProblemShareResponse])
async def list_shares(
    problem_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    rows = await problem_shares.list_for_problem(session, user_id, problem.id)
    return [_share_response(row) for row in rows if problem_shares._is_active(row)]  # noqa: SLF001


@router.get("/problem-shares/{code}")
async def preview_share(
    code: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    share = await problem_shares.active_share(session, code)
    if share is None:
        raise HTTPException(404, {"code": "SHARE_NOT_FOUND", "message": "分享码不存在、已过期或已撤销"})
    return await problem_shares.preview(session, share)


@router.post("/problem-shares/{code}/import", response_model=ProblemDetail)
async def import_share(
    code: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    share = await problem_shares.active_share(session, code)
    if share is None:
        raise HTTPException(404, {"code": "SHARE_NOT_FOUND", "message": "分享码不存在、已过期或已撤销"})
    problem = await problem_shares.import_share(session, user_id, share)
    await session.commit()
    await session.refresh(problem)
    return await problem_detail(session, problem)


@router.delete("/problem-shares/{share_id}", status_code=204)
async def revoke_share(
    share_id: UUID,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    if not await problem_shares.revoke(session, user_id, share_id):
        raise HTTPException(404, {"code": "SHARE_NOT_FOUND", "message": "分享不存在或已撤销"})
    await session.commit()
