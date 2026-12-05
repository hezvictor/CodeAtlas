"""problems 与 problem_context 服务层补充测试。"""

import logging
import uuid

import pytest
from fastapi import HTTPException

from app.judge.config import default_judge_config
from app.models import Problem, ProblemFile, Submission, User
from app.schemas import ProblemCreate, ProblemUpdate
from app.services import problem_context, problems

pytestmark = pytest.mark.integration


async def _user(session, name="p") -> User:
    user = User(
        email=f"{name}-{uuid.uuid4().hex[:10]}@example.com",
        nickname=name,
        password_hash="x",
    )
    session.add(user)
    await session.flush()
    return user


def _payload(title="题目", **overrides) -> ProblemCreate:
    data = {
        "title": title,
        "difficulty": "easy",
        "tags": ["dp"],
        "statement": "statement",
        "input_description": "in",
        "output_description": "out",
        "constraints": "none",
    }
    data.update(overrides)
    return ProblemCreate(**data)


async def _file_row(session, problem, filename, kind="testdata", data=b"x"):
    row = ProblemFile(
        problem_id=problem.id,
        kind=kind,
        filename=filename,
        size_bytes=len(data),
        sha256="0" * 64,
        object_key=f"memory/{problem.id}/{filename}",
        content_type="text/plain",
    )
    session.add(row)
    await session.flush()
    return row


async def _submission(session, problem, user, status_value, kind="submit"):
    row = Submission(
        problem_id=problem.id,
        user_id=user.id,
        language="cpp17",
        code="code",
        status=status_value,
        submission_type=kind,
    )
    session.add(row)
    await session.flush()
    return row


class TestIdentifierParsing:
    def test_parse_uuid_instance(self):
        value = uuid.uuid4()
        assert problems._parse_identifier(value) == ("id", value)

    def test_parse_int_uses_display_id(self):
        assert problems._parse_identifier(7) == ("display_id", 7)

    def test_parse_uuid_string(self):
        value = uuid.uuid4()
        assert problems._parse_identifier(f"  {value}  ") == ("id", value)

    def test_parse_digit_string_uses_display_id(self):
        assert problems._parse_identifier(" 42 ") == ("display_id", 42)

    def test_parse_unknown_text_yields_no_value(self):
        assert problems._parse_identifier("not-a-problem") == ("id", None)

    async def test_get_owned_problem_accepts_display_id_and_str(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await session.flush()

        by_int = await problems.get_owned_problem(session, problem.display_id, user.id)
        by_text = await problems.get_owned_problem(
            session, str(problem.display_id), user.id
        )

        assert by_int.id == problem.id
        assert by_text.id == problem.id

    async def test_get_owned_problem_rejects_unparseable_identifier(self, session):
        user = await _user(session)
        with pytest.raises(HTTPException) as error:
            await problems.get_owned_problem(session, "abc", user.id)
        assert error.value.status_code == 404
        assert error.value.detail == "Problem not found"

    async def test_get_owned_problem_rejects_unknown_uuid(self, session):
        user = await _user(session)
        with pytest.raises(HTTPException) as error:
            await problems.get_owned_problem(session, uuid.uuid4(), user.id)
        assert error.value.status_code == 404


class TestDetailAndSearch:
    async def test_problem_detail_counts_submissions_and_files(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await _file_row(session, problem, "1.in")
        await _submission(session, problem, user, 1)
        await _submission(session, problem, user, 2)
        await _submission(session, problem, user, 1, kind="run")
        await session.flush()
        await session.refresh(problem)

        detail = await problems.problem_detail(session, problem)

        assert detail.n_submit == 2
        assert detail.n_accept == 1
        assert detail.solved is True
        assert detail.files_summary["testdata"].count == 2
        assert detail.title == "题目"

    async def test_search_status_filters_solved_attempted_unsolved(self, session):
        user = await _user(session)
        solved = await problems.create_problem(session, user.id, _payload("Solved"))
        attempted = await problems.create_problem(session, user.id, _payload("Attempted"))
        await problems.create_problem(session, user.id, _payload("Untouched"))
        await _submission(session, solved, user, 1)
        await _submission(session, attempted, user, 2)
        await session.flush()

        solved_page = await problems.search_problems(session, user.id, status="solved")
        attempted_page = await problems.search_problems(session, user.id, status="attempted")
        unsolved_page = await problems.search_problems(session, user.id, status="unsolved")

        assert [item.title for item in solved_page.items] == ["Solved"]
        assert solved_page.items[0].solved is True
        assert [item.title for item in attempted_page.items] == ["Attempted"]
        assert attempted_page.items[0].solved is False
        assert [item.title for item in unsolved_page.items] == ["Untouched"]

    async def test_search_status_ignores_run_submissions(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload("OnlyRun"))
        await _submission(session, problem, user, 1, kind="run")
        await session.flush()

        unsolved_page = await problems.search_problems(session, user.id, status="unsolved")

        assert [item.title for item in unsolved_page.items] == ["OnlyRun"]

    async def test_search_filters_by_query_difficulty_tag_and_plain_status(self, session):
        user = await _user(session)
        await problems.create_problem(
            session, user.id, _payload("Alpha", difficulty="easy", tags=["dp"])
        )
        await problems.create_problem(
            session, user.id, _payload("Beta", difficulty="hard", tags=["graph"])
        )
        await session.flush()

        by_query = await problems.search_problems(session, user.id, query="  alph  ")
        by_difficulty = await problems.search_problems(session, user.id, difficulty="hard")
        by_tag = await problems.search_problems(session, user.id, tag="graph")
        plain = await problems.search_problems(session, user.id, status=None)

        assert [item.title for item in by_query.items] == ["Alpha"]
        assert [item.title for item in by_difficulty.items] == ["Beta"]
        assert [item.title for item in by_tag.items] == ["Beta"]
        assert plain.total == 2


class TestConfigApply:
    async def test_update_with_yaml_only_reparses_config(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await _file_row(session, problem, "1.in")
        await _file_row(session, problem, "1.out")

        updated = await problems.update_problem(
            session,
            problem,
            ProblemUpdate(
                judge_config="type: default\ntime: 2s\nmemory: 128m\nchecker_type: strict\n"
            ),
        )
        await session.flush()

        assert updated.time_limit_ms == 2000
        assert updated.memory_limit_kb == 131072
        assert updated.checker_type == "strict"
        assert "time: 2s" in updated.judge_config

    async def test_update_with_yaml_and_limits_applies_both(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await _file_row(session, problem, "1.in")
        await _file_row(session, problem, "1.out")

        updated = await problems.update_problem(
            session,
            problem,
            ProblemUpdate(
                judge_config="type: default\ntime: 1s\nmemory: 256m\n",
                time_limit_ms=5000,
                memory_limit_kb=65536,
            ),
        )

        assert updated.time_limit_ms == 5000
        assert updated.memory_limit_kb == 65536
        assert "time: 5s" in updated.judge_config
        assert "memory: 64m" in updated.judge_config

    async def test_update_with_limits_only_uses_update_limits(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await session.flush()

        updated = await problems.update_problem(
            session, problem, ProblemUpdate(time_limit_ms=3000)
        )
        await session.flush()

        assert updated.time_limit_ms == 3000
        assert "time: 3s" in updated.judge_config
        assert updated.memory_limit_kb == 262144

    async def test_update_scalar_fields_only_skips_config_apply(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await session.flush()

        updated = await problems.update_problem(
            session, problem, ProblemUpdate(title="新标题", tags=["math"])
        )

        assert updated.title == "新标题"
        assert updated.tags == ["math"]
        assert updated.time_limit_ms == 1000
        assert "time: 1s" in updated.judge_config

    async def test_apply_config_without_yaml_or_limits_is_a_noop(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await session.flush()
        before = (problem.time_limit_ms, problem.memory_limit_kb, problem.judge_config)

        await problems._apply_config(
            session, problem, None, time_limit_ms=None, memory_limit_kb=None
        )

        assert (problem.time_limit_ms, problem.memory_limit_kb, problem.judge_config) == before

    async def test_create_problem_never_leaves_empty_judge_config(
        self, session, monkeypatch
    ):
        """兜底分支：正常 payload 必带时间/内存，_apply_config 一定会写入配置。

        这里 stub 掉 _apply_config 来验证兜底逻辑本身，避免出现空配置落库。
        """
        async def _noop(*args, **kwargs):
            return None

        monkeypatch.setattr(problems, "_apply_config", _noop)
        user = await _user(session)

        problem = await problems.create_problem(session, user.id, _payload())
        await session.flush()

        assert problem.judge_config
        assert problem.judge_config == default_judge_config(
            problem.time_limit_ms, problem.memory_limit_kb
        )


class TestCopyAndClone:
    async def test_copy_problem_truncates_overlong_title(self, session):
        user = await _user(session)
        source = await problems.create_problem(
            session, user.id, _payload("甲" * 200)
        )
        await session.flush()

        target = await problems.copy_problem(session, source, user.id)
        await session.flush()

        assert len(target.title) == 200
        assert target.title == "甲" * 199 + "…"
        assert target.slug.startswith("copy-")
        assert target.owner_user_id == user.id
        assert target != source

    async def test_copy_problem_logs_storage_warnings(self, session, monkeypatch, caplog):
        class _Broken:
            async def copy_object(self, *args, **kwargs):
                raise RuntimeError("s3 down")

        monkeypatch.setattr(problems.problem_files, "_storage", lambda: _Broken())
        user = await _user(session)
        source = await problems.create_problem(session, user.id, _payload())
        await _file_row(session, source, "1.in")
        await session.flush()

        with caplog.at_level(logging.WARNING):
            target = await problems.copy_problem(session, source, user.id)
        await session.flush()

        assert target.id != source.id
        assert any("copy problem file failed" in record.message for record in caplog.records)
        assert await problems.problem_file_rows(session, target) == []

    async def test_clone_system_problems_logs_copy_failures(self, session, monkeypatch, caplog):
        async def _boom(*args, **kwargs):
            raise RuntimeError("copy failed")

        monkeypatch.setattr(problems.problem_files, "copy_problem_files", _boom)
        user = await _user(session)

        with caplog.at_level(logging.ERROR):
            cloned = await problems.clone_system_problems(session, user.id)

        assert len(cloned) == 5
        assert all(item.owner_user_id == user.id for item in cloned)
        assert any("failed to clone testdata" in record.message for record in caplog.records)

    async def test_problem_file_rows_returns_owner_rows(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await _file_row(session, problem, "1.out")
        await _file_row(session, problem, "1.in")
        await session.flush()

        rows = await problems.problem_file_rows(session, problem)

        assert [row.filename for row in rows] == ["1.in", "1.out"]

    async def test_delete_problem_removes_row(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await _file_row(session, problem, "1.in")
        await session.flush()

        await problems.delete_problem(session, problem)
        await session.commit()

        assert await session.get(Problem, problem.id) is None

    async def test_problem_facets_are_sorted_per_user(self, session):
        user = await _user(session)
        other = await _user(session)
        await problems.create_problem(
            session, user.id, _payload("A", difficulty="hard", tags=["z", "a"])
        )
        await problems.create_problem(
            session, user.id, _payload("B", difficulty="easy", tags=["a"])
        )
        await problems.create_problem(
            session, other.id, _payload("C", difficulty="medium", tags=["secret"])
        )
        await session.flush()

        facets = await problems.problem_facets(session, user.id)

        assert facets.difficulties == ["easy", "hard"]
        assert facets.tags == ["a", "z"]


class TestProblemContextHelpers:
    def test_message_metadata_defaults_mode(self):
        message = type(
            "M", (), {"problem_id": None, "mode": None, "solution_language": None}
        )()
        assert problem_context.message_context_metadata(message) == {
            "problem_id": None,
            "mode": "normal",
            "solution_language": None,
        }

    def test_validate_rejects_language_for_analysis(self):
        with pytest.raises(ValueError, match="ACM analysis"):
            problem_context.validate_chat_context("acm_analysis", None, "cpp17")

    def test_validate_solution_requires_supported_language(self):
        with pytest.raises(ValueError, match="ACM solution"):
            problem_context.validate_chat_context("acm_solution", None, "rust")

    def test_validate_normal_rejects_language(self):
        with pytest.raises(ValueError, match="Normal mode"):
            problem_context.validate_chat_context("normal", None, "cpp17")

    def test_validate_accepts_solution_with_supported_language(self):
        problem_id = uuid.uuid4()
        assert problem_context.validate_chat_context(
            "acm_solution", problem_id, "python"
        ) == (problem_id, "python")

    def test_format_problem_context_is_empty_without_problem(self):
        assert problem_context.format_problem_context(None) == ""

    def test_format_problem_context_contains_examples_and_tags(self):
        problem = Problem(
            id=uuid.uuid4(),
            owner_user_id=None,
            slug="fmt",
            title="标题",
            difficulty="easy",
            tags=["a", "b"],
            statement="描述",
            input_description="输入",
            output_description="输出",
            examples=[{"input": "1", "output": "2"}],
            constraints="约束",
        )

        text = problem_context.format_problem_context(problem)

        assert "题库题目：标题" in text
        assert "题目标签：a、b" in text
        assert "示例输入：1" in text
        assert "示例输出：2" in text


class TestProblemContextService:
    async def test_resolve_without_problem_returns_none(self, session):
        user = await _user(session)
        assert await problem_context.resolve_problem_context(session, None, user.id) is None

    async def test_resolve_returns_owned_problem(self, session):
        user = await _user(session)
        problem = await problems.create_problem(session, user.id, _payload())
        await session.flush()

        resolved = await problem_context.resolve_problem_context(
            session, problem.id, user.id
        )

        assert resolved is not None
        assert resolved.id == problem.id

    async def test_resolve_rejects_foreign_problem(self, session):
        owner = await _user(session)
        stranger = await _user(session)
        problem = await problems.create_problem(session, owner.id, _payload())
        await session.flush()

        with pytest.raises(HTTPException) as error:
            await problem_context.resolve_problem_context(
                session, problem.id, stranger.id
            )
        assert error.value.status_code == 404
