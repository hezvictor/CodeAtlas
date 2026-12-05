from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..dependencies import current_user_id
from ..judge.config import FormatConfigError
from ..schemas import (
    ProblemCreate,
    ProblemDetail,
    ProblemFacets,
    ProblemPage,
    ProblemUpdate,
)
from ..services.problems import (
    TESTDATA_VERIFIED,
    copy_problem,
    create_problem,
    delete_problem,
    get_owned_problem,
    problem_detail,
    problem_facets,
    search_problems,
    set_testdata_status,
    update_problem,
)

router = APIRouter(prefix="/problems", tags=["problems"])


def _config_error(error: FormatConfigError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={
            "code": "INVALID_CONFIG",
            "message": error.message,
            "details": error.as_dict(),
        },
    )


@router.get("", response_model=ProblemPage)
async def list_problems(
    query: str | None = Query(default=None, max_length=200),
    difficulty: str | None = Query(default=None, max_length=30),
    tag: str | None = Query(default=None, max_length=50),
    problem_status: str | None = Query(
        default=None, alias="status", pattern="^(solved|attempted|unsolved)$"
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    return await search_problems(
        session, user_id, query, difficulty, tag, problem_status, page, page_size
    )


@router.get("/facets", response_model=ProblemFacets)
async def list_problem_facets(
    user_id=Depends(current_user_id), session: AsyncSession = Depends(get_session)
):
    return await problem_facets(session, user_id)


@router.post("", response_model=ProblemDetail, status_code=status.HTTP_201_CREATED)
async def create_problem_route(
    payload: ProblemCreate,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    try:
        problem = await create_problem(session, user_id, payload)
    except FormatConfigError as error:
        raise _config_error(error) from error
    await session.commit()
    await session.refresh(problem)
    return await problem_detail(session, problem)


@router.get("/{problem_id}", response_model=ProblemDetail)
async def problem_detail_route(
    problem_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    return await problem_detail(session, problem)


@router.patch("/{problem_id}", response_model=ProblemDetail)
async def update_problem_route(
    problem_id: str,
    payload: ProblemUpdate,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    try:
        problem = await update_problem(session, problem, payload)
    except FormatConfigError as error:
        raise _config_error(error) from error
    await session.commit()
    await session.refresh(problem)
    return await problem_detail(session, problem)


@router.delete("/{problem_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_problem_route(
    problem_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    await delete_problem(session, problem)
    await session.commit()


@router.post("/{problem_id}/testdata/verify", response_model=ProblemDetail)
async def mark_testdata_verified(
    problem_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    """Record the user's manual confirmation that the testdata is usable."""
    problem = await get_owned_problem(session, problem_id, user_id)
    from ..services import problem_files

    rows = await problem_files.list_rows(session, problem, problem_files.TESTDATA)
    if not rows:
        raise HTTPException(409, {"code": "TESTDATA_MISSING", "message": "还没有测试数据，不能标记为已校验"})
    set_testdata_status(problem, TESTDATA_VERIFIED, method="manual")
    await session.commit()
    await session.refresh(problem)
    return await problem_detail(session, problem)


@router.post(
    "/{problem_id}/copy", response_model=ProblemDetail, status_code=status.HTTP_201_CREATED
)
async def copy_problem_route(
    problem_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    source = await get_owned_problem(session, problem_id, user_id)
    target = await copy_problem(session, source, user_id)
    await session.commit()
    await session.refresh(target)
    return await problem_detail(session, target)
