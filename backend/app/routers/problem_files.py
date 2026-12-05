from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from fastapi.responses import PlainTextResponse, RedirectResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..db import get_session
from ..dependencies import current_user_id
from ..judge.config import FormatConfigError
from ..schemas import (
    JudgeConfigResponse,
    JudgeConfigUpdate,
    ProblemFileList,
    ProblemFileMeta,
    ProblemFileRename,
    ProblemFileText,
    ZipImportResult,
)
from ..services import problem_files
from ..services.problems import (
    TESTDATA_INVALID,
    TESTDATA_MANUAL,
    TESTDATA_MISSING,
    TESTDATA_UNKNOWN,
    TESTDATA_UNVERIFIED,
    TESTDATA_VERIFIED,
    TESTDATA_VERIFYING,
    get_owned_problem,
    set_testdata_status,
)

router = APIRouter(prefix="/problems", tags=["problem-files"])


def _kind(value: str) -> str:
    if value not in problem_files.FILE_KINDS:
        raise HTTPException(422, {"code": "VALIDATION_ERROR", "message": "无效的文件类型"})
    return value


def _touch_testdata(problem) -> None:
    """Manual edits invalidate an AI verification but do not add new badges."""
    if problem.testdata_status in (TESTDATA_UNVERIFIED, TESTDATA_VERIFIED, TESTDATA_INVALID, TESTDATA_VERIFYING):
        set_testdata_status(problem, TESTDATA_UNVERIFIED)
    elif problem.testdata_status in (None, TESTDATA_UNKNOWN, TESTDATA_MISSING):
        set_testdata_status(problem, TESTDATA_MANUAL)


def _map_error(error: Exception) -> HTTPException:
    if isinstance(error, problem_files.FileExistsError):
        return HTTPException(
            409, {"code": "FILE_EXISTS", "message": f"文件已存在：{error}"}
        )
    if isinstance(error, FileNotFoundError):
        return HTTPException(404, {"code": "FILE_NOT_FOUND", "message": "文件不存在"})
    if isinstance(error, FormatConfigError):
        return HTTPException(
            422,
            {
                "code": "INVALID_CONFIG",
                "message": error.message,
                "details": error.as_dict(),
            },
        )
    if isinstance(error, ValueError):
        return HTTPException(413, {"code": "FILE_TOO_LARGE", "message": str(error)})
    return HTTPException(500, {"code": "REQUEST_FAILED", "message": "文件操作失败"})


@router.get("/{problem_id}/files", response_model=ProblemFileList)
async def list_files(
    problem_id: str,
    kind: str | None = Query(default=None),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    selected = _kind(kind) if kind else None
    items, total = await problem_files.list_files(session, problem, selected)
    return ProblemFileList(
        items=[ProblemFileMeta(**item) for item in items], total_size_bytes=total
    )


@router.post("/{problem_id}/files")
async def upload_files(
    problem_id: str,
    files: list[UploadFile] = File(...),
    kind: str = Query(default=problem_files.TESTDATA),
    overwrite: bool = Query(default=False),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    selected = _kind(kind)
    uploaded: list[dict] = []
    skipped: list[str] = []
    errors: list[str] = []
    for upload in files:
        data = await upload.read()
        name = upload.filename or "unnamed"
        try:
            meta, _ = await problem_files.put_file(
                session, problem, selected, name, data, overwrite=overwrite
            )
            uploaded.append(meta)
        except problem_files.FileExistsError:
            skipped.append(name)
        except (FormatConfigError, ValueError) as error:
            errors.append(f"{name}: {error}")
    if selected == problem_files.TESTDATA and uploaded:
        _touch_testdata(problem)
    await session.commit()
    return {"uploaded": uploaded, "skipped": skipped, "errors": errors}


@router.put("/{problem_id}/files/{filename}", response_model=ProblemFileMeta)
async def write_text_file(
    problem_id: str,
    filename: str,
    payload: ProblemFileText,
    kind: str = Query(default=problem_files.TESTDATA),
    overwrite: bool = Query(default=True),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    try:
        meta, _ = await problem_files.put_file(
            session, problem, _kind(kind), filename, payload.content.encode("utf-8"), overwrite=overwrite
        )
    except Exception as error:
        raise _map_error(error) from error
    if _kind(kind) == problem_files.TESTDATA:
        _touch_testdata(problem)
    await session.commit()
    return ProblemFileMeta(**meta)


@router.patch("/{problem_id}/files/{filename}", response_model=ProblemFileMeta)
async def rename_file(
    problem_id: str,
    filename: str,
    payload: ProblemFileRename,
    kind: str = Query(default=problem_files.TESTDATA),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    try:
        meta = await problem_files.rename_file(
            session, problem, _kind(kind), filename, payload.new_name
        )
    except Exception as error:
        raise _map_error(error) from error
    if _kind(kind) == problem_files.TESTDATA:
        _touch_testdata(problem)
    await session.commit()
    return ProblemFileMeta(**meta)


@router.delete("/{problem_id}/files/{filename}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_file(
    problem_id: str,
    filename: str,
    kind: str = Query(default=problem_files.TESTDATA),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    try:
        await problem_files.delete_file(session, problem, _kind(kind), filename)
    except Exception as error:
        raise _map_error(error) from error
    if _kind(kind) == problem_files.TESTDATA:
        remaining = await problem_files.list_rows(session, problem, problem_files.TESTDATA)
        if remaining:
            _touch_testdata(problem)
        else:
            set_testdata_status(problem, TESTDATA_MISSING, error="没有测试数据")
    await session.commit()


@router.get("/{problem_id}/files/{filename}")
async def download_file(
    problem_id: str,
    filename: str,
    kind: str = Query(default=problem_files.TESTDATA),
    download: bool = Query(default=False),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    selected = _kind(kind)
    if filename == problem_files.CONFIG_FILENAME:
        text = problem.judge_config or problem_files.default_judge_config(
            problem.time_limit_ms, problem.memory_limit_kb
        )
        headers = (
            {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}
            if download
            else {}
        )
        return PlainTextResponse(text, media_type="text/yaml", headers=headers)
    row = await problem_files.get_row(session, problem, selected, filename)
    if not row:
        raise HTTPException(404, {"code": "FILE_NOT_FOUND", "message": "文件不存在"})
    if not download and problem_files.is_text_file(filename):
        data = await problem_files.read_file_bytes(problem, row)
        return PlainTextResponse(
            data[: 64 * 1024].decode("utf-8", errors="replace"),
            media_type="text/plain; charset=utf-8",
        )
    url = await problem_files._storage().presigned_get(  # noqa: SLF001
        row.object_key,
        filename=filename if download else None,
        bucket=get_settings().judge_bucket,
    )
    return RedirectResponse(url)


@router.post("/{problem_id}/files/import-zip", response_model=ZipImportResult)
async def import_zip(
    problem_id: str,
    file: UploadFile = File(...),
    kind: str = Query(default=problem_files.TESTDATA),
    overwrite: bool = Query(default=False),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    if _kind(kind) != problem_files.TESTDATA:
        raise HTTPException(422, {"code": "VALIDATION_ERROR", "message": "zip 只能导入测试数据"})
    data = await file.read()
    try:
        result = await problem_files.import_zip(session, problem, data, overwrite=overwrite)
    except Exception as error:
        raise _map_error(error) from error
    if result.get("imported"):
        _touch_testdata(problem)
    await session.commit()
    return ZipImportResult(**result)


@router.get("/{problem_id}/testdata.zip")
async def download_testdata_zip(
    problem_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    temp, filename = await problem_files.build_testdata_zip(session, problem)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
        "Cache-Control": "no-store",
    }

    def _iter():
        try:
            while True:
                chunk = temp.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            temp.close()

    return StreamingResponse(_iter(), media_type="application/zip", headers=headers)


@router.get("/{problem_id}/judge-config", response_model=JudgeConfigResponse)
async def get_judge_config(
    problem_id: str,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    return JudgeConfigResponse(**await problem_files.config_response(session, problem))


@router.put("/{problem_id}/judge-config", response_model=JudgeConfigResponse)
async def update_judge_config(
    problem_id: str,
    payload: JudgeConfigUpdate,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    problem = await get_owned_problem(session, problem_id, user_id)
    try:
        await problem_files.save_config(session, problem, payload.yaml)
    except FormatConfigError as error:
        raise _map_error(error) from error
    await session.commit()
    await session.refresh(problem)
    return JudgeConfigResponse(**await problem_files.config_response(session, problem))
