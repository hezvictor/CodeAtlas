"""临时上下文解析、Redis 上下文存储与隐私闸门的补充测试。"""

import asyncio
import random
import uuid
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

import fakeredis.aioredis
import pytest
from docx import Document as WordDocument
from redis.exceptions import WatchError

from app.temporary import parsing as parsing_module
from app.temporary import privacy as privacy_module
from app.temporary.context import TemporaryContextStore
from app.temporary.parsing import parse_temporary
from app.temporary.privacy import quote_budget, validate_answer, validate_answer_async


class _FlakyPipeline:
    """包装真实 pipeline：在指定次数内让 get 抛 WatchError，模拟并发写冲突。"""

    def __init__(self, pipeline, controller):
        self._pipeline = pipeline
        self._controller = controller

    async def __aenter__(self):
        await self._pipeline.__aenter__()
        return self

    async def __aexit__(self, *args):
        return await self._pipeline.__aexit__(*args)

    def __getattr__(self, name):
        return getattr(self._pipeline, name)

    async def watch(self, *args, **kwargs):
        return await self._pipeline.watch(*args, **kwargs)

    async def get(self, *args, **kwargs):
        if self._controller.remaining > 0:
            self._controller.remaining -= 1
            raise WatchError()
        return await self._pipeline.get(*args, **kwargs)


class _FlakyRedis:
    def __init__(self, redis, failures: int):
        self._redis = redis
        self.remaining = failures
        self.pipeline_calls = 0

    def pipeline(self, *args, **kwargs):
        self.pipeline_calls += 1
        return _FlakyPipeline(self._redis.pipeline(*args, **kwargs), self)

    def __getattr__(self, name):
        return getattr(self._redis, name)


class TestTemporaryParsingDocx:
    def test_docx_text_is_extracted(self):
        """合法 docx 走 XML 结构校验后由 docx 解析器取正文。"""
        document = WordDocument()
        document.add_paragraph("临时资料正文")
        buffer = BytesIO()
        document.save(buffer)

        assert "临时资料正文" in parse_temporary("note.docx", buffer.getvalue())

    def test_embedded_drawing_is_rejected(self):
        """docx 中的图片/公式/嵌入对象超出纯文本解析能力，必须拒绝而不是静默丢内容。"""
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            archive.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:drawing/></w:r></w:p></w:body></w:document>",
            )

        with pytest.raises(ValueError, match="TEMPORARY_UNSUPPORTED_EMBEDDED_CONTENT"):
            parse_temporary("picture.docx", buffer.getvalue())

    def test_decompressed_size_bomb_is_rejected(self, monkeypatch):
        """解压后超过 100MB 的 docx 在解压前就被拒绝。"""

        class FakeArchive:
            def __init__(self, *_args, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def infolist(self):
                return [SimpleNamespace(file_size=101 * 1024 * 1024)]

            def namelist(self):
                return []

        monkeypatch.setattr(parsing_module, "ZipFile", FakeArchive)
        with pytest.raises(ValueError, match="TEMPORARY_DECOMPRESSED_SIZE_EXCEEDED"):
            parse_temporary("bomb.docx", b"fake")


@pytest.fixture
async def redis():
    client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


class TestTemporaryContextWatchRetry:
    async def test_watch_conflict_is_retried_then_succeeds(self, redis):
        """乐观锁冲突后应重试，最终写入成功。"""
        flaky = _FlakyRedis(redis, failures=1)
        store = TemporaryContextStore(flaky)

        created = await store.add("u", "c", "a.md", "hello", ".md")

        assert created["characters"] == 5
        assert flaky.pipeline_calls >= 2
        assert (await store.files("u", "c"))[0]["id"] == created["id"]

    async def test_persistent_watch_conflict_reports_busy(self, redis):
        """连续 8 次冲突后返回明确错误，不能无限重试拖住请求。"""
        flaky = _FlakyRedis(redis, failures=8)
        store = TemporaryContextStore(flaky)

        with pytest.raises(ValueError, match="TEMPORARY_CONTEXT_BUSY"):
            await store.add("u", "c", "a.md", "hello", ".md")


def _unique_tokens(count: int, size: int = 8, seed: int = 2026) -> list[str]:
    rng = random.Random(seed)
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    seen: set[str] = set()
    tokens: list[str] = []
    while len(tokens) < count:
        token = "".join(rng.choice(alphabet) for _ in range(size))
        if token not in seen:
            seen.add(token)
            tokens.append(token)
    return tokens


class TestPrivacyGateBranches:
    def test_short_source_is_not_treated_as_copy(self):
        """短于 8 个字符的资料无法构成整块复制，直接放行。"""
        assert validate_answer("好的", [{"text": "abc", "filename": "a.md", "id": "x"}], []) is None

    def test_fragmented_ordered_excerpts_exceed_quote_budget(self):
        """把原文拆成多个有序小段也不能绕过额度：累计匹配超限即拒绝。"""
        tokens = _unique_tokens(60)
        source = "".join(tokens)
        answer = "|".join(tokens[index] for index in range(0, 60, 2))
        assert quote_budget(len(source)) < 8 * 30

        with pytest.raises(ValueError, match="TEMPORARY_QUOTE_LIMIT"):
            validate_answer(answer, [{"text": source, "filename": "a.md", "id": "x"}], [])

    def test_total_across_files_is_capped(self):
        """单文件都没超额，但一次回答里跨多个文件的引用总量仍受全局上限约束。"""
        files = []
        excerpts = []
        for index in range(3):
            tokens = _unique_tokens(250, seed=1000 + index)
            source = "".join(tokens)
            budget = quote_budget(len(source))
            assert budget == 200
            excerpt = source[:budget]
            files.append({
                "text": source,
                "filename": f"doc-{uuid.uuid4().hex}.md",
                "id": f"file-{uuid.uuid4().hex}",
            })
            excerpts.append(excerpt)

        answer = "".join(excerpts)

        with pytest.raises(ValueError, match="TEMPORARY_QUOTE_LIMIT"):
            validate_answer(answer, files, [])

    async def test_timeout_is_rejected_with_safe_error(self, monkeypatch):
        """匹配超时必须被转换成隐私拒绝，而不是让慢请求绕过闸门。"""
        class FakeAsyncio:
            @staticmethod
            def to_thread(function):
                async def _never():
                    function()

                return _never()

            @staticmethod
            async def wait_for(coroutine, timeout):
                coroutine.close()
                raise TimeoutError

        monkeypatch.setattr(privacy_module, "asyncio", FakeAsyncio)

        with pytest.raises(ValueError, match="TEMPORARY_QUOTE_LIMIT"):
            await validate_answer_async("回答", [], [])


def test_timeout_error_is_builtin_timeout():
    """asyncio.wait_for 超时抛的是内置 TimeoutError，隐私模块按此捕获。"""
    assert asyncio.TimeoutError is TimeoutError
