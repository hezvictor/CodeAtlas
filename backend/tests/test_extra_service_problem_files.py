"""problem_files 服务层补充测试。

覆盖范围：文件名与 MIME 辅助函数、文件增删改查、MinIO 真实读写、
跨题复制（含存储失败降级）以及 zip 导入导出的全部边界分支。
"""

import hashlib
import io
import uuid
import zipfile

import pytest

from app.config import get_settings
from app.judge.config import FormatConfigError
from app.models import Problem, ProblemFile
from app.services import problem_files

pytestmark = pytest.mark.integration


def _fake_settings(monkeypatch, **overrides):
    """在保留真实 MinIO 地址的前提下覆盖单个容量/桶配置。"""
    fake = get_settings().model_copy(update=overrides)
    monkeypatch.setattr(problem_files, "_settings", lambda: fake)
    return fake


async def _problem(
    session,
    *,
    owner=None,
    slug=None,
    title="题目",
    judge_config=None,
    display_id=None,
) -> Problem:
    problem = Problem(
        id=uuid.uuid4(),
        owner_user_id=owner,
        source_type="user" if owner else "system",
        slug=slug or f"pf-{uuid.uuid4().hex}",
        display_id=display_id,
        title=title,
        difficulty="easy",
        tags=[],
        statement="s",
        input_description="i",
        output_description="o",
        examples=[],
        constraints="c",
        supported_languages=["cpp17", "python3"],
    )
    session.add(problem)
    await session.flush()
    if judge_config is not None:
        problem.judge_config = judge_config
        await session.flush()
    return problem


async def _file_row(session, problem, kind, filename, data=b"x") -> ProblemFile:
    row = ProblemFile(
        problem_id=problem.id,
        kind=kind,
        filename=filename,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        object_key=f"memory/{problem.id}/{kind}/{filename}",
        content_type="text/plain",
    )
    session.add(row)
    await session.flush()
    return row


def _zip_bytes(entries) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries:
            archive.writestr(name, data)
    return buffer.getvalue()


class TestFilenameHelpers:
    def test_safe_filename_strips_whitespace(self):
        assert problem_files.safe_filename("  1.in  ") == "1.in"

    @pytest.mark.parametrize("value", ["", "   ", ".", "..", "a/b", "a\\b", "a\x00b", "a\tb"])
    def test_safe_filename_rejects_unsafe_values(self, value):
        with pytest.raises(FormatConfigError, match="unsafe filename"):
            problem_files.safe_filename(value)

    def test_safe_filename_rejects_overlong_name(self):
        with pytest.raises(FormatConfigError, match="too long"):
            problem_files.safe_filename("x" * 256)

    def test_content_type_prefers_mimetypes_then_text_extensions_then_fallback(self):
        assert problem_files.content_type_for("a.png") == "image/png"
        assert problem_files.content_type_for("a.in") == "text/plain"
        assert problem_files.content_type_for("a.zzz") == "application/octet-stream"
        assert problem_files.content_type_for("a.zzz", fallback="x/custom") == "x/custom"

    def test_is_text_file_is_case_insensitive(self):
        assert problem_files.is_text_file("CASE.OUT") is True
        assert problem_files.is_text_file("a.zip") is False

    def test_object_key_prefix_depends_on_owner(self):
        template = Problem(id=uuid.uuid4(), owner_user_id=None, slug="tpl")
        owned = Problem(id=uuid.uuid4(), owner_user_id=uuid.uuid4(), slug="mine")
        assert problem_files.problem_prefix(template) == "templates/tpl"
        assert problem_files.problem_prefix(owned) == f"users/{owned.owner_user_id}/problems/{owned.id}"
        assert problem_files.object_key(owned, "testdata", "1.in").endswith("/testdata/1.in")


class TestListingAndConfig:
    async def test_list_files_merges_rows_with_synthetic_config(self, session):
        problem = await _problem(session)
        await _file_row(session, problem, problem_files.TESTDATA, "1.in")
        await _file_row(session, problem, problem_files.ADDITIONAL, "notes.md")

        items, total = await problem_files.list_files(session, problem)

        assert [item["name"] for item in items] == ["1.in", "config.yaml", "notes.md"]
        assert items[1]["synthetic"] is True
        assert items[0]["synthetic"] is False
        assert total == sum(item["size_bytes"] for item in items)
        assert total > 0

    async def test_list_files_kind_filter_excludes_config(self, session):
        problem = await _problem(session)
        await _file_row(session, problem, problem_files.ADDITIONAL, "notes.md")

        items, _ = await problem_files.list_files(session, problem, problem_files.ADDITIONAL)

        assert [item["name"] for item in items] == ["notes.md"]

    async def test_files_summary_counts_config_as_testdata(self, session):
        problem = await _problem(session)
        await _file_row(session, problem, problem_files.TESTDATA, "1.in", b"abc")
        await _file_row(session, problem, problem_files.TESTDATA, "1.out", b"de")
        await _file_row(session, problem, problem_files.ADDITIONAL, "notes.md", b"f")
        # 历史遗留的未知 kind 不应让汇总崩溃，也不应被计入任何一类。
        await _file_row(session, problem, "legacy", "old.dat", b"zz")

        summary = await problem_files.files_summary(session, problem)

        config_size = len(problem_files._config_text(problem).encode("utf-8"))
        assert summary[problem_files.TESTDATA] == {"count": 3, "size_bytes": 5 + config_size}
        assert summary[problem_files.ADDITIONAL] == {"count": 1, "size_bytes": 1}

    async def test_update_limits_rewrites_config_and_problem_fields(self, session):
        problem = await _problem(
            session, judge_config="type: default\ntime: 1s\nmemory: 256m\nchecker_type: strict\n"
        )

        parsed = await problem_files.update_limits(session, problem, 4000, 131072)

        assert parsed.time_limit_ms == 4000
        assert parsed.memory_limit_kb == 131072
        assert problem.time_limit_ms == 4000
        assert problem.memory_limit_kb == 131072
        assert problem.checker_type == "strict"
        assert "time: 4s" in problem.judge_config
        assert "memory: 128m" in problem.judge_config

        await session.flush()
        await session.refresh(problem)
        assert problem.time_limit_ms == 4000
        assert problem.memory_limit_kb == 131072

    async def test_load_config_parses_existing_testdata(self, session):
        problem = await _problem(
            session, judge_config="type: default\ntime: 1s\nmemory: 256m\n"
        )
        await _file_row(session, problem, problem_files.TESTDATA, "1.in")
        await _file_row(session, problem, problem_files.TESTDATA, "1.out")

        parsed = await problem_files.load_config(session, problem)

        assert [case.input_name for case in parsed.cases] == ["1.in"]
        assert parsed.time_limit_ms == 1000
        assert parsed.memory_limit_kb == 262144

    async def test_config_response_reports_invalid_yaml_as_warning(self, session):
        problem = await _problem(session, judge_config="type: interactive\n")

        body = await problem_files.config_response(session, problem)

        assert body["yaml"] == "type: interactive\n"
        assert body["parsed"] == {}
        assert len(body["warnings"]) == 1
        assert "interactive" in body["warnings"][0]

    async def test_config_response_returns_parsed_summary(self, session):
        problem = await _problem(
            session, judge_config="type: default\ntime: 2s\nmemory: 128m\n"
        )
        await _file_row(session, problem, problem_files.TESTDATA, "1.in")
        await _file_row(session, problem, problem_files.TESTDATA, "1.out")

        body = await problem_files.config_response(session, problem)

        assert body["warnings"] == []
        assert body["parsed"]["time_limit_ms"] == 2000
        assert body["parsed"]["memory_limit_kb"] == 131072
        assert len(body["parsed"]["cases"]) == 1

    async def test_config_for_judge_falls_back_to_defaults(self):
        problem = Problem(id=uuid.uuid4(), owner_user_id=None, slug="x", time_limit_ms=1500,
                          memory_limit_kb=65536)
        problem.judge_config = None
        assert "time: 1.5s" in problem_files.config_for_judge(problem)
        problem.judge_config = "custom: yes\n"
        assert problem_files.config_for_judge(problem) == "custom: yes\n"


class TestUpload:
    async def test_put_file_writes_row_and_object(self, session):
        problem = await _problem(session)

        meta, created = await problem_files.put_file(
            session, problem, problem_files.TESTDATA, "1.in", b"1 2\n"
        )

        assert created is False
        assert meta["name"] == "1.in"
        assert meta["size_bytes"] == 4
        assert meta["sha256"] == hashlib.sha256(b"1 2\n").hexdigest()
        assert meta["content_type"] == "text/plain"
        row = await problem_files.get_row(session, problem, problem_files.TESTDATA, "1.in")
        assert row is not None
        assert await problem_files.read_file_bytes(problem, row) == b"1 2\n"
        # 显式建桶是幂等操作，重复调用不应抛错。
        await problem_files.ensure_judge_bucket()
        await problem_files.ensure_judge_bucket()

    async def test_put_config_yaml_updates_problem_instead_of_file(self, session):
        problem = await _problem(session)

        meta, created = await problem_files.put_file(
            session,
            problem,
            problem_files.TESTDATA,
            "config.yaml",
            b"type: default\ntime: 3s\nmemory: 64m\nchecker_type: strict\n",
        )
        await session.refresh(problem)

        assert created is True
        assert meta["synthetic"] is True
        assert meta["name"] == "config.yaml"
        assert problem.time_limit_ms == 3000
        assert problem.memory_limit_kb == 65536
        assert problem.checker_type == "strict"
        assert await problem_files.get_row(
            session, problem, problem_files.TESTDATA, "config.yaml"
        ) is None

    async def test_put_config_yaml_rejects_non_testdata_kind(self, session):
        problem = await _problem(session)
        with pytest.raises(FormatConfigError, match="testdata card"):
            await problem_files.put_file(
                session, problem, problem_files.ADDITIONAL, "config.yaml", b"type: default\n"
            )

    async def test_put_config_yaml_rejects_invalid_utf8(self, session):
        problem = await _problem(session)
        with pytest.raises(FormatConfigError, match="UTF-8"):
            await problem_files.put_file(
                session, problem, problem_files.TESTDATA, "config.yaml", b"\xff\xfe"
            )

    async def test_put_file_rejects_unknown_kind(self, session):
        problem = await _problem(session)
        with pytest.raises(FormatConfigError, match="unsupported file kind"):
            await problem_files.put_file(session, problem, "wrong", "1.in", b"x")

    async def test_put_file_rejects_oversized_payload(self, session, monkeypatch):
        _fake_settings(monkeypatch, judge_file_max_bytes=3)
        problem = await _problem(session)
        with pytest.raises(ValueError, match="exceeds 3 bytes"):
            await problem_files.put_file(
                session, problem, problem_files.TESTDATA, "1.in", b"1234"
            )

    async def test_put_file_rejects_duplicate_without_overwrite(self, session):
        problem = await _problem(session)
        await problem_files.put_file(
            session, problem, problem_files.TESTDATA, "1.in", b"a"
        )
        with pytest.raises(problem_files.FileExistsError, match="1.in"):
            await problem_files.put_file(
                session, problem, problem_files.TESTDATA, "1.in", b"b"
            )

    async def test_put_file_overwrite_updates_existing_row(self, session):
        problem = await _problem(session)
        await problem_files.put_file(
            session, problem, problem_files.ADDITIONAL, "notes.txt", b"old"
        )
        row_before = await problem_files.get_row(
            session, problem, problem_files.ADDITIONAL, "notes.txt"
        )

        meta, created = await problem_files.put_file(
            session, problem, problem_files.ADDITIONAL, "notes.txt", b"new content",
            overwrite=True,
        )

        assert created is False
        assert meta["size_bytes"] == 11
        assert meta["sha256"] == hashlib.sha256(b"new content").hexdigest()
        assert meta["content_type"] == "text/plain"
        row_after = await problem_files.get_row(
            session, problem, problem_files.ADDITIONAL, "notes.txt"
        )
        assert row_after.id == row_before.id
        assert await problem_files.read_file_bytes(problem, row_after) == b"new content"

    async def test_put_file_rejects_too_many_files(self, session, monkeypatch):
        monkeypatch.setattr(problem_files, "_MAX_FILES_PER_PROBLEM", 1)
        problem = await _problem(session)
        await problem_files.put_file(
            session, problem, problem_files.TESTDATA, "1.in", b"a"
        )
        with pytest.raises(ValueError, match="too many files"):
            await problem_files.put_file(
                session, problem, problem_files.TESTDATA, "2.in", b"b"
            )


class TestRenameDelete:
    async def test_rename_moves_row_and_object(self, session):
        problem = await _problem(session)
        await problem_files.put_file(
            session, problem, problem_files.TESTDATA, "1.in", b"payload"
        )

        meta = await problem_files.rename_file(
            session, problem, problem_files.TESTDATA, "1.in", "a.in"
        )

        assert meta["name"] == "a.in"
        assert await problem_files.get_row(
            session, problem, problem_files.TESTDATA, "1.in"
        ) is None
        row = await problem_files.get_row(
            session, problem, problem_files.TESTDATA, "a.in"
        )
        assert await problem_files.read_file_bytes(problem, row) == b"payload"

    async def test_rename_config_yaml_is_forbidden(self, session):
        problem = await _problem(session)
        with pytest.raises(FormatConfigError, match="cannot be renamed"):
            await problem_files.rename_file(
                session, problem, problem_files.TESTDATA, "config.yaml", "a.yaml"
            )

    async def test_rename_to_config_yaml_is_forbidden(self, session):
        problem = await _problem(session)
        await _file_row(session, problem, problem_files.TESTDATA, "1.in")
        with pytest.raises(FormatConfigError, match="renamed to config.yaml"):
            await problem_files.rename_file(
                session, problem, problem_files.TESTDATA, "1.in", "config.yaml"
            )

    async def test_rename_missing_file_raises(self, session):
        problem = await _problem(session)
        with pytest.raises(FileNotFoundError, match="missing.in"):
            await problem_files.rename_file(
                session, problem, problem_files.TESTDATA, "missing.in", "a.in"
            )

    async def test_rename_to_existing_file_raises(self, session):
        problem = await _problem(session)
        await _file_row(session, problem, problem_files.TESTDATA, "1.in")
        await _file_row(session, problem, problem_files.TESTDATA, "2.in")
        with pytest.raises(problem_files.FileExistsError, match="2.in"):
            await problem_files.rename_file(
                session, problem, problem_files.TESTDATA, "1.in", "2.in"
            )

    async def test_delete_config_yaml_resets_judge_config(self, session):
        problem = await _problem(
            session, judge_config="type: default\ntime: 5s\nchecker_type: strict\n"
        )

        await problem_files.delete_file(
            session, problem, problem_files.TESTDATA, "config.yaml"
        )
        await session.refresh(problem)

        assert problem.checker_type == "default"
        assert "time: 1s" in problem.judge_config

    async def test_delete_file_removes_row_and_object(self, session):
        problem = await _problem(session)
        await problem_files.put_file(
            session, problem, problem_files.TESTDATA, "1.in", b"payload"
        )

        await problem_files.delete_file(
            session, problem, problem_files.TESTDATA, "1.in"
        )

        assert await problem_files.get_row(
            session, problem, problem_files.TESTDATA, "1.in"
        ) is None
        storage = problem_files._storage()
        keys = await storage.list_prefix(
            problem_files.problem_prefix(problem), bucket=get_settings().judge_bucket
        )
        assert keys == []

    async def test_delete_problem_objects_removes_storage_prefix(self, session):
        problem = await _problem(session)
        await problem_files.put_file(
            session, problem, problem_files.TESTDATA, "1.in", b"payload"
        )
        await problem_files.put_file(
            session, problem, problem_files.ADDITIONAL, "notes.md", b"notes"
        )

        await problem_files.delete_problem_objects(problem)

        storage = problem_files._storage()
        assert await storage.list_prefix(
            problem_files.problem_prefix(problem), bucket=get_settings().judge_bucket
        ) == []

    async def test_delete_missing_file_raises(self, session):
        problem = await _problem(session)
        with pytest.raises(FileNotFoundError, match="missing.in"):
            await problem_files.delete_file(
                session, problem, problem_files.TESTDATA, "missing.in"
            )


class TestCopyFiles:
    async def test_copy_problem_files_copies_objects_and_rows(self, session):
        source = await _problem(session)
        target = await _problem(session)
        await problem_files.put_file(
            session, source, problem_files.TESTDATA, "1.in", b"data"
        )

        warnings = await problem_files.copy_problem_files(session, source, target)

        assert warnings == []
        rows = await problem_files.list_rows(session, target)
        assert [row.filename for row in rows] == ["1.in"]
        assert await problem_files.read_file_bytes(target, rows[0]) == b"data"

    async def test_copy_problem_files_can_skip_storage(self, session, monkeypatch):
        class _NeverCalled:
            async def copy_object(self, *args, **kwargs):
                raise AssertionError("copy_objects=False 不应访问对象存储")

        monkeypatch.setattr(problem_files, "_storage", lambda: _NeverCalled())
        source = await _problem(session)
        target = await _problem(session)
        await _file_row(session, source, problem_files.TESTDATA, "1.in")

        warnings = await problem_files.copy_problem_files(
            session, source, target, copy_objects=False
        )

        assert warnings == []
        rows = await problem_files.list_rows(session, target)
        assert [row.filename for row in rows] == ["1.in"]
        assert rows[0].object_key == problem_files.object_key(
            target, problem_files.TESTDATA, "1.in"
        )

    async def test_copy_problem_files_reports_storage_failure(self, session, monkeypatch):
        class _Broken:
            async def copy_object(self, *args, **kwargs):
                raise RuntimeError("s3 down")

        monkeypatch.setattr(problem_files, "_storage", lambda: _Broken())
        source = await _problem(session)
        target = await _problem(session)
        await _file_row(session, source, problem_files.TESTDATA, "1.in")

        warnings = await problem_files.copy_problem_files(session, source, target)

        assert warnings == ["1.in: s3 down"]
        assert await problem_files.list_rows(session, target) == []

    async def test_copy_missing_files_skips_existing_rows(self, session):
        source = await _problem(session)
        target = await _problem(session)
        await _file_row(session, source, problem_files.TESTDATA, "1.in")
        await _file_row(session, target, problem_files.TESTDATA, "1.in")

        warnings = await problem_files.copy_missing_files(session, source, target)

        assert warnings == []
        assert len(await problem_files.list_rows(session, target)) == 1

    async def test_copy_missing_files_copies_absent_rows(self, session):
        source = await _problem(session)
        target = await _problem(session)
        await problem_files.put_file(
            session, source, problem_files.TESTDATA, "1.in", b"abc"
        )

        warnings = await problem_files.copy_missing_files(session, source, target)

        assert warnings == []
        rows = await problem_files.list_rows(session, target)
        assert [row.filename for row in rows] == ["1.in"]
        assert await problem_files.read_file_bytes(target, rows[0]) == b"abc"

    async def test_copy_missing_files_reports_missing_source_object(self, session):
        source = await _problem(session)
        target = await _problem(session)
        await _file_row(session, source, problem_files.TESTDATA, "1.in")

        warnings = await problem_files.copy_missing_files(session, source, target)

        assert len(warnings) == 1
        assert warnings[0].startswith("1.in: ")
        assert await problem_files.list_rows(session, target) == []


class TestZipImport:
    async def test_import_zip_strips_root_and_applies_config(self, session):
        problem = await _problem(session)
        data = _zip_bytes(
            [
                ("data/1.in", "1 2\n"),
                ("data/1.out", "3\n"),
                ("data/config.yaml", "type: default\ntime: 2s\nmemory: 128m\n"),
            ]
        )

        result = await problem_files.import_zip(session, problem, data)
        await session.refresh(problem)

        assert sorted(result["imported"]) == ["1.in", "1.out", "config.yaml"]
        assert result["skipped"] == []
        assert result["errors"] == []
        assert problem.time_limit_ms == 2000
        assert [row.filename for row in await problem_files.list_rows(session, problem)] == [
            "1.in",
            "1.out",
        ]

    async def test_import_zip_skips_existing_files_without_overwrite(self, session):
        problem = await _problem(session)
        data = _zip_bytes([("1.in", "1 2\n"), ("1.out", "3\n")])
        await problem_files.import_zip(session, problem, data)

        second = await problem_files.import_zip(session, problem, data)

        assert second["imported"] == []
        assert sorted(second["skipped"]) == ["1.in", "1.out"]

    async def test_import_zip_overwrites_existing_files(self, session):
        problem = await _problem(session)
        await problem_files.import_zip(
            session, problem, _zip_bytes([("1.in", "old")])
        )

        result = await problem_files.import_zip(
            session, problem, _zip_bytes([("1.in", "new")]), overwrite=True
        )

        assert result["imported"] == ["1.in"]
        row = await problem_files.get_row(
            session, problem, problem_files.TESTDATA, "1.in"
        )
        assert await problem_files.read_file_bytes(problem, row) == b"new"

    async def test_import_zip_reports_invalid_config(self, session):
        problem = await _problem(session)
        result = await problem_files.import_zip(
            session, problem, _zip_bytes([("config.yaml", "type: interactive\n")])
        )
        assert result["imported"] == []
        assert len(result["errors"]) == 1
        assert result["errors"][0].startswith("config.yaml: ")

    async def test_import_zip_reports_non_utf8_config(self, session):
        problem = await _problem(session)
        result = await problem_files.import_zip(
            session, problem, _zip_bytes([("config.yaml", b"\xff\xfe\x00")])
        )
        assert result["errors"] == ["config.yaml is not UTF-8"]

    async def test_import_zip_reports_unsafe_extension_name(self, session):
        problem = await _problem(session)
        result = await problem_files.import_zip(
            session, problem, _zip_bytes([("\x01bad.in", "x")])
        )
        assert result["imported"] == []
        assert len(result["errors"]) == 1
        assert result["errors"][0].startswith("\x01bad.in: ")

    async def test_import_zip_uses_basename_of_nested_entries(self, session):
        problem = await _problem(session)
        result = await problem_files.import_zip(
            session,
            problem,
            _zip_bytes([("pkg/cases/1.in", "1"), ("pkg/cases/1.out", "2")]),
        )
        assert sorted(result["imported"]) == ["1.in", "1.out"]

    async def test_import_zip_keeps_entries_without_common_root(self, session):
        problem = await _problem(session)
        result = await problem_files.import_zip(
            session, problem, _zip_bytes([("a/1.in", "1"), ("b/1.out", "2")])
        )
        assert sorted(result["imported"]) == ["1.in", "1.out"]

    async def test_import_zip_returns_single_root_when_one_entry_is_rootless(self, session):
        problem = await _problem(session)
        result = await problem_files.import_zip(
            session, problem, _zip_bytes([("data", "raw"), ("data/1.in", "1")])
        )
        assert sorted(result["imported"]) == ["1.in", "data"]

    async def test_import_zip_skips_macos_metadata_and_directories(self, session):
        problem = await _problem(session)
        result = await problem_files.import_zip(
            session,
            problem,
            _zip_bytes(
                [
                    ("data/", ""),
                    ("__MACOSX/1.in", "junk"),
                    (".DS_Store", "junk"),
                    ("1.in", "1 2\n"),
                    ("1.out", "3\n"),
                ]
            ),
        )
        assert sorted(result["imported"]) == ["1.in", "1.out"]
        assert result["errors"] == []

    async def test_import_zip_empty_archive_is_a_noop(self, session):
        problem = await _problem(session)
        result = await problem_files.import_zip(session, problem, _zip_bytes([]))
        assert result == {"imported": [], "skipped": [], "errors": []}

    async def test_import_zip_rejects_invalid_archive(self, session):
        problem = await _problem(session)
        with pytest.raises(FormatConfigError, match="invalid zip"):
            await problem_files.import_zip(session, problem, b"not a zip")

    async def test_import_zip_rejects_oversized_archive(self, session, monkeypatch):
        _fake_settings(monkeypatch, judge_zip_max_bytes=10)
        problem = await _problem(session)
        with pytest.raises(ValueError, match="zip exceeds 10 bytes"):
            await problem_files.import_zip(session, problem, _zip_bytes([("1.in", "x" * 100)]))

    async def test_import_zip_rejects_encrypted_entry(self, session):
        problem = await _problem(session)
        data = bytearray(_zip_bytes([("1.in", "secret")]))
        # zipfile 会在写入时重写 flag_bits，因此直接翻转中央目录里的加密标记位。
        offset = data.find(b"PK\x01\x02") + 8
        data[offset] = 0x1
        with pytest.raises(FormatConfigError, match="encrypted"):
            await problem_files.import_zip(session, problem, bytes(data))

    async def test_import_zip_rejects_symlink_entry(self, session):
        problem = await _problem(session)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            info = zipfile.ZipInfo("1.in")
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "1")
        with pytest.raises(FormatConfigError, match="symlinks"):
            await problem_files.import_zip(session, problem, buffer.getvalue())

    async def test_import_zip_rejects_duplicate_entry(self, session):
        problem = await _problem(session)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("1.in", "a")
            archive.writestr("1.in", "b")
        with pytest.raises(FormatConfigError, match="duplicate zip entry"):
            await problem_files.import_zip(session, problem, buffer.getvalue())

    async def test_import_zip_rejects_path_traversal(self, session):
        problem = await _problem(session)
        with pytest.raises(FormatConfigError, match="unsafe zip entry"):
            await problem_files.import_zip(session, problem, _zip_bytes([("../evil.in", "x")]))

    async def test_import_zip_rejects_excessive_uncompressed_size(self, session, monkeypatch):
        _fake_settings(monkeypatch, judge_problem_data_max_bytes=1)
        problem = await _problem(session)
        with pytest.raises(FormatConfigError, match="uncompressed testdata"):
            await problem_files.import_zip(session, problem, _zip_bytes([("1.in", "ab")]))

    async def test_import_zip_rejects_oversized_entry(self, session, monkeypatch):
        _fake_settings(monkeypatch, judge_file_max_bytes=1)
        problem = await _problem(session)
        with pytest.raises(FormatConfigError, match="per-file size limit"):
            await problem_files.import_zip(session, problem, _zip_bytes([("1.in", "ab")]))

    async def test_import_zip_rejects_too_many_entries(self, session, monkeypatch):
        monkeypatch.setattr(problem_files, "_MAX_FILES_PER_PROBLEM", 1)
        problem = await _problem(session)
        with pytest.raises(FormatConfigError, match="too many files in zip"):
            await problem_files.import_zip(
                session, problem, _zip_bytes([("1.in", "a"), ("2.in", "b")])
            )


class TestZipExport:
    async def test_build_testdata_zip_contains_rows_and_config(self, session):
        problem = await _problem(session, slug="export-demo", judge_config="type: default\n")
        await problem_files.put_file(
            session, problem, problem_files.TESTDATA, "1.in", b"1 2\n"
        )

        stream, filename = await problem_files.build_testdata_zip(session, problem)
        try:
            with zipfile.ZipFile(stream) as archive:
                assert archive.namelist() == ["1.in", "config.yaml"]
                assert archive.read("1.in") == b"1 2\n"
                assert archive.read("config.yaml") == b"type: default\n"
        finally:
            stream.close()

        assert filename == "export-demo-testdata.zip"
