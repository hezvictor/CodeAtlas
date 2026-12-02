"""临时上下文（非持久 Redis）与隐私闸门的单元测试。"""


import fakeredis.aioredis
import pytest

from app.config import Settings
from app.temporary import parsing as parsing_module
from app.temporary.context import TemporaryContextStore
from app.temporary.parsing import parse_temporary
from app.temporary.privacy import (
    MAX_QUOTE_CHARS,
    quote_budget,
    validate_answer,
)


class TestQuoteBudget:
    def test_empty_source_has_no_allowance(self):
        assert quote_budget(0) == 0

    def test_short_source_gets_minimum_allowance(self):
        """很短的笔记也要允许引用几个字，否则任何回答都会失败。"""
        assert quote_budget(10) == 8

    def test_medium_source_uses_ten_percent(self):
        assert quote_budget(2000) == 200

    def test_long_source_is_capped(self):
        assert quote_budget(10_000_000) == MAX_QUOTE_CHARS

    def test_never_exceeds_half_of_short_source(self):
        assert quote_budget(100) == 50


class TestValidateAnswer:
    def test_clean_answer_is_allowed(self):
        validate_answer("这是一段完全独立的解释，没有照抄原文。", [{"text": "原始资料内容在这里", "filename": "a.md", "id": "x"}], [])

    def test_filename_leak_is_rejected(self):
        """答案里出现临时文件名会把它持久化进聊天记录。"""
        with pytest.raises(ValueError, match="TEMPORARY_METADATA_PERSISTENCE"):
            validate_answer("参见笔记.md", [{"text": "内容", "filename": "笔记.md", "id": "x"}], [])

    def test_file_id_leak_is_rejected(self):
        with pytest.raises(ValueError, match="TEMPORARY_METADATA_PERSISTENCE"):
            validate_answer("文件 file-123", [{"text": "内容", "filename": "a.md", "id": "file-123"}], [])

    def test_full_source_reproduction_is_rejected(self):
        """整段原文出现在答案里等于把临时文件持久化。"""
        source = "这是一段需要严格保护的临时资料内容"
        with pytest.raises(ValueError, match="TEMPORARY_CONTENT_PERSISTENCE"):
            validate_answer(source, [{"text": source, "filename": "a.md", "id": "x"}], [])

    def test_whitespace_normalized_copy_is_still_detected(self):
        """插入空格或换行不能绕过原文复现检测。"""
        source = "需要保护的临时资料内容"
        with pytest.raises(ValueError, match="TEMPORARY_CONTENT_PERSISTENCE"):
            validate_answer("需要 保护 的 临时 资料 内容", [{"text": source, "filename": "a.md", "id": "x"}], [])

    def test_over_limit_excerpt_is_rejected(self):
        """超过引用额度的长段摘抄要拒绝。"""
        source = "".join(f"第{index}行专用内容" for index in range(200))
        excerpt = source[: quote_budget(len(source)) + 40]
        with pytest.raises(ValueError, match="TEMPORARY_QUOTE_LIMIT"):
            validate_answer(excerpt, [{"text": source, "filename": "a.md", "id": "x"}], [])

    def test_small_excerpt_within_budget_is_allowed(self):
        source = "".join(f"第{index}行专用内容" for index in range(200))
        excerpt = source[:20]
        validate_answer(f"结论如下：{excerpt}", [{"text": source, "filename": "a.md", "id": "x"}], [])

    def test_historical_answers_count_towards_budget(self):
        """同一文件在整个会话里累计引用也不能超额度。"""
        source = "".join(f"第{index}行专用内容" for index in range(200))
        budget = quote_budget(len(source))
        chunk = source[: budget // 2 + 10]
        with pytest.raises(ValueError, match="TEMPORARY_QUOTE_LIMIT"):
            validate_answer(chunk, [{"text": source, "filename": "a.md", "id": "x"}], [chunk])


@pytest.fixture
async def store():
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        yield TemporaryContextStore(redis)
    finally:
        await redis.aclose()


class TestTemporaryContextStore:
    async def test_add_then_list_returns_public_view(self, store):
        """上传后列表返回公开字段，且不暴露内部存储细节。"""
        user_id, conversation_id = "u1", "c1"
        created = await store.add(user_id, conversation_id, "note.md", "hello", ".md")

        assert set(created) == {"id", "original_filename", "extension", "status", "characters"}
        assert created["characters"] == 5

        files = await store.files(user_id, conversation_id)
        assert [item["id"] for item in files] == [created["id"]]

    async def test_remove_by_id(self, store):
        created = await store.add("u", "c", "a.md", "text", ".md")
        await store.remove("u", "c", created["id"])
        assert await store.files("u", "c") == []

    async def test_clear_drops_everything(self, store):
        await store.add("u", "c", "a.md", "text", ".md")
        await store.clear("u", "c")
        assert await store.files("u", "c") == []

    async def test_conversations_are_isolated(self, store):
        """不同会话（以及不同用户）的临时上下文互不可见。"""
        await store.add("u1", "c1", "a.md", "text", ".md")
        assert await store.files("u1", "c2") == []
        assert await store.files("u2", "c1") == []

    async def test_entries_expire_after_max_lifetime(self):
        """超过最长寿命的文件被自动过滤掉。"""
        now = [1000.0]
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        store = TemporaryContextStore(redis, clock=lambda: now[0], max_seconds=100, idle_seconds=10_000)
        try:
            await store.add("u", "c", "a.md", "text", ".md")
            now[0] += 101
            assert await store.files("u", "c") == []
        finally:
            await redis.aclose()

    async def test_entries_expire_after_idle(self):
        now = [1000.0]
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        store = TemporaryContextStore(redis, clock=lambda: now[0], max_seconds=10_000, idle_seconds=50)
        try:
            await store.add("u", "c", "a.md", "text", ".md")
            now[0] += 51
            assert await store.files("u", "c") == []
        finally:
            await redis.aclose()

    async def test_file_count_capacity_is_enforced(self):
        """单会话最多 20 个临时文件，防止把 Redis 当数据库用。"""
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        store = TemporaryContextStore(redis)
        try:
            for index in range(20):
                await store.add("u", "c", f"f{index}.md", "text", ".md")
            with pytest.raises(ValueError, match="TEMPORARY_CACHE_CAPACITY_EXCEEDED"):
                await store.add("u", "c", "overflow.md", "text", ".md")
        finally:
            await redis.aclose()

    async def test_byte_capacity_is_enforced(self):
        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        store = TemporaryContextStore(redis, max_bytes=200)
        try:
            with pytest.raises(ValueError, match="TEMPORARY_CACHE_CAPACITY_EXCEEDED"):
                await store.add("u", "c", "big.md", "x" * 500, ".md")
        finally:
            await redis.aclose()


class TestTemporaryParsing:
    def test_unsupported_extension_is_rejected(self):
        with pytest.raises(ValueError, match="TEMPORARY_UNSUPPORTED_FORMAT"):
            parse_temporary("payload.exe", b"MZ")

    def test_non_utf8_text_is_rejected(self):
        """临时上下文要求 UTF-8，避免编码歧义导致引用错位。"""
        with pytest.raises(ValueError, match="TEMPORARY_REQUIRES_UTF8"):
            parse_temporary("note.txt", "中文".encode("gbk"))

    def test_empty_document_is_rejected(self):
        with pytest.raises(ValueError, match="TEMPORARY_EMPTY_DOCUMENT"):
            parse_temporary("note.txt", b"   \n\n ")

    def test_html_is_stripped_to_text(self):
        text = parse_temporary("page.html", b"<h1>T</h1><script>bad()</script><p>body</p>")
        assert "body" in text
        assert "bad()" not in text

    def test_utf8_bom_is_ignored(self):
        assert parse_temporary("note.txt", b"\xef\xbb\xbfhello") == "hello"

    def test_oversized_text_is_rejected(self, monkeypatch):
        """超过 max_extracted_text_chars 的文本拒绝，避免撑爆会话上下文。"""
        monkeypatch.setattr(parsing_module, "get_settings", lambda: Settings(max_extracted_text_chars=5))
        with pytest.raises(ValueError, match="TEMPORARY_TEXT_TOO_LARGE"):
            parse_temporary("note.txt", b"abcdefgh")

    def test_invalid_docx_zip_is_rejected(self):
        with pytest.raises(ValueError, match="TEMPORARY_INVALID_DOCUMENT"):
            parse_temporary("bad.docx", b"not-a-zip")
