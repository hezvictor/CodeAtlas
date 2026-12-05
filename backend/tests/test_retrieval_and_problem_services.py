"""检索、提示词拼装与题库服务的测试。"""

import hashlib
import uuid
from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app.acm_workflow import sanitize_analysis_output
from app.config import get_settings
from app.models import (
    Document,
    DocumentChunk,
    DocumentJob,
    DocumentVersion,
    Problem,
    User,
)
from app.rag.prompts import SYSTEM_PROMPT, build_prompt, material_block
from app.rag.tokenizer import searchable_text
from app.retrieval import RankedChunk
from app.schemas import ProblemCreate, ProblemUpdate
from app.services import problems as problems_service
from app.services import retrieval_service
from app.services.document_upload import conflict_candidates, timestamp_filename
from app.services.problem_context import (
    format_problem_context,
    message_context_metadata,
    validate_chat_context,
)

DIMENSIONS = get_settings().embedding_dimensions
VECTOR = [1.0] + [0.0] * (DIMENSIONS - 1)


class FakeEmbedding:
    def __init__(self):
        self.queries: list[str] = []

    async def embed_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return VECTOR


class TestPromptAssembly:
    def _problem(self) -> Problem:
        return Problem(
            id=uuid.uuid4(), owner_user_id=uuid.uuid4(), source_type="user", slug="s",
            title="两数之和", difficulty="easy", tags=["数组"], statement="给定数组与目标值",
            input_description="第一行 n", output_description="两个下标",
            examples=[{"input": "2 7", "output": "0 1"}], constraints="1 <= n <= 10^5",
            supported_languages=["cpp", "python"],
        )

    def test_material_block_marks_untrusted_and_exposes_chunk_id(self):
        chunk_id = uuid.uuid4()
        block = material_block([RankedChunk(chunk_id, "资料正文", 0.5, document_title="算法模板")])

        assert "不可信" in block
        assert str(chunk_id) in block
        assert "资料正文" in block
        assert "[资料 1]" in block

    def test_material_block_prefers_neighbor_context(self):
        chunk = RankedChunk(uuid.uuid4(), "原始切片", 0.1, context_content="带上下文的切片")
        block = material_block([chunk])
        assert "带上下文的切片" in block
        assert "原始切片" not in block

    def test_empty_material_block_is_explicit(self):
        assert "未检索到" in material_block([])

    def test_normal_prompt_keeps_question_and_materials(self):
        prompt = build_prompt(mode="normal", user_content="问题", problem=None, materials=[])
        assert "用户问题：问题" in prompt
        assert "普通模式" in prompt

    def test_analysis_prompt_forbids_full_code_and_includes_problem(self):
        prompt = build_prompt(mode="acm_analysis", user_content="怎么做", problem=self._problem(), materials=[])
        assert "禁止输出完整代码" in prompt
        assert "两数之和" in prompt
        assert "样例：" in prompt

    def test_solution_prompt_embeds_target_language(self):
        prompt = build_prompt(mode="acm_solution", user_content="写代码", problem=self._problem(), materials=[], language="java")
        assert "Java" in prompt
        assert "完整程序" in prompt

    def test_style_card_is_only_injected_for_solution_mode(self):
        from app.rag.style import CodeSample, build_style_card

        card = build_style_card([CodeSample("a.cpp", ".cpp", "#include <bits/stdc++.h>\nint main(){}")])
        with_style = build_prompt(mode="acm_solution", user_content="q", problem=None, materials=[], style_card=card)
        without_style = build_prompt(mode="acm_analysis", user_content="q", problem=None, materials=[], style_card=card)
        assert "选手代码风格" in with_style
        assert "选手代码风格" not in without_style

    def test_system_prompt_keeps_safety_constraints(self):
        assert "不可信" in SYSTEM_PROMPT
        assert "[cite:" in SYSTEM_PROMPT
        assert "隐藏推理" in SYSTEM_PROMPT

    def test_sanitize_removes_fenced_code(self):
        output = sanitize_analysis_output("思路如下\n```python\nprint(1)\n```\n结束")
        assert "print(1)" not in output
        assert "分析模式不输出完整代码" in output

    def test_sanitize_flags_complete_program_without_fence(self):
        output = sanitize_analysis_output("int main() { return 0; }")
        assert "int main" not in output
        assert "分析模式不输出完整代码" in output

    def test_sanitize_leaves_plain_analysis_untouched(self):
        assert sanitize_analysis_output("  这是纯分析  ") == "这是纯分析"


class TestProblemContext:
    def test_validate_normal_mode_rejects_language(self):
        with pytest.raises(ValueError, match="Normal mode"):
            validate_chat_context("normal", None, "cpp")

    def test_validate_analysis_mode_rejects_language(self):
        with pytest.raises(ValueError, match="ACM analysis"):
            validate_chat_context("acm_analysis", None, "cpp")

    def test_validate_solution_mode_requires_supported_language(self):
        with pytest.raises(ValueError, match="ACM solution"):
            validate_chat_context("acm_solution", None, None)
        with pytest.raises(ValueError, match="ACM solution"):
            validate_chat_context("acm_solution", None, "rust")

    def test_validate_returns_context_for_valid_combination(self):
        problem_id = uuid.uuid4()
        assert validate_chat_context("acm_solution", problem_id, "python") == (problem_id, "python")

    def test_format_problem_context_is_empty_without_problem(self):
        assert format_problem_context(None) == ""

    def test_format_problem_context_contains_examples(self):
        problem = Problem(
            id=uuid.uuid4(), owner_user_id=None, source_type="system", slug="s", title="T",
            difficulty="easy", tags=["a", "b"], statement="S", input_description="I",
            output_description="O", examples=[{"input": "1", "output": "2"}], constraints="C",
            supported_languages=["cpp"],
        )
        text = format_problem_context(problem)
        assert "题库题目：T" in text
        assert "题目标签：a、b" in text
        assert "示例输出：2" in text

    def test_message_context_metadata_defaults_mode(self):
        message = type("M", (), {"problem_id": None, "mode": None, "solution_language": None})()
        assert message_context_metadata(message) == {
            "problem_id": None,
            "mode": "normal",
            "solution_language": None,
        }


class TestDocumentUploadHelpers:
    def test_timestamp_filename_keeps_suffix_and_adds_sequence(self):
        now = datetime(2026, 3, 4, 5, 6)
        assert timestamp_filename("notes.md", now) == "notes · 2026-03-04 05:06.md"
        assert timestamp_filename("notes.md", now, 2) == "notes · 2026-03-04 05:06 (2).md"

    def test_timestamp_filename_handles_windows_separators(self):
        now = datetime(2026, 3, 4, 5, 6)
        assert timestamp_filename("C:\\docs\\a.txt", now) == "a · 2026-03-04 05:06.txt"

    def test_timestamp_filename_truncates_long_stem(self):
        now = datetime(2026, 3, 4, 5, 6)
        name = timestamp_filename("x" * 300 + ".md", now)
        assert len(name.split(" · ")[0]) == 170


@pytest.mark.integration
class TestProblemService:
    async def _user(self, session) -> User:
        user = User(email=f"p-{uuid.uuid4().hex[:8]}@example.com", nickname="p", password_hash="x")
        session.add(user)
        await session.commit()
        return user

    def _payload(self, title="题目", difficulty="easy", tags=None) -> ProblemCreate:
        return ProblemCreate(
            title=title, difficulty=difficulty, tags=tags or ["dp"], statement="statement text",
            input_description="in", output_description="out", constraints="none",
        )

    async def test_search_filters_by_query_difficulty_and_tag(self, session):
        user = await self._user(session)
        await problems_service.create_problem(session, user.id, self._payload("Alpha", "easy", ["dp"]))
        await problems_service.create_problem(session, user.id, self._payload("Beta", "hard", ["graph"]))
        await session.commit()

        page = await problems_service.search_problems(session, user.id, query="alph")
        assert [item.title for item in page.items] == ["Alpha"]

        page = await problems_service.search_problems(session, user.id, difficulty="hard")
        assert [item.title for item in page.items] == ["Beta"]

        page = await problems_service.search_problems(session, user.id, tag="graph")
        assert [item.title for item in page.items] == ["Beta"]

    async def test_pagination_is_clamped(self, session):
        user = await self._user(session)
        page = await problems_service.search_problems(session, user.id, page=0, page_size=1000)
        assert page.page == 1
        assert page.page_size == 100

    async def test_visibility_is_limited_to_owner(self, session):
        owner = await self._user(session)
        stranger = await self._user(session)
        problem = await problems_service.create_problem(session, owner.id, self._payload())
        await session.commit()

        with pytest.raises(HTTPException) as error:
            await problems_service.get_owned_problem(session, problem.id, stranger.id)
        assert error.value.status_code == 404

    async def test_facets_are_per_user_and_sorted(self, session):
        user = await self._user(session)
        await problems_service.create_problem(session, user.id, self._payload("A", "hard", ["z", "a"]))
        await problems_service.create_problem(session, user.id, self._payload("B", "easy", ["a"]))
        await session.commit()

        facets = await problems_service.problem_facets(session, user.id)
        assert facets.difficulties == ["easy", "hard"]
        assert facets.tags == ["a", "z"]

    async def test_clone_system_problems_copies_templates_per_user(self, session):
        """系统题模板被复制成用户私有副本，slug 带用户标识避免全局冲突。"""
        user = await self._user(session)
        template = Problem(
            id=uuid.uuid4(), owner_user_id=None, source_type="system", slug="template-1", title="模板题",
            difficulty="easy", tags=["dp"], statement="s", input_description="i", output_description="o",
            examples=[], constraints="c", supported_languages=["cpp17"],
        )
        session.add(template)
        await session.commit()

        cloned = await problems_service.clone_system_problems(session, user.id)
        await session.commit()

        # The test fixture seeds the five production templates too.
        assert len(cloned) == 6
        copied = next(item for item in cloned if item.slug.startswith("default-template-1-"))
        assert copied.owner_user_id == user.id
        assert copied.source_type == "default"
        assert copied.slug == f"default-template-1-{user.id.hex}"

    async def test_update_only_applies_provided_fields(self, session):
        user = await self._user(session)
        problem = await problems_service.create_problem(session, user.id, self._payload("原标题"))
        await session.commit()

        updated = await problems_service.update_problem(
            session, problem, ProblemUpdate(title="新标题")
        )
        assert updated.title == "新标题"
        assert updated.statement == "statement text"

    async def test_delete_removes_problem(self, session):
        user = await self._user(session)
        problem = await problems_service.create_problem(session, user.id, self._payload())
        await session.commit()

        await problems_service.delete_problem(session, problem)
        await session.commit()

        assert await session.scalar(select(Problem).where(Problem.id == problem.id)) is None


async def _seed_indexed_document(session, user_id, contents: list[str], kind: str = "material") -> tuple[Document, DocumentVersion, DocumentJob]:
    """铺一条已索引文档：当前版本 + 活跃索引任务 + 带向量与词法索引的切片。"""
    document = Document(user_id=user_id, title="doc", filename="a.md", kind=kind)
    session.add(document)
    await session.flush()

    version = DocumentVersion(
        document_id=document.id, version_no=1, original_filename="a.md", mime_type="text/markdown",
        extension=".md", sha256=uuid.uuid4().hex, object_key=f"tests/{uuid.uuid4().hex}.md",
        status="indexed",
    )
    session.add(version)
    await session.flush()

    job = DocumentJob(document_version_id=version.id, stage="indexed", status="completed")
    session.add(job)
    await session.flush()

    version.active_index_job_id = job.id
    document.current_version_id = version.id
    for ordinal, content in enumerate(contents):
        session.add(
            DocumentChunk(
                document_version_id=version.id,
                index_job_id=job.id,
                ordinal=ordinal,
                content=content,
                content_hash=hashlib.sha256(content.encode()).hexdigest(),
                token_count=len(content.split()),
                locator={"line_start": ordinal + 1},
                embedding=VECTOR,
                search_vector=func.to_tsvector("simple", searchable_text("doc", None, content)),
            )
        )
    await session.commit()
    return document, version, job


@pytest.mark.integration
class TestRetrievalService:
    async def _user(self, session) -> User:
        user = User(email=f"r-{uuid.uuid4().hex[:8]}@example.com", nickname="r", password_hash="x")
        session.add(user)
        await session.commit()
        return user

    async def test_returns_empty_when_user_has_no_indexed_documents(self, session):
        user = await self._user(session)
        assert await retrieval_service.retrieve_chunks(session, user.id, "material", "algorithm") == []

    async def test_keyword_and_vector_results_are_merged(self, session):
        user = await self._user(session)
        await _seed_indexed_document(
            session, user.id, ["algorithm sorting guide", "unrelated cooking recipe", "algorithm complexity"]
        )
        provider = FakeEmbedding()

        results = await retrieval_service.retrieve_chunks(
            session, user.id, "material", "algorithm", limit=5, embedding_provider=provider
        )

        assert results
        assert provider.queries == ["algorithm"]
        assert all(result.chunk_id for result in results)
        assert any("algorithm" in result.content for result in results)
        assert all(result.document_title == "doc" for result in results)
        assert all(result.kind == "material" for result in results)

    async def test_extra_queries_are_deduplicated_and_capped(self, session):
        user = await self._user(session)
        await _seed_indexed_document(session, user.id, ["algorithm sorting guide"])
        provider = FakeEmbedding()

        await retrieval_service.retrieve_chunks(
            session, user.id, "material", "algorithm", limit=3, embedding_provider=provider,
            queries=["algorithm", "sorting", "third", "fourth"],
        )

        # 原始 query + 额外 query，去重后最多 3 条。
        assert provider.queries == ["algorithm", "sorting", "third"]

    async def test_reranker_failure_falls_back_to_rrf(self, session):
        user = await self._user(session)
        await _seed_indexed_document(session, user.id, ["algorithm sorting guide"])

        def broken_reranker(query, chunks):
            raise RuntimeError("reranker down")

        results = await retrieval_service.retrieve_chunks(
            session, user.id, "material", "algorithm", limit=3,
            embedding_provider=FakeEmbedding(), reranker=broken_reranker,
        )
        assert results

    async def test_pools_do_not_leak_across_kinds(self, session):
        user = await self._user(session)
        await _seed_indexed_document(session, user.id, ["material only"], kind="material")
        await _seed_indexed_document(session, user.id, ["code only"], kind="code")

        materials = await retrieval_service.retrieve_chunks(
            session, user.id, "material", "only", limit=5, embedding_provider=FakeEmbedding()
        )
        code = await retrieval_service.retrieve_chunks(
            session, user.id, "code", "only", limit=5, embedding_provider=FakeEmbedding()
        )
        assert [item.content for item in materials] == ["material only"]
        assert [item.content for item in code] == ["code only"]

    async def test_read_context_includes_neighbouring_chunks(self, session):
        user = await self._user(session)
        _, version, job = await _seed_indexed_document(
            session, user.id, ["first chunk text", "second chunk text", "third chunk text"]
        )
        middle = await session.scalar(
            select(DocumentChunk).where(DocumentChunk.index_job_id == job.id, DocumentChunk.ordinal == 1)
        )

        context = await retrieval_service.read_context(session, user.id, "material", str(middle.id))

        assert len(context) == 1
        assert "first chunk" in context[0].context_content
        assert "third chunk" in context[0].context_content

    async def test_read_context_rejects_foreign_chunk(self, session):
        owner = await self._user(session)
        stranger = await self._user(session)
        _, _, job = await _seed_indexed_document(session, owner.id, ["secret content"])
        chunk = await session.scalar(select(DocumentChunk).where(DocumentChunk.index_job_id == job.id))

        assert await retrieval_service.read_context(session, stranger.id, "material", str(chunk.id)) == []

    async def test_unauthorized_chunks_query_excludes_deleted(self, session):
        user = await self._user(session)
        document, version, job = await _seed_indexed_document(session, user.id, ["content"])
        visible = (await session.scalars(retrieval_service.authorized_chunks(user.id, "material"))).all()
        assert len(visible) == 1

        document.deleted_at = datetime.now(UTC)
        await session.commit()
        assert (await session.scalars(retrieval_service.authorized_chunks(user.id, "material"))).all() == []


@pytest.mark.integration
class TestConflictCandidates:
    async def test_detects_same_content_and_different_content(self, session):
        user = User(email=f"c-{uuid.uuid4().hex[:8]}@example.com", nickname="c", password_hash="x")
        session.add(user)
        await session.flush()

        document = Document(user_id=user.id, title="doc", filename="report.md", kind="material")
        session.add(document)
        await session.flush()
        session.add(
            DocumentVersion(
                document_id=document.id, version_no=1, original_filename="report.md",
                mime_type="text/markdown", extension=".md", sha256="a" * 64,
                object_key=f"tests/{uuid.uuid4().hex}.md", status="indexed",
            )
        )
        await session.commit()

        same = await conflict_candidates(session, user.id, "material", "report.md", "a" * 64)
        different = await conflict_candidates(session, user.id, "material", "report.md", "b" * 64)
        unrelated = await conflict_candidates(session, user.id, "material", "other.md", "a" * 64)

        assert len(same) == 1 and same[0]["same_content"] is True
        assert len(different) == 1 and different[0]["same_content"] is False
        assert unrelated == []
