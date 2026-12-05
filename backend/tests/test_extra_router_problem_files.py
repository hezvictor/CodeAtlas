"""problem_files 路由补充测试。

HTTP 层测试在本地 Windows + coverage 7.18 组合下会丢失部分行号（见最终报告），
因此这里直接调用路由 handler：它们仍是真实的 FastAPI endpoint 协程，会走真实的
数据库事务、真实的 MinIO 读写与真实的异常映射，只是绕开了 ASGI 栈。
"""

import io
import zipfile

import pytest
from fastapi import HTTPException
from fastapi.responses import PlainTextResponse, RedirectResponse, StreamingResponse
from starlette.datastructures import UploadFile

from app.config import get_settings
from app.judge.config import FormatConfigError
from app.routers import problem_files as router
from app.services import problem_files as service
from app.services.problems import get_owned_problem

pytestmark = pytest.mark.integration

YAML = "type: default\ntime: 1s\nmemory: 256m\n"


async def _problem(client, headers, **overrides):
    payload = {
        "title": "Files Router",
        "difficulty": "入门",
        "tags": [],
        "statement": "s",
        "input_description": "i",
        "output_description": "o",
        "examples": [{"input": "1 2", "output": "3"}],
        "constraints": "c",
    }
    payload.update(overrides)
    response = await client.post("/api/v1/problems", headers=headers, json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _fake_limits(monkeypatch, **overrides):
    """只替换容量相关的配置，MinIO 地址等仍取自真实设置。"""
    fake = get_settings().model_copy(update=overrides)
    monkeypatch.setattr(service, "_settings", lambda: fake)
    return fake


class TestKindAndErrorMapping:
    def test_kind_accepts_valid_and_rejects_unknown(self):
        assert router._kind("testdata") == "testdata"
        assert router._kind("additional") == "additional"
        with pytest.raises(HTTPException) as exc_info:
            router._kind("bogus")
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail == {
            "code": "VALIDATION_ERROR",
            "message": "无效的文件类型",
        }

    def test_map_error_file_exists(self):
        error = router._map_error(service.FileExistsError("a.in"))
        assert error.status_code == 409
        assert error.detail["code"] == "FILE_EXISTS"
        assert "a.in" in error.detail["message"]

    def test_map_error_file_not_found(self):
        error = router._map_error(FileNotFoundError("a.in"))
        assert error.status_code == 404
        assert error.detail == {"code": "FILE_NOT_FOUND", "message": "文件不存在"}

    def test_map_error_format_config_keeps_details(self):
        error = router._map_error(FormatConfigError("bad time", field="time"))
        assert error.status_code == 422
        assert error.detail["code"] == "INVALID_CONFIG"
        assert error.detail["message"] == "bad time"
        assert error.detail["details"] == {
            "message": "bad time",
            "field": "time",
            "line": None,
            "column": None,
        }

    def test_map_error_value_error_is_payload_too_large(self):
        error = router._map_error(ValueError("file exceeds 5 bytes"))
        assert error.status_code == 413
        assert error.detail == {
            "code": "FILE_TOO_LARGE",
            "message": "file exceeds 5 bytes",
        }

    def test_map_error_unknown_returns_500(self):
        error = router._map_error(RuntimeError("boom"))
        assert error.status_code == 500
        assert error.detail == {"code": "REQUEST_FAILED", "message": "文件操作失败"}


class TestListFiles:
    async def test_lists_testdata_with_synthetic_config(self, client, user, session):
        problem = await _problem(client, user.headers)
        await router.upload_files(
            problem["id"],
            files=[UploadFile(io.BytesIO(b"1 2\n"), filename="1.in")],
            kind="testdata",
            overwrite=False,
            user_id=user.id,
            session=session,
        )

        listed = await router.list_files(
            problem["id"], kind="testdata", user_id=user.id, session=session
        )
        names = [item.name for item in listed.items]
        assert names == ["1.in", "config.yaml"]
        assert listed.items[-1].synthetic is True
        assert listed.total_size_bytes == sum(item.size_bytes for item in listed.items)

        additional = await router.list_files(
            problem["id"], kind="additional", user_id=user.id, session=session
        )
        assert additional.items == []
        assert additional.total_size_bytes == 0

    async def test_invalid_kind_is_rejected(self, client, user, session):
        problem = await _problem(client, user.headers)
        with pytest.raises(HTTPException) as exc_info:
            await router.list_files(
                problem["id"], kind="bogus", user_id=user.id, session=session
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["code"] == "VALIDATION_ERROR"


class TestUploadFiles:
    async def test_upload_reports_uploaded_skipped_and_errors(
        self, client, user, session, monkeypatch
    ):
        problem = await _problem(client, user.headers)
        _fake_limits(monkeypatch, judge_file_max_bytes=10)
        files = [
            UploadFile(io.BytesIO(b"1 2\n"), filename="1.in"),
            UploadFile(io.BytesIO(b"3\n"), filename="1.in"),
            UploadFile(io.BytesIO(b"x" * 50), filename="big.bin"),
            UploadFile(io.BytesIO(b"n"), filename=None),
        ]

        result = await router.upload_files(
            problem["id"],
            files=files,
            kind="testdata",
            overwrite=False,
            user_id=user.id,
            session=session,
        )

        assert [item["name"] for item in result["uploaded"]] == ["1.in", "unnamed"]
        assert result["skipped"] == ["1.in"]
        assert len(result["errors"]) == 1
        assert result["errors"][0].startswith("big.bin:")
        assert "exceeds 10 bytes" in result["errors"][0]

        problem_row = await get_owned_problem(session, problem["id"], user.id)
        rows = await service.list_rows(session, problem_row)
        assert {row.filename for row in rows} == {"1.in", "unnamed"}

    async def test_upload_commits_invalid_kind_bubbles_up(self, client, user, session):
        problem = await _problem(client, user.headers)
        with pytest.raises(HTTPException) as exc_info:
            await router.upload_files(
                problem["id"],
                files=[UploadFile(io.BytesIO(b"x"), filename="x.in")],
                kind="bogus",
                overwrite=False,
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 422


class TestWriteTextFile:
    async def test_creates_and_overwrites(self, client, user, session):
        problem = await _problem(client, user.headers)
        from app.schemas import ProblemFileText

        created = await router.write_text_file(
            problem["id"],
            "notes.md",
            ProblemFileText(content="hello"),
            kind="additional",
            overwrite=True,
            user_id=user.id,
            session=session,
        )
        assert created.name == "notes.md"
        assert created.size_bytes == 5
        assert created.synthetic is False

        updated = await router.write_text_file(
            problem["id"],
            "notes.md",
            ProblemFileText(content="hello world"),
            kind="additional",
            overwrite=True,
            user_id=user.id,
            session=session,
        )
        assert updated.size_bytes == 11

        with pytest.raises(HTTPException) as exc_info:
            await router.write_text_file(
                problem["id"],
                "notes.md",
                ProblemFileText(content="again"),
                kind="additional",
                overwrite=False,
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 409
        assert exc_info.value.detail["code"] == "FILE_EXISTS"

    async def test_unknown_kind_and_oversize_map_to_http_errors(
        self, client, user, session, monkeypatch
    ):
        problem = await _problem(client, user.headers)
        from app.schemas import ProblemFileText

        # 已知缺陷：_kind() 在 try 内抛出 HTTPException(422)，却被 except Exception
        # 捕获后交给 _map_error，最终降级成 500 REQUEST_FAILED（见最终报告）。
        with pytest.raises(HTTPException) as exc_info:
            await router.write_text_file(
                problem["id"],
                "x.in",
                ProblemFileText(content="x"),
                kind="bogus",
                overwrite=True,
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 500
        assert exc_info.value.detail["code"] == "REQUEST_FAILED"

        _fake_limits(monkeypatch, judge_file_max_bytes=2)
        with pytest.raises(HTTPException) as exc_info:
            await router.write_text_file(
                problem["id"],
                "x.in",
                ProblemFileText(content="too long"),
                kind="testdata",
                overwrite=True,
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 413
        assert exc_info.value.detail["code"] == "FILE_TOO_LARGE"


class TestRenameAndDelete:
    async def test_rename_moves_file_and_maps_conflicts(self, client, user, session):
        problem = await _problem(client, user.headers)
        from app.schemas import ProblemFileRename, ProblemFileText

        await router.write_text_file(
            problem["id"],
            "a.in",
            ProblemFileText(content="1"),
            kind="testdata",
            overwrite=True,
            user_id=user.id,
            session=session,
        )
        await router.write_text_file(
            problem["id"],
            "b.in",
            ProblemFileText(content="2"),
            kind="testdata",
            overwrite=True,
            user_id=user.id,
            session=session,
        )

        renamed = await router.rename_file(
            problem["id"],
            "a.in",
            ProblemFileRename(new_name="c.in"),
            kind="testdata",
            user_id=user.id,
            session=session,
        )
        assert renamed.name == "c.in"

        with pytest.raises(HTTPException) as exc_info:
            await router.rename_file(
                problem["id"],
                "missing.in",
                ProblemFileRename(new_name="d.in"),
                kind="testdata",
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 404

        with pytest.raises(HTTPException) as exc_info:
            await router.rename_file(
                problem["id"],
                "c.in",
                ProblemFileRename(new_name="b.in"),
                kind="testdata",
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 409

        with pytest.raises(HTTPException) as exc_info:
            await router.rename_file(
                problem["id"],
                "config.yaml",
                ProblemFileRename(new_name="x.yaml"),
                kind="testdata",
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["code"] == "INVALID_CONFIG"

    async def test_delete_removes_file_and_reports_missing(self, client, user, session):
        problem = await _problem(client, user.headers)
        from app.schemas import ProblemFileText

        await router.write_text_file(
            problem["id"],
            "a.in",
            ProblemFileText(content="1"),
            kind="testdata",
            overwrite=True,
            user_id=user.id,
            session=session,
        )
        assert (
            await router.delete_file(
                problem["id"],
                "a.in",
                kind="testdata",
                user_id=user.id,
                session=session,
            )
            is None
        )

        problem_row = await get_owned_problem(session, problem["id"], user.id)
        assert await service.get_row(session, problem_row, "testdata", "a.in") is None

        with pytest.raises(HTTPException) as exc_info:
            await router.delete_file(
                problem["id"],
                "a.in",
                kind="testdata",
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail["code"] == "FILE_NOT_FOUND"


class TestDownloadFile:
    async def test_config_yaml_is_served_as_text_and_attachment(
        self, client, user, session
    ):
        problem = await _problem(client, user.headers)
        response = await router.download_file(
            problem["id"],
            "config.yaml",
            kind="testdata",
            download=False,
            user_id=user.id,
            session=session,
        )
        assert isinstance(response, PlainTextResponse)
        assert response.media_type == "text/yaml"
        assert "time:" in response.body.decode()
        assert "Content-Disposition" not in response.headers

        attachment = await router.download_file(
            problem["id"],
            "config.yaml",
            kind="testdata",
            download=True,
            user_id=user.id,
            session=session,
        )
        assert attachment.headers["Content-Disposition"] == (
            "attachment; filename*=UTF-8''config.yaml"
        )

    async def test_text_file_is_inlined_binary_file_redirects(
        self, client, user, session
    ):
        problem = await _problem(client, user.headers)
        from app.schemas import ProblemFileText

        await router.write_text_file(
            problem["id"],
            "1.in",
            ProblemFileText(content="1 2\n"),
            kind="testdata",
            overwrite=True,
            user_id=user.id,
            session=session,
        )
        problem_row = await get_owned_problem(session, problem["id"], user.id)
        await service.put_file(
            session, problem_row, "testdata", "blob.bin", b"\x00\x01binary"
        )
        await session.commit()

        inline = await router.download_file(
            problem["id"],
            "1.in",
            kind="testdata",
            download=False,
            user_id=user.id,
            session=session,
        )
        assert isinstance(inline, PlainTextResponse)
        assert inline.body.decode() == "1 2\n"
        assert inline.media_type == "text/plain; charset=utf-8"

        redirected = await router.download_file(
            problem["id"],
            "blob.bin",
            kind="testdata",
            download=False,
            user_id=user.id,
            session=session,
        )
        assert isinstance(redirected, RedirectResponse)
        assert redirected.status_code == 307
        assert redirected.headers["location"].startswith("http")

        forced = await router.download_file(
            problem["id"],
            "1.in",
            kind="testdata",
            download=True,
            user_id=user.id,
            session=session,
        )
        assert isinstance(forced, RedirectResponse)
        assert str(problem["id"]) in forced.headers["location"] or forced.headers[
            "location"
        ].startswith("http")

    async def test_missing_file_is_404(self, client, user, session):
        problem = await _problem(client, user.headers)
        with pytest.raises(HTTPException) as exc_info:
            await router.download_file(
                problem["id"],
                "missing.in",
                kind="testdata",
                download=False,
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail["code"] == "FILE_NOT_FOUND"


class TestImportZip:
    def _zip(self, entries) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, data in entries:
                archive.writestr(name, data)
        return buffer.getvalue()

    async def test_imports_entries_and_validates_kind(
        self, client, user, session
    ):
        problem = await _problem(client, user.headers)
        payload = self._zip(
            [
                ("data/1.in", "1 2\n"),
                ("data/1.out", "3\n"),
                ("data/config.yaml", YAML),
            ]
        )

        with pytest.raises(HTTPException) as exc_info:
            await router.import_zip(
                problem["id"],
                file=UploadFile(io.BytesIO(payload), filename="data.zip"),
                kind="additional",
                overwrite=False,
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["message"] == "zip 只能导入测试数据"

        result = await router.import_zip(
            problem["id"],
            file=UploadFile(io.BytesIO(payload), filename="data.zip"),
            kind="testdata",
            overwrite=False,
            user_id=user.id,
            session=session,
        )
        assert set(result.imported) >= {"1.in", "1.out", "config.yaml"}
        assert result.skipped == []

    async def test_invalid_zip_maps_to_invalid_config(self, client, user, session):
        problem = await _problem(client, user.headers)
        with pytest.raises(HTTPException) as exc_info:
            await router.import_zip(
                problem["id"],
                file=UploadFile(io.BytesIO(b"not a zip"), filename="bad.zip"),
                kind="testdata",
                overwrite=False,
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["code"] == "INVALID_CONFIG"
        assert "invalid zip" in exc_info.value.detail["message"]

    async def test_zip_traversal_is_invalid_config(self, client, user, session):
        problem = await _problem(client, user.headers)
        payload = self._zip([("../evil.in", "x")])
        with pytest.raises(HTTPException) as exc_info:
            await router.import_zip(
                problem["id"],
                file=UploadFile(io.BytesIO(payload), filename="evil.zip"),
                kind="testdata",
                overwrite=False,
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["code"] == "INVALID_CONFIG"


class TestTestdataZip:
    async def test_streams_zip_with_config_and_headers(self, client, user, session):
        problem = await _problem(client, user.headers)
        from app.schemas import ProblemFileText

        await router.write_text_file(
            problem["id"],
            "1.in",
            ProblemFileText(content="1 2\n"),
            kind="testdata",
            overwrite=True,
            user_id=user.id,
            session=session,
        )

        response = await router.download_testdata_zip(
            problem["id"], user_id=user.id, session=session
        )
        assert isinstance(response, StreamingResponse)
        assert response.media_type == "application/zip"
        assert response.headers["Content-Disposition"].startswith(
            "attachment; filename*=UTF-8''"
        )
        assert response.headers["Cache-Control"] == "no-store"

        chunks = [chunk async for chunk in response.body_iterator]
        assert all(isinstance(chunk, bytes) for chunk in chunks)
        archive = zipfile.ZipFile(io.BytesIO(b"".join(chunks)))
        assert {"1.in", "config.yaml"} == set(archive.namelist())
        assert archive.read("1.in") == b"1 2\n"

    async def test_empty_problem_still_contains_config(self, client, user, session):
        problem = await _problem(client, user.headers)
        response = await router.download_testdata_zip(
            problem["id"], user_id=user.id, session=session
        )
        archive = zipfile.ZipFile(
            io.BytesIO(b"".join([chunk async for chunk in response.body_iterator]))
        )
        assert archive.namelist() == ["config.yaml"]


class TestJudgeConfig:
    async def test_get_and_update_config(self, client, user, session):
        problem = await _problem(client, user.headers)
        from app.schemas import JudgeConfigUpdate

        current = await router.get_judge_config(
            problem["id"], user_id=user.id, session=session
        )
        assert "time:" in current.yaml
        assert current.parsed

        updated = await router.update_judge_config(
            problem["id"],
            JudgeConfigUpdate(yaml=YAML),
            user_id=user.id,
            session=session,
        )
        assert updated.yaml == YAML.strip() + "\n"
        assert updated.parsed["time_limit_ms"] == 1000
        assert any("测试数据" in warning for warning in updated.warnings)

    async def test_invalid_config_maps_to_422(self, client, user, session):
        problem = await _problem(client, user.headers)
        from app.schemas import JudgeConfigUpdate

        with pytest.raises(HTTPException) as exc_info:
            await router.update_judge_config(
                problem["id"],
                JudgeConfigUpdate(yaml="type: interactive\n"),
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["code"] == "INVALID_CONFIG"
        assert "interactive" in exc_info.value.detail["message"]
