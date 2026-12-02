from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from ..chat_runtime.infrastructure import resources
from ..chat_runtime.service import (
    active_run,
    delete_run_data,
    resume_run,
    snapshot,
    start_run,
    stop_run,
    subscribe,
)
from ..citations import citation_sources
from ..db import get_session
from ..dependencies import current_user_id
from ..models import (
    ChatRun,
    Citation,
    Conversation,
    Document,
    Message,
    MessageSource,
)
from ..schemas import (
    BulkConversationRequest,
    ChatRequest,
    ConversationCreate,
    ConversationResponse,
    ConversationUpdate,
    MessagePage,
    RetryRequest,
    SessionSourcesResponse,
    SourceDocument,
    SourceQuote,
    TemporaryFileSummary,
)
from ..security.provider_credentials import decrypt_secret
from ..services.problem_context import message_context_metadata
from ..temporary.privacy import validate_answer_async

router = APIRouter(prefix="/conversations", tags=["conversations"])

async def conversation(cid: UUID, uid: UUID, session: AsyncSession):
    item = await session.scalar(select(Conversation).where(Conversation.id == cid, Conversation.user_id == uid))
    if not item: raise HTTPException(404, "Conversation not found")
    return item


async def _resolve_reranker(session: AsyncSession, user_id: UUID):
    from ..services.model_configs import get_active_model_config

    config = await get_active_model_config(session, user_id, "reranker")
    if config is None:
        return None
    key = decrypt_secret(config.api_key_ciphertext, config.api_key_nonce)
    from ..providers.reranker import RerankerProvider
    provider = RerankerProvider(config.base_url, key, config.model_name)

    async def rerank(query, chunks):
        rows = await provider.rerank(query, [item.content for item in chunks])
        return [chunks[index] for index, _score in rows if 0 <= index < len(chunks)]

    return rerank


@router.get("", response_model=list[ConversationResponse])
async def list_conversations(uid=Depends(current_user_id), session=Depends(get_session)):
    return (await session.scalars(select(Conversation).where(Conversation.user_id == uid).order_by(Conversation.pinned.desc(), Conversation.updated_at.desc()))).all()

@router.post("", response_model=ConversationResponse, status_code=201)
async def create_conversation(payload: ConversationCreate, uid=Depends(current_user_id), session=Depends(get_session)):
    item = Conversation(user_id=uid, title=payload.title, mode=payload.mode); session.add(item); await session.commit(); await session.refresh(item); return item

@router.get("/{cid}", response_model=ConversationResponse)
async def get_conversation(cid, uid=Depends(current_user_id), session=Depends(get_session)): return await conversation(cid, uid, session)

@router.patch("/{cid}", response_model=ConversationResponse)
async def update_conversation(cid, payload: ConversationUpdate, uid=Depends(current_user_id), session=Depends(get_session)):
    item = await conversation(cid, uid, session)
    changes = payload.model_dump(exclude_unset=True)
    if "title" in changes:
        item.title = changes["title"]
    if "pinned" in changes:
        item.pinned = changes["pinned"]
    await session.commit(); await session.refresh(item); return item

@router.post("/bulk")
async def bulk_conversations(payload: BulkConversationRequest, request: Request, uid=Depends(current_user_id), session=Depends(get_session)):
    """Apply a bulk pin/unpin/delete operation, scoped to the authenticated user."""
    ids = list(dict.fromkeys(payload.conversation_ids))
    if payload.action == "delete":
        owned = (await session.scalars(select(Conversation.id).where(Conversation.user_id == uid, Conversation.id.in_(ids)))).all()
        for cid in owned:
            await delete_run_data(resources(request), session, cid, uid)
        result = await session.execute(
            sql_delete(Conversation).where(Conversation.user_id == uid, Conversation.id.in_(ids))
        )
    else:
        result = await session.execute(
            sql_update(Conversation)
            .where(Conversation.user_id == uid, Conversation.id.in_(ids))
            .values(pinned=payload.action == "pin", updated_at=func.now())
        )
    await session.commit()
    return {"action": payload.action, "affected": int(getattr(result, "rowcount", 0) or 0)}

@router.delete("/{cid}", status_code=204)
async def delete_conversation(cid: UUID, request: Request, uid=Depends(current_user_id), session=Depends(get_session)):
    item = await conversation(cid, uid, session)
    await delete_run_data(resources(request), session, cid, uid)
    await session.delete(item)
    await session.commit()

@router.get("/{cid}/messages", response_model=MessagePage)
async def messages(cid, limit: int = 30, before: int | None = None, uid=Depends(current_user_id), session=Depends(get_session)):
    await conversation(cid, uid, session)
    limit = max(1, min(limit, 100))
    query = select(Message).where(Message.conversation_id == cid)
    if before is not None:
        query = query.where(Message.position < before)
    rows = list((await session.scalars(query.order_by(Message.position.desc()).limit(limit + 1))).all())
    has_more = len(rows) > limit
    items = list(reversed(rows[:limit]))
    return MessagePage(items=items, has_more=has_more, next_before=items[0].position if has_more else None)

@router.post("/{cid}/messages/{mid}/retry")
async def retry_message(cid: UUID, mid: UUID, payload: RetryRequest, request: Request, uid=Depends(current_user_id), session: AsyncSession = Depends(get_session)):
    await conversation(cid, uid, session)
    await session.execute(select(Conversation.id).where(Conversation.id == cid).with_for_update())
    if await active_run(session, cid, uid):
        raise HTTPException(409, "A generation is already running for this conversation")
    target = await session.scalar(select(Message).where(Message.id == mid, Message.conversation_id == cid))
    if not target: raise HTTPException(404, "Message not found")
    content = payload.content.strip() if payload.content else target.content
    if payload.content is not None:
        files = await resources(request).temporary.files(uid, cid)
        previous = (await session.scalars(select(Message.content).where(Message.conversation_id == cid, Message.position < target.position))).all()
        try:
            await validate_answer_async(content, files, previous)
        except ValueError as error:
            raise HTTPException(409, {"code": str(error), "message": "编辑内容包含不可持久化的临时资料，请减少原文引用"}) from None
    if target.role == "user":
        target.content = content
        await session.execute(Message.__table__.delete().where(Message.conversation_id == cid, Message.position > target.position))
        context_message = target
    elif target.role == "assistant":
        newer = await session.scalar(select(Message.id).where(Message.conversation_id == cid, Message.position > target.position).limit(1))
        if newer:
            raise HTTPException(409, "Only the latest assistant message can be retried")
        previous = await session.scalar(select(Message).where(Message.conversation_id == cid, Message.position < target.position).order_by(Message.position.desc()))
        if not previous or previous.role != "user": raise HTTPException(400, "Assistant message has no user prompt")
        content = previous.content
        await session.delete(target)
        context_message = previous
    else: raise HTTPException(400, "Only user or assistant messages can be retried")
    await session.commit()
    return {"content": content, **message_context_metadata(context_message)}


@router.post("/{cid}/messages/stream")
async def stream(cid: UUID, payload: ChatRequest, request: Request, uid=Depends(current_user_id), session: AsyncSession = Depends(get_session)):
    runtime = resources(request)
    run = await start_run(runtime, session, cid, uid, payload)
    return StreamingResponse(subscribe(runtime, cid, uid, run.id), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/{cid}/runs/active")
async def get_active_run(cid: UUID, uid=Depends(current_user_id), session: AsyncSession = Depends(get_session)):
    await conversation(cid, uid, session)
    run = await active_run(session, cid, uid)
    return snapshot(run, await session.get(Message, run.message_id)) if run else {}


@router.get("/{cid}/runs/{run_id}/stream")
async def reconnect_run(cid: UUID, run_id: UUID, request: Request, uid=Depends(current_user_id), session: AsyncSession = Depends(get_session)):
    await conversation(cid, uid, session)
    run = await session.scalar(select(ChatRun).where(ChatRun.id == run_id, ChatRun.conversation_id == cid, ChatRun.user_id == uid))
    if not run: raise HTTPException(404, "Generation run not found")
    return StreamingResponse(subscribe(resources(request), cid, uid, run_id), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/{cid}/run/stop", status_code=202)
async def stop(cid: UUID, request: Request, uid=Depends(current_user_id), session=Depends(get_session)):
    await conversation(cid, uid, session)
    await stop_run(resources(request), session, cid, uid)
    return {"status": "cancelled"}


@router.post("/{cid}/run/resume", status_code=202)
async def resume(cid: UUID, request: Request, uid=Depends(current_user_id), session=Depends(get_session)):
    await conversation(cid, uid, session)
    return await resume_run(resources(request), session, cid, uid)


@router.get("/{cid}/messages/{mid}/citations")
async def message_citations(cid: UUID, mid: UUID, uid=Depends(current_user_id), session: AsyncSession = Depends(get_session)):
    await conversation(cid, uid, session)
    rows = await citation_sources(session, mid, cid, uid)
    return [{**row, "file_name": row["original_filename"], "explicitly_cited": True} for row in rows]


async def _source_quotes(session: AsyncSession, cid: UUID) -> dict:
    rows = (await session.execute(
        select(Citation.document_id_snapshot, Citation.quote, Citation.chunk_id_snapshot, Citation.message_id)
        .join(Message, Message.id == Citation.message_id)
        .where(Message.conversation_id == cid, Citation.is_valid.is_(True), Citation.document_id_snapshot.is_not(None))
        .order_by(Citation.created_at.asc(), Citation.rank)
    )).all()
    grouped: dict = {}
    for document_id, quote, chunk_id, message_id in rows:
        bucket = grouped.setdefault(document_id, [])
        if len(bucket) >= 3 or any(item.quote == quote for item in bucket):
            continue
        bucket.append(SourceQuote(chunk_id=chunk_id, message_id=message_id, quote=quote))
    return grouped


@router.get("/{cid}/sources", response_model=SessionSourcesResponse)
async def conversation_sources(cid: UUID, request: Request, uid=Depends(current_user_id), session: AsyncSession = Depends(get_session)):
    """Documents this conversation actually read, plus its temporary files."""
    await conversation(cid, uid, session)
    rows = (await session.execute(
        select(
            MessageSource.document_id, MessageSource.kind, MessageSource.title_snapshot,
            MessageSource.filename_snapshot, func.bool_or(MessageSource.cited),
            func.count(func.distinct(MessageSource.message_id)), func.max(MessageSource.created_at),
        )
        .join(Message, Message.id == MessageSource.message_id)
        .where(Message.conversation_id == cid)
        .group_by(MessageSource.document_id, MessageSource.kind, MessageSource.title_snapshot, MessageSource.filename_snapshot)
    )).all()
    document_ids = [row[0] for row in rows]
    alive = set()
    if document_ids:
        alive = set((await session.scalars(select(Document.id).where(Document.id.in_(document_ids), Document.deleted_at.is_(None)))).all())
    quotes = await _source_quotes(session, cid)
    documents = [
        SourceDocument(
            document_id=document_id, kind=kind, title=title or filename or "知识库文档", filename=filename,
            cited=bool(cited), hits=int(hits), last_used_at=last_used, deleted=document_id not in alive,
            quotes=quotes.get(document_id, []),
        )
        for document_id, kind, title, filename, cited, hits, last_used in rows
    ]
    documents.sort(key=lambda item: (not item.cited, -item.last_used_at.timestamp()))
    store = resources(request).temporary
    temporary = [TemporaryFileSummary(**store.public(item)) for item in await store.files(uid, cid)]
    return SessionSourcesResponse(documents=documents, temporary_files=temporary)
