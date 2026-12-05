"""解析器与 RAG 纯逻辑的补充测试（不依赖数据库与网络）。"""

import uuid
from io import BytesIO

from docx import Document as WordDocument

from app.parsers.dispatcher import parse_document
from app.rag.assemble import compose_messages
from app.rag.prompts import style_block
from app.rag.query import build_queries
from app.rag.retrieve import retrieve_pool
from app.rag.style import CodeSample, StyleCard, build_style_card
from app.retrieval import RankedChunk


def _chunk(content: str, **overrides) -> RankedChunk:
    base = dict(chunk_id=uuid.uuid4(), content=content, score=1.0)
    base.update(overrides)
    return RankedChunk(**base)


class TestCodeParserBranches:
    def test_file_without_definitions_is_one_whole_block(self):
        """没有 def/class 的代码文件整体成为单块，而不是被丢弃。"""
        parsed = parse_document("script.py", "text/x-python", b"x = 1\nprint(x)\n")

        assert parsed.language == "python"
        assert len(parsed.blocks) == 1
        assert parsed.blocks[0].line_start == 1
        assert parsed.blocks[0].text == "x = 1\nprint(x)"

    def test_whitespace_only_file_has_no_blocks(self):
        """只有空行的代码文件不产生空块。"""
        parsed = parse_document("blank.py", "text/x-python", b"\n\n")

        assert parsed.text == "\n\n"
        assert parsed.blocks == []


class TestHtmlParserEmptyElement:
    def test_blank_paragraph_is_skipped(self):
        """空白段落不能进入知识库正文，否则会产生空切块。"""
        parsed = parse_document("a.html", "text/html", b"<h1>T</h1><p>   </p><p>body</p>")

        assert [block.text for block in parsed.blocks] == ["body"]
        assert parsed.blocks[0].section_path == "T"


class TestMarkdownBlankDocument:
    def test_whitespace_only_markdown_has_no_blocks(self):
        """只有空白内容的 markdown 不产生块。"""
        parsed = parse_document("blank.md", "text/markdown", b" \n")

        assert parsed.text == ""
        assert parsed.blocks == []


class TestDocxEmptyParagraph:
    def test_empty_paragraph_does_not_create_block(self):
        """docx 里的空段落被跳过，标题仍作为后续段落的 section。"""
        document = WordDocument()
        document.add_heading("安装", level=1)
        document.add_paragraph("")
        document.add_paragraph("正文")
        buffer = BytesIO()
        document.save(buffer)

        parsed = parse_document(
            "a.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", buffer.getvalue()
        )

        assert [block.text for block in parsed.blocks if block.text] == ["安装", "正文"]
        body = next(block for block in parsed.blocks if block.text == "正文")
        assert body.section_path == "安装"


class TestAssembleHistoryHead:
    def test_assistant_first_history_is_trimmed_to_user_turn(self):
        """历史被裁剪后若以 assistant 开头，必须继续丢弃，避免模型看到孤立回答。"""
        history = [
            {"role": "assistant", "content": "旧回答"},
            {"role": "assistant", "content": "另一个旧回答"},
            {"role": "user", "content": "旧问题"},
        ]

        messages = compose_messages(
            system="系统", history=history, prompt="新问题", files=[], capacity=None,
            max_history_chars=10_000, max_history_messages=10,
        )

        assert [message["role"] for message in messages] == ["system", "user", "user"]
        assert messages[-1]["content"] == "新问题"


class TestPromptStyleBlock:
    def test_exemplars_are_rendered_without_a_style_card(self):
        """只有风格样例、没有风格卡时，样例仍要注入并标注来源文件。"""
        sample = _chunk("int main(){return 0;}", file_name="old.cpp", document_title="历史模板")

        block = style_block(None, [sample])

        assert "风格样例 1" in block
        assert "old.cpp" in block
        assert "int main" in block
        assert "选手代码风格" not in block

    def test_empty_card_and_no_exemplars_produce_nothing(self):
        assert style_block(StyleCard(), []) == ""


class TestBuildQueriesBranches:
    def test_blank_content_returns_no_queries(self):
        assert build_queries("   ") == []
        assert build_queries(None) == []

    def test_short_question_without_history_terms_stays_literal(self):
        """历史里没有可用关键词时不要拼出与原文相同的第二个查询。"""
        queries = build_queries("那呢", history=[{"role": "user", "content": "？？"}])

        assert queries == ["那呢"]


class TestRetrievePoolFallbackFailure:
    async def test_fallback_failure_is_reported_with_context(self, monkeypatch):
        """问题查询回退也失败时返回 failed，并保留已经发生的回退/重排信息。"""
        calls: list[str] = []

        async def fake(_session, _user, _kind, query, **_kwargs):
            calls.append(query)
            if len(calls) == 1:
                return []
            raise RuntimeError("fallback down")

        monkeypatch.setattr("app.rag.retrieve.retrieve_chunks", fake)
        outcome = await retrieve_pool(
            None, uuid.uuid4(), "material", ["q"], limit=3, candidate_limit=20, per_document=2,
            reranker=lambda query, chunks: chunks, fallback=["题目标题"],
        )

        assert calls == ["q", "题目标题"]
        assert outcome.status == "failed"
        assert outcome.fallback == "problem_query"
        assert outcome.reranked is True


class TestStyleCardRenderOptionalFields:
    def test_render_skips_absent_optional_sections(self):
        """语言/头文件/注释/命名/缩进/结构缺失时不要输出空标题行。"""
        card = StyleCard(samples=1, io=[("input()", 1)], macros=["ll"])

        rendered = card.render()

        assert rendered == (
            "选手代码风格（统计自你的 1 份历史代码，仅作写法参考）：\n"
            "输入输出：input() 1 次\n"
            "宏与类型：ll"
        )


class TestStyleCardExtractionBranches:
    def test_unknown_extension_is_not_counted_as_a_language(self):
        """不认识的扩展名不计语言，但命名习惯仍从标识符统计。"""
        content = "int snake_name = 1;\n\tcamelName = 2;\n"
        card = build_style_card([CodeSample("a.rs", ".rs", content)])

        assert card.languages == []
        assert card.naming == "snake_case 与 camelCase 混用"
        assert "注释较少" in card.comments

    def test_indentation_detection_ignores_real_indentation(self):
        """已知缺陷：缩进统计用的是 strip() 后的行，所以 Tab/2 空格永远不会被识别。

        这里断言当前真实行为（总是兜底成 4 空格），用于锁住回归；
        修复 build_style_card 后本用例应改成 Tab/2 空格的期望值。
        """
        tab_card = build_style_card([CodeSample("a.rs", ".rs", "int x = 1;\n\tint y = 2;\n")])
        two_space_card = build_style_card([CodeSample("a.py", ".py", "def f():\n  x = 1\n")])
        four_space_card = build_style_card([CodeSample("a.py", ".py", "def g():\n    return 1\n")])

        assert tab_card.indentation == "4 空格缩进"
        assert two_space_card.indentation == "4 空格缩进"
        assert four_space_card.indentation == "4 空格缩进"
        assert "注释较少" in four_space_card.comments

    def test_mixed_language_comments_are_reported(self):
        """中英文注释数量接近时标为混用，而不是硬判成某一种语言。"""
        card = build_style_card([CodeSample("a.cpp", ".cpp", "// 中文 abc\nint x = 1;\n")])

        assert "注释中英混用" in card.comments
        assert "注释行占比约 50%" in card.comments
