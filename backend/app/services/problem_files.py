"""Testdata and additional-file management backed by MinIO.

``config.yaml`` is special: it is stored in ``problems.judge_config`` and only
appears as a synthetic file. Keeping a single source of truth avoids the classic
"the YAML in the bucket and the YAML in the database disagree" bug.
"""

from __future__ import annotations

import hashlib
import io
import mimetypes
import re
import tempfile
import zipfile
from pathlib import PurePosixPath
from typing import BinaryIO

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..judge.config import (
    FormatConfigError,
    ParsedConfig,
    default_judge_config,
    parse_judge_config,
    parsed_summary,
    update_config_limits,
)
from ..models import Problem, ProblemFile
from ..storage.s3 import S3Storage

TESTDATA = "testdata"
ADDITIONAL = "additional"
FILE_KINDS = (TESTDATA, ADDITIONAL)
CONFIG_FILENAME = "config.yaml"
_TEXT_EXTENSIONS = {
    ".in",
    ".out",
    ".ans",
    ".txt",
    ".yaml",
    ".yml",
    ".md",
    ".json",
    ".csv",
    ".log",
}
_UNSAFE_NAME = re.compile(r"[\\/\x00-\x1f]")
_MAX_FILES_PER_PROBLEM = 200


class FileExistsError(Exception):
    """A file with the same name already exists and overwrite was not requested."""


def _settings():
    return get_settings()


def _storage() -> S3Storage:
    return S3Storage()


def problem_prefix(problem: Problem) -> str:
    if problem.owner_user_id is None:
        return f"templates/{problem.slug}"
    return f"users/{problem.owner_user_id}/problems/{problem.id}"


def object_key(problem: Problem, kind: str, filename: str) -> str:
    return f"{problem_prefix(problem)}/{kind}/{filename}"


def safe_filename(value: str) -> str:
    name = (value or "").strip()
    if not name or name in {".", ".."} or _UNSAFE_NAME.search(name):
        raise FormatConfigError(f"unsafe filename: {value!r}")
    if len(name) > 255:
        raise FormatConfigError("filename is too long")
    return name


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def content_type_for(filename: str, fallback: str = "application/octet-stream") -> str:
    guessed, _ = mimetypes.guess_type(filename)
    if guessed:
        return guessed
    if filename.lower().endswith(tuple(_TEXT_EXTENSIONS)):
        return "text/plain"
    return fallback


def is_text_file(filename: str) -> bool:
    return filename.lower().endswith(tuple(_TEXT_EXTENSIONS))


async def ensure_judge_bucket() -> None:
    await _storage().ensure_bucket(_settings().judge_bucket)


async def list_rows(
    session: AsyncSession, problem: Problem, kind: str | None = None
) -> list[ProblemFile]:
    statement = select(ProblemFile).where(ProblemFile.problem_id == problem.id)
    if kind:
        statement = statement.where(ProblemFile.kind == kind)
    statement = statement.order_by(ProblemFile.kind, ProblemFile.filename)
    return list((await session.scalars(statement)).all())


async def testdata_names(session: AsyncSession, problem: Problem) -> set[str]:
    rows = await list_rows(session, problem, TESTDATA)
    return {row.filename for row in rows}


def _config_text(problem: Problem) -> str:
    return problem.judge_config or default_judge_config(
        problem.time_limit_ms, problem.memory_limit_kb
    )


def config_meta(problem: Problem) -> dict:
    data = _config_text(problem).encode("utf-8")
    return {
        "name": CONFIG_FILENAME,
        "kind": TESTDATA,
        "size_bytes": len(data),
        "sha256": sha256_hex(data),
        "content_type": "text/yaml",
        "updated_at": problem.updated_at,
        "synthetic": True,
    }


def row_meta(row: ProblemFile) -> dict:
    return {
        "name": row.filename,
        "kind": row.kind,
        "size_bytes": row.size_bytes,
        "sha256": row.sha256,
        "content_type": row.content_type,
        "updated_at": row.updated_at,
        "synthetic": False,
    }


async def list_files(
    session: AsyncSession, problem: Problem, kind: str | None = None
) -> tuple[list[dict], int]:
    rows = await list_rows(session, problem, kind)
    items = [row_meta(row) for row in rows]
    if kind in (None, TESTDATA):
        items.append(config_meta(problem))
    items.sort(key=lambda item: (0 if item["kind"] == TESTDATA else 1, item["name"]))
    return items, sum(item["size_bytes"] for item in items)


async def files_summary(session: AsyncSession, problem: Problem) -> dict[str, dict]:
    rows = await list_rows(session, problem)
    summary = {
        TESTDATA: {"count": 0, "size_bytes": 0},
        ADDITIONAL: {"count": 0, "size_bytes": 0},
    }
    for row in rows:
        if row.kind in summary:
            summary[row.kind]["count"] += 1
            summary[row.kind]["size_bytes"] += row.size_bytes
    config = config_meta(problem)
    summary[TESTDATA]["count"] += 1
    summary[TESTDATA]["size_bytes"] += config["size_bytes"]
    return summary


async def load_config(
    session: AsyncSession,
    problem: Problem,
    *,
    allow_empty: bool = True,
) -> ParsedConfig:
    names = await testdata_names(session, problem)
    return parse_judge_config(
        _config_text(problem),
        names,
        default_time_ms=problem.time_limit_ms,
        default_memory_kb=problem.memory_limit_kb,
        max_cases=_settings().judge_testcases_max,
        total_time_limit_seconds=_settings().judge_total_time_limit_seconds,
        allow_empty=allow_empty,
    )


async def config_response(session: AsyncSession, problem: Problem) -> dict:
    try:
        parsed = await load_config(session, problem, allow_empty=True)
    except FormatConfigError as error:
        return {
            "yaml": _config_text(problem),
            "parsed": {},
            "warnings": [error.message],
        }
    return {
        "yaml": _config_text(problem),
        "parsed": parsed_summary(parsed),
        "warnings": parsed.warnings,
    }


async def save_config(session: AsyncSession, problem: Problem, yaml_text: str) -> ParsedConfig:
    names = await testdata_names(session, problem)
    parsed = parse_judge_config(
        yaml_text,
        names,
        default_time_ms=problem.time_limit_ms,
        default_memory_kb=problem.memory_limit_kb,
        max_cases=_settings().judge_testcases_max,
        total_time_limit_seconds=_settings().judge_total_time_limit_seconds,
        allow_empty=True,
    )
    problem.judge_config = yaml_text.strip() + "\n" if yaml_text.strip() else default_judge_config()
    problem.time_limit_ms = parsed.time_limit_ms
    problem.memory_limit_kb = parsed.memory_limit_kb
    problem.checker_type = parsed.checker_type
    await session.flush()
    await session.refresh(problem)
    return parsed


async def update_limits(
    session: AsyncSession, problem: Problem, time_limit_ms: int, memory_limit_kb: int
) -> ParsedConfig:
    names = await testdata_names(session, problem)
    yaml_text = update_config_limits(_config_text(problem), time_limit_ms, memory_limit_kb)
    parsed = parse_judge_config(
        yaml_text,
        names,
        default_time_ms=time_limit_ms,
        default_memory_kb=memory_limit_kb,
        max_cases=_settings().judge_testcases_max,
        total_time_limit_seconds=_settings().judge_total_time_limit_seconds,
        allow_empty=True,
    )
    problem.judge_config = yaml_text
    problem.time_limit_ms = parsed.time_limit_ms
    problem.memory_limit_kb = parsed.memory_limit_kb
    problem.checker_type = parsed.checker_type
    return parsed


async def get_row(
    session: AsyncSession, problem: Problem, kind: str, filename: str
) -> ProblemFile | None:
    return await session.scalar(
        select(ProblemFile).where(
            ProblemFile.problem_id == problem.id,
            ProblemFile.kind == kind,
            ProblemFile.filename == filename,
        )
    )


async def read_file_bytes(problem: Problem, row: ProblemFile) -> bytes:
    return await _storage().get_bytes(row.object_key, bucket=_settings().judge_bucket)


async def put_file(
    session: AsyncSession,
    problem: Problem,
    kind: str,
    filename: str,
    data: bytes,
    *,
    overwrite: bool = False,
) -> tuple[dict, bool]:
    """Upload one file. Returns ``(meta, created)``.

    ``config.yaml`` is routed into ``problems.judge_config`` instead of creating a
    physical file row.
    """
    filename = safe_filename(filename)
    if kind not in FILE_KINDS:
        raise FormatConfigError(f"unsupported file kind: {kind}")
    if filename == CONFIG_FILENAME:
        if kind != TESTDATA:
            raise FormatConfigError("config.yaml belongs to the testdata card")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as error:
            raise FormatConfigError("config.yaml must be UTF-8 encoded") from error
        await save_config(session, problem, text)
        return config_meta(problem), True

    limit = _settings().judge_file_max_bytes
    if len(data) > limit:
        raise ValueError(f"file exceeds {limit} bytes")
    existing = await get_row(session, problem, kind, filename)
    if existing and not overwrite:
        raise FileExistsError(filename)
    rows = await list_rows(session, problem)
    if not existing and len(rows) >= _MAX_FILES_PER_PROBLEM:
        raise ValueError("too many files")

    key = object_key(problem, kind, filename)
    await _storage().put_bytes(
        key, data, content_type_for(filename), bucket=_settings().judge_bucket
    )
    if existing:
        existing.size_bytes = len(data)
        existing.sha256 = sha256_hex(data)
        existing.object_key = key
        existing.content_type = content_type_for(filename)
        row = existing
    else:
        row = ProblemFile(
            problem_id=problem.id,
            kind=kind,
            filename=filename,
            size_bytes=len(data),
            sha256=sha256_hex(data),
            object_key=key,
            content_type=content_type_for(filename),
        )
        session.add(row)
    await session.flush()
    await session.refresh(row)
    return row_meta(row), False


async def rename_file(
    session: AsyncSession, problem: Problem, kind: str, filename: str, new_name: str
) -> dict:
    if filename == CONFIG_FILENAME:
        raise FormatConfigError("config.yaml cannot be renamed")
    new_name = safe_filename(new_name)
    if new_name == CONFIG_FILENAME:
        raise FormatConfigError("a testdata file cannot be renamed to config.yaml")
    row = await get_row(session, problem, kind, filename)
    if not row:
        raise FileNotFoundError(filename)
    target = await get_row(session, problem, kind, new_name)
    if target:
        raise FileExistsError(new_name)
    old_key = row.object_key
    new_key = object_key(problem, kind, new_name)
    await _storage().copy_object(old_key, new_key, bucket=_settings().judge_bucket)
    await _storage().delete(old_key, bucket=_settings().judge_bucket)
    row.filename = new_name
    row.object_key = new_key
    await session.flush()
    await session.refresh(row)
    return row_meta(row)


async def delete_file(session: AsyncSession, problem: Problem, kind: str, filename: str) -> None:
    if filename == CONFIG_FILENAME:
        problem.judge_config = default_judge_config()
        problem.checker_type = "default"
        await session.flush()
        return
    row = await get_row(session, problem, kind, filename)
    if not row:
        raise FileNotFoundError(filename)
    await _storage().delete(row.object_key, bucket=_settings().judge_bucket)
    await session.delete(row)
    await session.flush()


async def delete_problem_objects(problem: Problem) -> None:
    await _storage().delete_prefix(problem_prefix(problem), bucket=_settings().judge_bucket)


async def copy_missing_files(
    session: AsyncSession, source: Problem, target: Problem
) -> list[str]:
    """Copy only testdata that the target does not already have.

    Existing user copies may predate a template gaining new testdata; this keeps
    the user's own edits intact while filling the missing cases.
    """
    warnings: list[str] = []
    source_rows = await list_rows(session, source)
    target_rows = await list_rows(session, target)
    existing = {(row.kind, row.filename) for row in target_rows}
    for row in source_rows:
        if (row.kind, row.filename) in existing:
            continue
        new_key = object_key(target, row.kind, row.filename)
        try:
            await _storage().copy_object(
                row.object_key, new_key, bucket=_settings().judge_bucket
            )
        except Exception as error:
            warnings.append(f"{row.filename}: {error}")
            continue
        session.add(
            ProblemFile(
                problem_id=target.id,
                kind=row.kind,
                filename=row.filename,
                size_bytes=row.size_bytes,
                sha256=row.sha256,
                object_key=new_key,
                content_type=row.content_type,
            )
        )
    await session.flush()
    return warnings


async def copy_problem_files(
    session: AsyncSession, source: Problem, target: Problem, *, copy_objects: bool = True
) -> list[str]:
    warnings: list[str] = []
    rows = await list_rows(session, source)
    for row in rows:
        new_key = object_key(target, row.kind, row.filename)
        if copy_objects:
            try:
                await _storage().copy_object(
                    row.object_key, new_key, bucket=_settings().judge_bucket
                )
            except Exception as error:  # S3 failures must not roll back the whole copy
                warnings.append(f"{row.filename}: {error}")
                continue
        session.add(
            ProblemFile(
                problem_id=target.id,
                kind=row.kind,
                filename=row.filename,
                size_bytes=row.size_bytes,
                sha256=row.sha256,
                object_key=new_key,
                content_type=row.content_type,
            )
        )
    await session.flush()
    return warnings


def _zip_entry_name(name: str) -> str | None:
    normalized = name.replace("\\", "/").lstrip("/")
    parts = [part for part in PurePosixPath(normalized).parts if part not in {"", "."}]
    if not parts or any(part == ".." for part in parts):
        raise FormatConfigError(f"unsafe zip entry: {name}")
    if parts[0] == "__MACOSX" or parts[-1] == ".DS_Store":
        return None
    return "/".join(parts)


def _strip_common_root(entries: list[tuple[str, zipfile.ZipInfo]]) -> list[tuple[str, zipfile.ZipInfo]]:
    if not entries:
        return entries
    first_parts = {name.split("/", 1)[0] for name, _ in entries}
    if len(first_parts) != 1:
        return entries
    if any("/" not in name for name, _ in entries):
        return entries
    return [(name.split("/", 1)[1], info) for name, info in entries]


async def import_zip(
    session: AsyncSession, problem: Problem, data: bytes, *, overwrite: bool = False
) -> dict:
    settings = _settings()
    if len(data) > settings.judge_zip_max_bytes:
        raise ValueError(f"zip exceeds {settings.judge_zip_max_bytes} bytes")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as error:
        raise FormatConfigError("invalid zip file") from error

    entries: list[tuple[str, zipfile.ZipInfo]] = []
    seen: set[str] = set()
    total_size = 0
    for info in archive.infolist():
        if info.is_dir():
            continue
        if info.flag_bits & 0x1:
            raise FormatConfigError("encrypted zip files are not supported")
        mode = (info.external_attr >> 16) & 0o170000
        if mode == 0o120000:
            raise FormatConfigError("symlinks are not allowed in testdata zip")
        name = _zip_entry_name(info.filename)
        if name is None:
            continue
        if name in seen:
            raise FormatConfigError(f"duplicate zip entry: {name}")
        seen.add(name)
        total_size += info.file_size
        if total_size > settings.judge_problem_data_max_bytes:
            raise FormatConfigError("uncompressed testdata exceeds the size limit")
        if info.file_size > settings.judge_file_max_bytes:
            raise FormatConfigError(f"{name} exceeds the per-file size limit")
        entries.append((name, info))
    if len(entries) > _MAX_FILES_PER_PROBLEM:
        raise FormatConfigError("too many files in zip")
    entries = _strip_common_root(entries)

    config_text: str | None = None
    imported: list[str] = []
    skipped: list[str] = []
    errors: list[str] = []
    for name, info in entries:
        if "/" in name:
            # Nested directories are allowed, but the file name must be safe for S3
            # keys and the UI. Keep the basename only, mirroring Hydro's flat data dir.
            name = name.rsplit("/", 1)[-1]
        if name == CONFIG_FILENAME:
            try:
                config_text = archive.read(info).decode("utf-8")
            except UnicodeDecodeError:
                errors.append("config.yaml is not UTF-8")
            continue
        try:
            await put_file(
                session,
                problem,
                TESTDATA,
                name,
                archive.read(info),
                overwrite=overwrite,
            )
            imported.append(name)
        except FileExistsError:
            skipped.append(name)
        except (FormatConfigError, ValueError) as error:
            errors.append(f"{name}: {error}")
    if config_text is not None:
        try:
            await save_config(session, problem, config_text)
        except FormatConfigError as error:
            errors.append(f"config.yaml: {error.message}")
        else:
            imported.append(CONFIG_FILENAME)
    return {"imported": imported, "skipped": skipped, "errors": errors}


async def build_testdata_zip(
    session: AsyncSession, problem: Problem
) -> tuple[BinaryIO, str]:
    rows = await list_rows(session, problem, TESTDATA)
    temp = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
        for row in rows:
            archive.writestr(row.filename, await read_file_bytes(problem, row))
        archive.writestr(CONFIG_FILENAME, _config_text(problem))
    temp.seek(0)
    filename = f"{problem.display_id or problem.slug}-testdata.zip"
    return temp, filename


def config_for_judge(problem: Problem) -> str:
    return _config_text(problem)
