"""Chat runtime integration with the RAG pipeline.

Covers the durable side of retrieval: `finish_run` must turn retrieved chunks
into validated citations and document-level session sources, and must never
treat code-style exemplars as citable evidence.
"""

import hashlib
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.chat_runtime import service
from app.models import (
    ChatRun,
    Citation,
    Conversation,
    Document,
    DocumentChunk,
    DocumentJob,
    DocumentVersion,
    Message,
    MessageSource,
)
from app.retrieval import RankedChunk

pytestmark = pytest.mark.integration


async def _seed_document(session, user_id, *, kind: str, content: str, title: str, filename: str):
    document = Document(user_id=user_id, kind=kind, title=title, filename=filename)
    session.add(document)
    await session.flush()
    version = DocumentVersion(
        document_id=document.id, version_no=1, original_filename=filename, mime_type="text/markdown",
        extension=".md", sha256=uuid.uuid4().hex, object_key=f"tests/{uuid.uuid4().hex}.md",
        status="indexed", indexed_at=datetime.now(UTC),
    )
    session.add(version)
    await session.flush()
    job = DocumentJob(document_version_id=version.id, stage="indexed", status="completed")
    session.add(job)
    await session.flush()
    version.active_index_job_id = job.id
    document.current_version_id = version.id
    chunk = DocumentChunk(
        document_version_id=version.id, index_job_id=job.id, ordinal=0, content=content,
        content_hash=hashlib.sha256(content.encode()).hexdigest(), token_count=len(content.split()),
        locator={"line_start": 1},
    )
    session.add(chunk)
    await session.commit()
    return document, version, chunk


async def _seed_running(session, user_id):
    conversation = Conversation(user_id=user_id, title="RAG", mode="normal")
    session.add(conversation)
    await session.flush()
    user_message = Message(conversation_id=conversation.id, role="user", content="问题", status="completed")
    assistant = Message(conversation_id=conversation.id, role="assistant", content="", status="generating")
    session.add_all([user_message, assistant])
    await session.flush()
    run = ChatRun(
        user_id=user_id, conversation_id=conversation.id, message_id=assistant.id,
        user_message_id=user_message.id, status="running", owner=uuid.uuid4(), locked_at=datetime.now(UTC),
    )
    session.add(run)
    await session.commit()
    return conversation, assistant, run


def _ranked(row, *, document, version, kind, score):
    return RankedChunk(
        chunk_id=row.id, content=row.content, score=score, locator=row.locator,
        document_version_id=version.id, ordinal=row.ordinal,
        document_id=document.id, document_title=document.title,
        file_name=version.original_filename, kind=kind,
    )


async def test_finish_run_records_citations_and_session_sources(session, user, runtime):
    material_document, material_version, material_chunk = await _seed_document(
        session, user.id, kind="material", content="二分查找的循环不变式", title="算法笔记", filename="notes.md"
    )
    code_document, code_version, code_chunk = await _seed_document(
        session, user.id, kind="code", content="int main(){return 0;}", title="我的模板", filename="template.cpp"
    )
    _, assistant, run = await _seed_running(session, user.id)
    material = _ranked(material_chunk, document=material_document, version=material_version, kind="material", score=0.8)
    style = _ranked(code_chunk, document=code_document, version=code_version, kind="code", score=0.4)
    context = {"files": [], "media": None, "answer": f"答案参考 [cite:{material_chunk.id}]", "chunks": {}, "style_chunks": {}}
    service.remember_chunks(context["chunks"], [material])
    service.remember_chunks(context["style_chunks"], [style])

    await service.finish_run(runtime, run, run.owner, context)

    stored = await session.get(Message, assistant.id, populate_existing=True)
    assert stored.status == "completed"
    assert stored.content == f"答案参考 [cite:{material_chunk.id}]"
    assert stored.retrieved_chunk_ids == [str(material_chunk.id), str(code_chunk.id)]

    citations = list((await session.scalars(select(Citation).where(Citation.message_id == assistant.id))).all())
    assert len(citations) == 1
    assert citations[0].chunk_id_snapshot == material_chunk.id
    assert citations[0].document_kind_snapshot == "material"

    sources = list((await session.scalars(
        select(MessageSource).where(MessageSource.message_id == assistant.id)
    )).all())
    by_kind = {item.kind: item for item in sources}
    assert set(by_kind) == {"material", "code"}
    assert by_kind["material"].cited is True
    assert by_kind["material"].title_snapshot == "算法笔记"
    assert by_kind["material"].best_score == pytest.approx(0.8)
    assert by_kind["code"].cited is False
    assert by_kind["code"].filename_snapshot == "template.cpp"


async def test_finish_run_strips_citations_to_style_chunks(session, user, runtime):
    """代码样例不在引用白名单里：模型引用它会被剥离，也不会生成来源引用。"""
    material_document, material_version, material_chunk = await _seed_document(
        session, user.id, kind="material", content="资料正文", title="资料", filename="a.md"
    )
    code_document, code_version, code_chunk = await _seed_document(
        session, user.id, kind="code", content="风格代码", title="代码", filename="b.cpp"
    )
    _, assistant, run = await _seed_running(session, user.id)
    context = {
        "files": [],
        "answer": f"引用代码 {code_chunk.id} 与资料 [cite:{material_chunk.id}]",
        "chunks": {}, "style_chunks": {},
    }
    service.remember_chunks(context["chunks"], [
        _ranked(material_chunk, document=material_document, version=material_version, kind="material", score=0.9)
    ])
    service.remember_chunks(context["style_chunks"], [
        _ranked(code_chunk, document=code_document, version=code_version, kind="code", score=0.3)
    ])

    await service.finish_run(runtime, run, run.owner, context)

    stored = await session.get(Message, assistant.id, populate_existing=True)
    assert str(code_chunk.id) not in stored.content
    assert f"[cite:{material_chunk.id}]" in stored.content
    citations = list((await session.scalars(select(Citation).where(Citation.message_id == assistant.id))).all())
    assert len(citations) == 1


async def test_build_message_sources_deduplicates_documents():
    document_id = uuid.uuid4()
    first = RankedChunk(
        chunk_id=uuid.uuid4(), content="a", score=0.2, document_id=document_id,
        document_title="资料", file_name="a.md", kind="material",
    )
    second = RankedChunk(
        chunk_id=uuid.uuid4(), content="b", score=0.7, document_id=document_id,
        document_title="资料", file_name="a.md", kind="material",
    )
    records = service.build_message_sources(uuid.uuid4(), [first, second], [], {str(second.chunk_id)})
    assert len(records) == 1
    assert records[0].document_id == document_id
    assert records[0].cited is True
    assert records[0].best_score == pytest.approx(0.7)


def test_only_solution_mode_reads_code_bucket():
    from app.rag import pools

    assert pools.reads_code("acm_solution") is True
    assert pools.reads_code("normal") is False
    assert pools.reads_code("acm_analysis") is False
