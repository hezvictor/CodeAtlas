"""文档解析与切块的纯逻辑测试（不依赖数据库、不访问网络）。"""

from io import BytesIO

import pytest
from docx import Document as WordDocument

from app.chunking import chunk_document
from app.parsers.base import ParsedBlock, ParsedDocument
from app.parsers.dispatcher import parse_document


def _docx_bytes() -> bytes:
    """构造一个含标题、正文、表格的 docx，用于解析测试。"""
    document = WordDocument()
    document.add_heading("安装说明", level=1)
    document.add_paragraph("第一步：安装依赖。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "参数"
    table.cell(0, 1).text = "含义"
    table.cell(1, 0).text = "--debug"
    table.cell(1, 1).text = "打开调试"
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


class TestDispatcher:
    def test_rejects_unknown_extension(self):
        """不在白名单里的后缀直接拒绝，不猜测类型。"""
        with pytest.raises(ValueError, match="Unsupported document type"):
            parse_document("payload.exe", "application/octet-stream", b"binary")

    def test_rejects_mime_and_extension_mismatch(self):
        """扩展名与 MIME 不一致时拒绝，避免按错误解析器处理。"""
        with pytest.raises(ValueError, match="MIME type does not match file extension"):
            parse_document("notes.md", "image/png", b"# hi")

    def test_allows_text_family_mime_substitution(self):
        """同属 text/* 的 MIME 允许通过（浏览器常见行为）。"""
        parsed = parse_document("notes.md", "text/plain", b"# Title\n\nbody")
        assert "Title" in parsed.text

    def test_routes_to_text_parser(self):
        parsed = parse_document("a.txt", "text/plain", b"hello\nworld")
        assert parsed.text == "hello\nworld"
        assert len(parsed.blocks) == 1
        assert parsed.blocks[0].line_start == 1
        assert parsed.blocks[0].line_end == 2

    def test_routes_to_html_parser(self):
        parsed = parse_document("a.html", "text/html", b"<h1>T</h1><p>body</p>")
        assert parsed.blocks[0].section_path == "T"
        assert parsed.blocks[0].text == "body"

    def test_routes_to_code_parser(self):
        parsed = parse_document("a.py", "text/x-python", b"def f():\n    return 1\n")
        assert parsed.language == "python"
        assert parsed.blocks[0].text.startswith("def f():")


class TestTextParser:
    def test_strips_bom_and_keeps_offsets(self):
        """UTF-8 BOM 不应进入正文，字符区间覆盖整段文本。"""
        parsed = parse_document("a.txt", "text/plain", b"\xef\xbb\xbfhello")
        assert parsed.text == "hello"
        block = parsed.blocks[0]
        assert (block.char_start, block.char_end) == (0, 5)

    def test_blank_document_has_no_blocks(self):
        """只有空白的文件不产生块，避免产生空切块。"""
        parsed = parse_document("a.txt", "text/plain", b"   \n\n  ")
        assert parsed.text.strip() == ""
        assert parsed.blocks == []


class TestMarkdownParser:
    def test_tracks_nested_section_path(self):
        """二级标题的 section_path 应带上一级标题，便于引用定位。"""
        source = "# 一级\n\n段落A\n\n## 二级\n\n段落B\n"
        parsed = parse_document("a.md", "text/markdown", source.encode())
        paths = [block.section_path for block in parsed.blocks]
        assert "一级" in paths
        assert "一级 / 二级" in paths

    def test_drops_image_only_lines(self):
        """纯图片行不进入正文，避免切块里只剩噪声。"""
        source = "# 图\n\n![architecture](arch.png)\n\n真正的说明\n"
        parsed = parse_document("a.md", "text/markdown", source.encode())
        assert "architecture" not in parsed.text
        assert "真正的说明" in parsed.text

    def test_fence_content_is_not_treated_as_heading(self):
        """代码块内的 # 行不是标题，不应改变 section_path。"""
        source = "# 标题\n\n```bash\n# 这是注释不是标题\necho hi\n```\n"
        parsed = parse_document("a.md", "text/markdown", source.encode())
        assert all("注释不是标题" not in (block.section_path or "") for block in parsed.blocks)
        assert "echo hi" in parsed.text

    def test_heading_sets_line_and_char_ranges(self):
        parsed = parse_document("a.md", "text/markdown", b"# T\n\nbody\n")
        first = parsed.blocks[0]
        assert first.line_start >= 1
        assert first.char_end > first.char_start


class TestHtmlParser:
    def test_removes_script_style_and_navigation(self):
        """脚本、样式、导航、页脚都不应进入知识库正文。"""
        html = (
            b"<html><head><style>p{color:red}</style></head><body>"
            b"<nav>menu</nav><h1>Title</h1><p>Body</p>"
            b"<script>alert(1)</script><footer>foot</footer></body></html>"
        )
        parsed = parse_document("a.html", "text/html", html)
        assert "alert" not in parsed.text
        assert "color:red" not in parsed.text
        assert "menu" not in parsed.text
        assert "foot" not in parsed.text
        assert "Body" in parsed.text

    def test_collapses_whitespace(self):
        parsed = parse_document("a.html", "text/html", b"<p>a\n\n   b</p>")
        assert parsed.blocks[0].text == "a b"


class TestCodeParser:
    def test_splits_python_by_definitions(self):
        """每个 def/class 起一个新块，便于按函数检索。"""
        source = b"def a():\n    return 1\n\n\ndef b():\n    return 2\n"
        parsed = parse_document("a.py", "text/x-python", source)
        assert len(parsed.blocks) == 2
        assert parsed.blocks[0].text.startswith("def a()")
        assert parsed.blocks[1].text.startswith("def b()")

    def test_whole_file_becomes_one_block_without_definitions(self):
        parsed = parse_document("a.txt", "text/plain", b"x = 1\ny = 2\n")
        assert len(parsed.blocks) == 1

    def test_maps_extension_to_language(self):
        parsed = parse_document("Main.java", "text/x-java-source", b"class Main {}")
        assert parsed.language == "java"


class TestDocxParser:
    def test_extracts_heading_paragraph_and_table(self):
        """docx 的标题行作为 section，表格按制表符展开。"""
        parsed = parse_document(
            "a.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            _docx_bytes(),
        )
        assert "安装说明" in parsed.text
        assert "第一步：安装依赖。" in parsed.text
        assert "--debug\t打开调试" in parsed.text
        table_block = next(block for block in parsed.blocks if "--debug" in block.text)
        assert table_block.section_path == "安装说明"


class TestChunking:
    def test_short_block_is_single_chunk(self):
        """不超过上限的块整体成为一个切块。"""
        block = ParsedBlock("短文本", section_path="s", line_start=1, line_end=1)
        chunks = chunk_document(ParsedDocument(text="短文本", blocks=[block]), max_chars=100)
        assert len(chunks) == 1
        assert chunks[0].ordinal == 0
        assert chunks[0].section_path == "s"

    def test_blank_blocks_are_skipped(self):
        blocks = [ParsedBlock("   "), ParsedBlock("有效")]
        chunks = chunk_document(ParsedDocument(text="有效", blocks=blocks))
        assert [chunk.content for chunk in chunks] == ["有效"]

    def test_long_block_splits_with_overlap(self):
        """超长单段落按 max_chars 切分，并以 overlap 重叠避免断句丢上下文。"""
        text = "a" * 100
        block = ParsedBlock(text, char_start=0)
        chunks = chunk_document(ParsedDocument(text=text, blocks=[block]), max_chars=40, overlap_chars=10)
        assert len(chunks) == 3
        assert [chunk.ordinal for chunk in chunks] == [0, 1, 2]
        assert all(chunk.content for chunk in chunks)

    def test_paragraphs_are_packed_within_limit(self):
        """多段落块会把小段落合并到上限内，而不是一段一块。"""
        text = "段落一\n\n段落二\n\n段落三"
        block = ParsedBlock(text, char_start=0)
        chunks = chunk_document(ParsedDocument(text=text, blocks=[block]), max_chars=200)
        assert len(chunks) == 1
        assert "段落一" in chunks[0].content and "段落三" in chunks[0].content

    def test_fenced_code_is_kept_whole_when_it_fits(self):
        """能放进上限的围栏代码块单独成块，不被从中间截断。"""
        code = "```python\n" + "\n".join(f"x{i} = {i}" for i in range(5)) + "\n```"
        text = "前置说明" * 20 + "\n\n" + code
        block = ParsedBlock(text, char_start=0)
        chunks = chunk_document(ParsedDocument(text=text, blocks=[block]), max_chars=120, overlap_chars=0)
        code_chunks = [chunk for chunk in chunks if chunk.content.startswith("```python")]
        assert len(code_chunks) == 1, "围栏代码应独立成块"
        assert code_chunks[0].content.rstrip().endswith("```")

    def test_oversized_fenced_code_is_split(self):
        """超过 max_chars 的代码块仍会被切分：上限优先于代码块完整性。"""
        code = "```python\n" + "\n".join(f"x{i} = {i}" for i in range(40)) + "\n```"
        block = ParsedBlock(code, char_start=0)
        chunks = chunk_document(ParsedDocument(text=code, blocks=[block]), max_chars=120, overlap_chars=0)
        assert len(chunks) > 1
        assert all(len(chunk.content) <= 120 for chunk in chunks)

    def test_chunk_hash_is_content_addressed(self):
        """相同内容产生相同 content_hash，便于去重与幂等索引。"""
        block = ParsedBlock("同样的内容", char_start=0)
        first = chunk_document(ParsedDocument(text="同样的内容", blocks=[block]))
        second = chunk_document(ParsedDocument(text="同样的内容", blocks=[block]))
        assert first[0].content_hash == second[0].content_hash

    def test_locator_only_contains_known_offsets(self):
        block = ParsedBlock("x", section_path="s", page_start=1, char_start=0, char_end=1)
        chunk = chunk_document(ParsedDocument(text="x", blocks=[block]))[0]
        assert chunk.locator["section_path"] == "s"
        assert chunk.locator["page_start"] == 1
        assert "page_end" not in chunk.locator
