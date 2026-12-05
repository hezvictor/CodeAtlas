import asyncio
import json
import logging
import time
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from langsmith import tracing_context
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError

from ..acm_workflow import sanitize_analysis_output
from ..agent.budget import check_context_capacity
from ..agent.graph import AgentRuntime, build_graph
from ..agent.prompt import TOOL_SYSTEM_PROMPT
from ..agent.sanitize import strip_tool_markup
from ..agent.tools import TOOL_SCHEMAS, execute_tool
from ..citations import persist_citations
from ..config import get_settings
from ..db import session_factory
from ..models import (
    ChatRun,
    Conversation,
    Document,
    DocumentChunk,
    DocumentVersion,
    Message,
    MessageSource,
)
from ..providers.embedding import UserEmbeddingProvider
from ..providers.openai_compatible import OpenAICompatibleChatProvider
from ..rag import pools
from ..rag.assemble import compose_messages
from ..rag.prompts import SYSTEM_PROMPT, build_prompt
from ..rag.query import build_queries, fallback_queries
from ..rag.retrieve import PoolOutcome, retrieve_pool
from ..rag.style import CodeSample, StyleCard, build_style_card
from ..retrieval import RankedChunk
from ..security.provider_credentials import decrypt_secret
from ..services.context_budget import trim_retrieved_chunks
from ..services.model_configs import get_active_model_config, require_active_chat_config
from ..services.problem_context import (
    resolve_problem_context,
    validate_chat_context,
)
from ..temporary.privacy import validate_answer_async
from .infrastructure import FencedPostgresSaver, fenced_cache_save

logger = logging.getLogger(__name__)

ACTIVE = ("queued", "running", "waiting_context")
TERMINAL = ("completed", "cancelled", "failed")
SAFE_ERRORS = {"CONTEXT_CAPACITY_UNKNOWN", "CONTEXT_CAPACITY_EXCEEDED", "TEMPORARY_METADATA_PERSISTENCE",
               "TEMPORARY_CONTENT_PERSISTENCE", "TEMPORARY_QUOTE_LIMIT", "MODEL_REQUEST_FAILED",
               "RUN_BUDGET_EXCEEDED", "TEMPORARY_CONTEXT_LOST", "CHAT_MODEL_NOT_CONFIGURED",
               "MODEL_TOOL_PROTOCOL_ERROR"}


async def active_run(session, cid, uid):
    return await session.scalar(select(ChatRun).where(ChatRun.conversation_id == cid, ChatRun.user_id == uid,
                                                     ChatRun.status.in_(ACTIVE)).order_by(ChatRun.created_at.desc()))


def snapshot(run, message=None):
    return {"run_id": str(run.id), "conversation_id": str(run.conversation_id), "message_id": str(run.message_id),
            "status": run.status, "sequence": run.event_sequence, "content": message.content if message else "",
            "code": run.error_code}


async def enqueue(resources, run_id):
    # Queue data contains only the run ID. PG queued rows are the durable outbox.
    try:
        await resources.queue.enqueue_job("process_chat_run", str(run_id), _job_id=f"chat:{run_id}:{uuid4()}")
    except Exception:
        pass  # periodic dispatcher retries IDs from PG, without losing the request


async def start_run(resources, session, cid, uid, payload):
    from ..routers.conversations import conversation
    item = await conversation(cid, uid, session)
    # Serialize admissions/deletions/retries for the same owned conversation.
    await session.execute(select(Conversation.id).where(Conversation.id == cid).with_for_update())
    if await active_run(session, cid, uid):
        raise HTTPException(409, "当前会话已有运行，请停止或恢复它")
    config = await require_active_chat_config(session, uid)
    try:
        validate_chat_context(payload.mode, payload.problem_id, payload.solution_language)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    problem = await resolve_problem_context(session, payload.problem_id, uid)
    files = await resources.temporary.files(uid, cid)
    history = list((await session.scalars(select(Message).where(Message.conversation_id == cid)
                                        .order_by(Message.position))).all())
    try:
        # Nothing derived from a temporary file is written before this gate.
        last_user = next((m for m in reversed(history) if m.role == "user"), None)
        await validate_answer_async(payload.content, files, [m.content for m in history if not (payload.reuse_last_user and m is last_user)])
        check_context_capacity([{"role": "user", "content": payload.content},
                                *[{"role": "user", "content": file["text"]} for file in files]],
                               config.context_window_tokens, requires_full_text=bool(files))
    except ValueError as error:
        raise HTTPException(409, {"code": str(error), "message": "临时资料或上下文未满足限制，请调整后重试"}) from None
    user = None
    if payload.reuse_last_user:
        user = next((message for message in reversed(history) if message.role == "user"), None)
        if not user: raise HTTPException(400, "No user message available to retry")
    if user is None:
        user = Message(id=uuid4(), conversation_id=cid, role="user", content=payload.content, status="completed")
        session.add(user)
        await session.flush()  # Identity order must follow conversation order.
    user.content, user.mode, user.solution_language = payload.content, payload.mode, payload.solution_language
    user.problem_id = problem.id if problem else None
    assistant = Message(id=uuid4(), conversation_id=cid, role="assistant", content="", status="generating",
                        model=config.model_name, model_name_snapshot=config.model_name,
                        mode=payload.mode, problem_id=user.problem_id, solution_language=payload.solution_language)
    session.add(assistant)
    item.mode = payload.mode
    # No ORM relationships are configured: persist message identities before run FKs.
    await session.flush()
    run = ChatRun(id=uuid4(), user_id=uid, conversation_id=cid, message_id=assistant.id, user_message_id=user.id,
                  context_required=bool(files), status="queued", event_sequence=0)
    session.add(run)
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "当前会话已有运行") from None
    await enqueue(resources, run.id)
    return run


async def publish(resources, run_id, name, payload, owner=None, status="running"):
    async with session_factory() as session:
        condition = [ChatRun.id == run_id]
        if owner: condition.extend([ChatRun.owner == owner, ChatRun.status == status])
        seq = await session.scalar(update(ChatRun).where(*condition).values(
            event_sequence=ChatRun.event_sequence + 1).returning(ChatRun.event_sequence))
        if seq is not None:
            # Keep the row lock until the event is written. Resume/stop cannot
            # change state and clear events between the status check and emit.
            async with asyncio.timeout(2):
                await resources.cache.emit(run_id, seq, name, payload)
        await session.commit()


async def subscribe(resources, cid, uid, run_id):
    after = 0
    async with session_factory() as session:
        run = await session.scalar(select(ChatRun).where(ChatRun.id == run_id, ChatRun.conversation_id == cid,
                                                       ChatRun.user_id == uid))
        if not run: return
        message = await session.get(Message, run.message_id)
        yield sse("run.snapshot", snapshot(run, message))
    while True:
        for event in await resources.cache.events(run_id, after):
            after = max(after, event["sequence"])
            yield sse(event["name"], {**event["data"], "run_id": str(run_id), "sequence": event["sequence"]})
        async with session_factory() as session:
            run = await session.get(ChatRun, run_id)
            if not run: return
            if run.status in TERMINAL or run.status == "waiting_context":
                message = await session.get(Message, run.message_id)
                # Durable final snapshot covers cache loss and a finish/publication race.
                yield sse("run.snapshot", snapshot(run, message))
                yield sse("run.waiting" if run.status == "waiting_context" else
                          "run.completed" if run.status == "completed" else
                          "run.interrupted" if run.status == "cancelled" else "run.failed",
                          {"run_id": str(run.id), "code": run.error_code, "sequence": run.event_sequence})
                return
        yield ": keepalive\n\n"
        await asyncio.sleep(0.25)


def sse(name, payload):
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def stop_run(resources, session, cid, uid):
    await session.execute(select(Conversation.id).where(Conversation.id == cid, Conversation.user_id == uid).with_for_update())
    run = await active_run(session, cid, uid)
    if not run: return
    run.status, run.finished_at, run.error_code = "cancelled", datetime.now(UTC), None
    message = await session.get(Message, run.message_id)
    if message: message.status = "cancelled"
    await session.commit()
    await resources.cache.redis.set(f"codeatlas:ephemeral:stop:{run.id}", "1", ex=86400)
    await publish(resources, run.id, "run.interrupted", {})
    await resources.cache.redis.delete(resources.cache.key(run.id))


async def resume_run(resources, session, cid, uid):
    await session.execute(select(Conversation.id).where(Conversation.id == cid, Conversation.user_id == uid).with_for_update())
    run = await active_run(session, cid, uid)
    if run:
        run = await session.scalar(select(ChatRun).where(ChatRun.id == run.id).with_for_update()
                                   .execution_options(populate_existing=True))
    if not run or run.status != "waiting_context":
        raise HTTPException(409, "没有等待恢复的运行")
    files = await resources.temporary.files(uid, cid)
    if not files: raise HTTPException(409, "请先重新上传临时文件")
    # Original metadata is deliberately absent; no claim of matching the old files.
    await resources.checkpointer.adelete_thread(str(run.id))
    await resources.cache.clear(run.id)
    run.status, run.owner, run.locked_at, run.error_code = "queued", None, None, None
    await session.commit()
    await enqueue(resources, run.id)
    return snapshot(run)


async def delete_run_data(resources, session, cid, uid):
    await stop_run(resources, session, cid, uid)
    ids = (await session.scalars(select(ChatRun.id).where(ChatRun.conversation_id == cid, ChatRun.user_id == uid))).all()
    for run_id in ids:
        await resources.checkpointer.adelete_thread(str(run_id))
        await resources.cache.clear(run_id)
    await resources.temporary.clear(uid, cid)


async def process_chat_run(ctx, run_id):
    resources = ctx["chat_runtime"]
    run_id, owner = UUID(run_id), uuid4()
    settings = get_settings()
    async with session_factory() as session:
        run = await session.scalar(update(ChatRun).where(ChatRun.id == run_id, ChatRun.status == "queued")
                                   .values(status="running", owner=owner, locked_at=datetime.now(UTC)).returning(ChatRun))
        await session.commit()
        if not run: return
        message = await session.get(Message, run.message_id)
        tool_active_timeout = getattr(
            settings, "agent_tool_active_timeout_seconds", settings.agent_active_timeout_seconds
        )
        remaining = max(settings.agent_active_timeout_seconds, tool_active_timeout) - run.active_ms / 1000
    stop_event = asyncio.Event()
    heartbeat_task = asyncio.create_task(heartbeat(resources, run_id, owner, stop_event))
    saver = FencedPostgresSaver(resources.pool, run_id, owner)
    async def emit(name, data): await publish(resources, run_id, name, data, owner)
    async def reserve(column, maximum):
        async with session_factory() as session:
            value = await session.scalar(update(ChatRun).where(ChatRun.id == run_id, ChatRun.owner == owner,
                     ChatRun.status == "running", column < maximum).values({column.key: column + 1}).returning(column))
            await session.commit()
        if value is None:
            raise RuntimeError("RUN_BUDGET_EXCEEDED")
        return value
    try:
        async with asyncio.timeout(max(0.001, remaining)):
            await emit("run.started", {"message_id": str(run.message_id)})
            context = await resources.cache.load(run_id)
            files = await resources.temporary.files(run.user_id, run.conversation_id)
            if run.context_required and (not files or (context and {f["id"] for f in files} != {f["id"] for f in context.get("files", [])})):
                raise RuntimeError("TEMPORARY_CONTEXT_LOST")
            async with session_factory() as session:
                config = await get_active_model_config(session, run.user_id, "chat")
                if config is None:
                    raise RuntimeError("CHAT_MODEL_NOT_CONFIGURED")
                provider = OpenAICompatibleChatProvider(
                    config.base_url, decrypt_secret(config.api_key_ciphertext, config.api_key_nonce))
                model_name, capacity = config.model_name, config.context_window_tokens
                tools_enabled = bool(
                    getattr(settings, "agent_tools_enabled", True)
                    and (message.mode if message else "normal") == "normal"
                    and config.tool_capability == "verified"
                )
                max_models = (getattr(settings, "agent_max_model_calls_with_tools", settings.agent_max_model_calls)
                              if tools_enabled else settings.agent_max_model_calls)
                problem_ref = str(message.problem_id) if message and message.problem_id else None
            if context is None:
                await saver.adelete_thread(str(run_id))
                context = await prepare_context(resources, run, emit, files, capacity)
                await fenced_cache_save(resources.cache, run_id, owner, context)
            if tools_enabled:
                _ensure_tool_prompt(context)
                _ensure_problem_note(context, problem_ref)
                await fenced_cache_save(resources.cache, run_id, owner, context)
            async def load():
                value = await resources.cache.load(run_id)
                if value is None: raise RuntimeError("TEMPORARY_CONTEXT_LOST")
                return value
            async def save(value): await fenced_cache_save(resources.cache, run_id, owner, value)

            async def run_tool(call, tool_context):
                return await execute_tool(runtime, call, tool_context)

            runtime = AgentRuntime(
                provider, model_name, load, save, emit, capacity=capacity,
                stop_event=stop_event, max_models=max_models,
                reserve_model=lambda: reserve(ChatRun.model_calls, max_models),
                counts=lambda: current_counts(run_id, owner),
                allow_tools=tools_enabled,
                tools=TOOL_SCHEMAS if tools_enabled else [],
                execute_tool=run_tool if tools_enabled else None,
                max_tools=getattr(settings, "agent_max_tool_calls", 12),
                max_rounds=getattr(settings, "agent_max_tool_rounds", 8),
                reserve_tool=lambda: reserve(ChatRun.tool_calls, getattr(settings, "agent_max_tool_calls", 12)),
                reserve_round=lambda: reserve(ChatRun.tool_rounds, getattr(settings, "agent_max_tool_rounds", 8)),
                user_id=run.user_id,
                run_id=run.id,
                message_id=run.message_id,
                files=files,
                problem_id=problem_ref,
                max_output_tokens=getattr(settings, "agent_max_output_tokens", 4096),
                tool_timeout=getattr(settings, "agent_tool_timeout_seconds", 20),
                verify_timeout=getattr(settings, "agent_verify_timeout_seconds", 120),
                max_tool_result_chars=getattr(settings, "agent_tool_result_max_chars", 8000),
            )
            graph = build_graph(saver)
            graph_config = {"configurable": {"thread_id": str(run_id)},
                            "recursion_limit": 20 if tools_enabled else 12}
            saved = await graph.aget_state(graph_config)
            state = None if saved.next else {
                "model_calls": run.model_calls,
                "done": False,
            }
            if state is not None and tools_enabled:
                state.update({"tool_calls": run.tool_calls, "tool_rounds": run.tool_rounds})
            # On crash after END but before durable completion, reuse the cached validated output.
            if not (saved.values.get("done") and context.get("answer")):
                # Graph-level tracing must also be disabled: callbacks receive runtime context.
                with tracing_context(enabled=False):
                    await graph.ainvoke(state, config=graph_config, context=runtime)
            context = await load()
            if stop_event.is_set(): raise asyncio.CancelledError
            await finish_run(resources, run, owner, context)
    except asyncio.CancelledError:
        # Worker shutdown leaves a recoverable lease. Explicit stop is already durable.
        if stop_event.is_set():
            await transition(run_id, owner, "cancelled", None)
        else:
            raise
    except Exception as error:
        logger.exception("chat run failed: run_id=%s error=%s", run_id, type(error).__name__)
        code = str(error) if str(error) in SAFE_ERRORS else "RUN_BUDGET_EXCEEDED" if isinstance(error, TimeoutError) else "CHAT_RUNTIME_ERROR"
        if code == "TEMPORARY_CONTEXT_LOST":
            changed = await transition(run_id, owner, "waiting_context", code)
        else:
            changed = await transition(run_id, owner, "failed", code)
        if changed:
            await publish(resources, run_id, "run.waiting" if code == "TEMPORARY_CONTEXT_LOST" else "run.failed",
                          {"code": code}, owner=owner, status="waiting_context" if code == "TEMPORARY_CONTEXT_LOST" else "failed")
    finally:
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)


async def current_counts(run_id, owner):
    async with session_factory() as session:
        run = await session.scalar(select(ChatRun).where(ChatRun.id == run_id, ChatRun.owner == owner, ChatRun.status == "running"))
        if run is None: raise asyncio.CancelledError
        counts = {"model_calls": run.model_calls}
        if run.tool_calls or run.tool_rounds:
            counts.update({"tool_calls": run.tool_calls, "tool_rounds": run.tool_rounds})
        return counts


async def heartbeat(resources, run_id, owner, stop_event):
    last = time.monotonic()
    while True:
        await asyncio.sleep(2)
        now = time.monotonic()
        async with session_factory() as session:
            found = await session.scalar(update(ChatRun).where(ChatRun.id == run_id, ChatRun.owner == owner,
                  ChatRun.status == "running").values(locked_at=datetime.now(UTC), active_ms=ChatRun.active_ms + int((now-last)*1000))
                  .returning(ChatRun.id))
            await session.commit()
        last = now
        if found is None:
            stop_event.set()
            return


async def transition(run_id, owner, status, code):
    async with session_factory() as session:
        run = await session.scalar(select(ChatRun).where(ChatRun.id == run_id, ChatRun.owner == owner,
                                                        ChatRun.status == "running").with_for_update())
        if not run: return False
        run.status, run.error_code = status, code
        if status == "waiting_context": run.waiting_at = datetime.now(UTC)
        else: run.finished_at = datetime.now(UTC)
        message = await session.get(Message, run.message_id)
        if message: message.status = status
        await session.commit()
        return True


def remember_chunks(bucket: dict, chunks):
    for item in chunks:
        bucket[str(item.chunk_id)] = {
            **asdict(item),
            "chunk_id": str(item.chunk_id),
            "document_version_id": str(item.document_version_id) if item.document_version_id else None,
            "document_id": str(item.document_id) if item.document_id else None,
        }


async def code_style_card(resources, session, user_id) -> StyleCard:
    """Build (and cache) the user's style card from the code bucket."""
    settings = get_settings()
    count, latest = (await session.execute(
        select(func.count(DocumentChunk.id), func.max(DocumentVersion.indexed_at))
        .join(Document, DocumentVersion.document_id == Document.id)
        .where(
            Document.user_id == user_id, Document.kind == pools.CODE, Document.deleted_at.is_(None),
            DocumentVersion.status == "indexed", Document.current_version_id == DocumentVersion.id,
        )
    )).one()
    if not count:
        return StyleCard()
    stamp = int(latest.timestamp()) if latest else 0
    key = f"codeatlas:style:{user_id}:{int(count)}:{stamp}"
    try:
        cached = await resources.cache.redis.get(key)
    except Exception:
        cached = None
    if cached:
        try:
            return StyleCard(**json.loads(cached))
        except Exception:
            pass
    rows = (await session.execute(
        select(DocumentVersion.original_filename, DocumentVersion.extension, DocumentChunk.content)
        .join(DocumentChunk, DocumentChunk.document_version_id == DocumentVersion.id)
        .join(Document, DocumentVersion.document_id == Document.id)
        .where(
            Document.user_id == user_id, Document.kind == pools.CODE, Document.deleted_at.is_(None),
            DocumentVersion.status == "indexed", Document.current_version_id == DocumentVersion.id,
        )
        .order_by(DocumentVersion.indexed_at.desc(), DocumentChunk.ordinal)
        .limit(settings.style_sample_chunks)
    )).all()
    card = build_style_card([CodeSample(filename, extension, content) for filename, extension, content in rows])
    if not card.empty:
        try:
            await resources.cache.redis.set(key, json.dumps(asdict(card), ensure_ascii=False), ex=settings.style_cache_seconds)
        except Exception:
            pass
    return card


def _ensure_tool_prompt(context):
    messages = context.get("messages")
    if not isinstance(messages, list):
        return
    if any(item.get("role") == "system" and item.get("content") == TOOL_SYSTEM_PROMPT for item in messages):
        return
    messages.insert(0, {"role": "system", "content": TOOL_SYSTEM_PROMPT})


def _tool_fallback_answer(context) -> str:
    items = context.get("tool_results") or []
    lines: list[str] = []
    for item in items[-6:]:
        if not isinstance(item, dict):
            continue
        tool = item.get("tool")
        title = item.get("title") or "题目"
        status = item.get("status") or "ok"
        if tool == "create_problem" and item.get("problem_id"):
            target = f"#{item.get('display_id')}《{title}》" if item.get("display_id") else f"《{title}》"
            lines.append(f"已创建题目 {target}。")
        elif tool == "update_problem" and item.get("problem_id"):
            lines.append(f"已修改题目《{title}》，变更字段：{'、'.join(item.get('changed') or []) or '无'}。")
        elif tool == "add_test_cases":
            lines.append(f"已写入 {len(item.get('files') or [])} 个测试数据文件。")
        elif tool == "validate_problem":
            lines.append("题目完整性校验" + ("通过。" if status == "ok" else "未通过：" + "；".join(item.get("issues") or [])))
        elif tool == "verify_problem":
            lines.append("测试数据参考解校验" + ("通过。" if status == "verified" else "未通过：" + str(item.get("error") or status)))
        elif tool == "delete_problem":
            lines.append("已生成删除确认，请在卡片上确认后才会真正删除。")
    if lines:
        return "本轮操作结果：\n" + "\n".join(lines) + "\n\n（模型没有返回可读总结，以上为工具执行结果。）"
    return "本轮没有生成可读回答，请重试。"


def _ensure_problem_note(context, problem_ref: str | None):
    if not problem_ref:
        return
    messages = context.get("messages")
    if not isinstance(messages, list):
        return
    marker = f"当前关联题目 ID={problem_ref}"
    if any(item.get("role") == "system" and marker in str(item.get("content")) for item in messages):
        return
    messages.append({
        "role": "system",
        "content": f"{marker}。修改或删除这道题时使用这个 ID。",
    })


async def prepare_context(resources, run, emit, files, capacity):
    settings = get_settings()
    context = {"files": files, "messages": [], "chunks": {}, "style_chunks": {}, "tool_results": []}
    async with session_factory() as session:
        user = await session.get(Message, run.user_message_id)
        problem = await resolve_problem_context(session, user.problem_id, run.user_id)
        history = (await session.scalars(select(Message).where(Message.conversation_id == run.conversation_id,
                  Message.position < user.position).order_by(Message.position))).all()
        mode, language, content = user.mode, user.solution_language, user.content
        history_dicts = [{"role": item.role, "content": item.content} for item in history]
        queries = build_queries(content, problem, history_dicts)
        fallback = fallback_queries(content, problem)
        style_card = await code_style_card(resources, session, run.user_id) if pools.reads_code(mode) else None
    await emit("retrieval.started", {"step_id": "retrieval", "title": "检索知识库"})
    started = time.monotonic()
    material, code = PoolOutcome(status="failed"), PoolOutcome(status="no_hit")
    try:
        async with asyncio.timeout(settings.retrieval_timeout_seconds):
            # Both pools share one session so the embedding configuration lookup
            # and the two retrievals see a consistent snapshot.
            from ..routers.conversations import _resolve_reranker
            async with session_factory() as session:
                embedding = UserEmbeddingProvider(session, run.user_id)
                material = await retrieve_pool(
                    session, run.user_id, pools.MATERIAL, queries,
                    limit=settings.material_keep, candidate_limit=settings.material_candidates,
                    per_document=settings.material_per_document, embedding_provider=embedding,
                    reranker=await _resolve_reranker(session, run.user_id), fallback=fallback,
                )
                if pools.reads_code(mode):
                    code = await retrieve_pool(
                        session, run.user_id, pools.CODE, queries,
                        limit=settings.code_keep, candidate_limit=settings.code_candidates,
                        per_document=2, embedding_provider=embedding,
                    )
    except Exception:
        material = PoolOutcome(status="failed")
    materials = trim_retrieved_chunks(material.chunks, settings.rag_context_max_chars, settings.material_keep)
    exemplars = trim_retrieved_chunks(code.chunks, settings.code_style_max_chars, settings.code_keep)
    remember_chunks(context["chunks"], materials)
    remember_chunks(context["style_chunks"], exemplars)
    await emit("retrieval.completed", {
        "step_id": "retrieval", "title": "检索知识库",
        "status": material.status, "count": len(materials),
        "materials": {"candidates": material.candidates, "kept": len(materials),
                      "documents": len({item.document_id for item in materials if item.document_id})},
        "code_pool": {"candidates": code.candidates, "kept": len(exemplars),
                      "documents": len({item.document_id for item in exemplars if item.document_id})},
        "reranked": material.reranked, "fallback": material.fallback,
        "elapsed_ms": int((time.monotonic() - started) * 1000),
    })
    prompt = build_prompt(mode=mode, user_content=content, problem=problem, materials=materials,
                          language=language, style_card=style_card, exemplars=exemplars)
    system = SYSTEM_PROMPT
    if material.status == "failed":
        system += "本次知识库检索失败，请向用户说明并基于其余输入回答。"
    context["messages"] = compose_messages(
        system=system,
        history=[{"role": item.role, "content": item.content} for item in history if item.status == "completed"],
        prompt=prompt, files=files, capacity=capacity,
        max_history_chars=settings.chat_history_max_chars, max_history_messages=settings.chat_history_max_messages,
    )
    return context


def deserialize_chunk(item):
    def as_uuid(value):
        return UUID(value) if value else None

    return RankedChunk(**{
        **item,
        "chunk_id": UUID(item["chunk_id"]),
        "document_version_id": as_uuid(item.get("document_version_id")),
        "document_id": as_uuid(item.get("document_id")),
    })


def build_message_sources(message_id, material: list[RankedChunk], style_chunks: list[RankedChunk], cited_ids: set[str]) -> list[MessageSource]:
    """One snapshot row per document that this answer actually read."""
    records: list[MessageSource] = []
    for kind, chunks in ((pools.MATERIAL, material), (pools.CODE, style_chunks)):
        documents: dict[UUID, dict] = {}
        for chunk in chunks:
            if chunk.document_id is None:
                continue
            entry = documents.setdefault(chunk.document_id, {
                "title": chunk.document_title, "filename": chunk.file_name, "score": 0.0, "cited": False,
            })
            entry["score"] = max(entry["score"], float(chunk.score or 0))
            entry["cited"] = entry["cited"] or str(chunk.chunk_id) in cited_ids
        for document_id, entry in documents.items():
            records.append(MessageSource(
                message_id=message_id, document_id=document_id, kind=kind,
                title_snapshot=entry["title"], filename_snapshot=entry["filename"],
                cited=entry["cited"], best_score=entry["score"],
            ))
    return records


async def finish_run(resources, run, owner, context):
    async with session_factory() as session:
        # Follow admission/stop/delete lock order: conversation, then run.
        await session.execute(select(Conversation.id).where(Conversation.id == run.conversation_id).with_for_update())
        current = await session.scalar(select(ChatRun).where(ChatRun.id == run.id, ChatRun.owner == owner,
                                       ChatRun.status == "running").with_for_update())
        if not current: return
        message = await session.get(Message, run.message_id)
        answer = strip_tool_markup(context.get("answer", ""))
        if not answer.strip():
            answer = _tool_fallback_answer(context)
        if message.mode == "acm_analysis": answer = sanitize_analysis_output(answer)
        previous_rows = (await session.execute(
            select(Message.content, Message.retrieved_chunk_ids).where(
                Message.conversation_id == run.conversation_id, Message.id != message.id))).all()
        previous = [content for content, _ids in previous_rows]
        await validate_answer_async(answer, context.get("files", []), previous)
        material = [deserialize_chunk(item) for item in context.get("chunks", {}).values()]
        style_chunks = [deserialize_chunk(item) for item in context.get("style_chunks", {}).values()]
        all_chunks = [*material, *style_chunks]
        seen_ids = {str(identifier) for _content, ids in previous_rows for identifier in (ids or [])}
        # Style exemplars are never evidence: scrub their bare ids from prose too.
        seen_ids |= {str(chunk.chunk_id) for chunk in style_chunks}
        # Only material chunks are citable; style exemplars are never evidence.
        answer, citations = await persist_citations(session, message.id, answer, material, extra_ids=seen_ids)
        # Citation transformation is also gated before any commit.
        await validate_answer_async(answer, context.get("files", []), previous)
        message.content, message.status = answer, "completed"
        message.retrieved_chunk_ids = [str(c.chunk_id) for c in all_chunks]
        tool_results = context.get("tool_results") or []
        if tool_results:
            message.tool_summary = {"items": tool_results[-12:]}
        message.duration_ms = current.active_ms
        cited_ids = {str(c.chunk_id_snapshot or c.chunk_id) for c in citations if (c.chunk_id_snapshot or c.chunk_id)}
        session.add_all(build_message_sources(message.id, material, style_chunks, cited_ids))
        current.status, current.finished_at = "completed", datetime.now(UTC)
        await session.execute(update(Conversation).where(Conversation.id == run.conversation_id).values(updated_at=datetime.now(UTC)))
        await session.commit()
    await publish(resources, run.id, "message.final", {
        "message_id": str(run.message_id),
        "content": answer,
        "tool_summary": message.tool_summary,
    })
    await publish(resources, run.id, "citations.validated", {"items": [{"chunk_id": str(c.chunk_id), "quote": c.quote,
                                "score": c.score, "locator": c.locator} for c in citations]})
    await publish(resources, run.id, "run.completed", {})
    # Once final output is durable, raw intermediate content has no recovery purpose.
    await resources.cache.redis.delete(resources.cache.key(run.id))


async def dispatch_chat_runs(ctx):
    resources = ctx["chat_runtime"]
    now = datetime.now(UTC)
    async with session_factory() as session:
        # Lost workers are fenced before redispatch; budgets survive the recovery.
        await session.execute(update(ChatRun).where(ChatRun.status == "running", ChatRun.locked_at < now - timedelta(seconds=20))
                              .values(status="queued", owner=None, active_ms=ChatRun.active_ms + 20000))
        expired_wait = (await session.scalars(select(ChatRun).where(ChatRun.status == "waiting_context",
                         ChatRun.waiting_at < now - timedelta(seconds=get_settings().agent_context_wait_seconds)))).all()
        for run in expired_wait:
            run.status, run.finished_at, run.error_code = "failed", now, "CONTEXT_WAIT_EXPIRED"
            message = await session.get(Message, run.message_id)
            if message: message.status = "failed"
        ids = (await session.scalars(select(ChatRun.id).where(ChatRun.status == "queued").limit(100))).all()
        await session.commit()
    for run_id in ids: await enqueue(resources, run_id)


async def cleanup_chat_runs(ctx):
    resources = ctx["chat_runtime"]
    async with session_factory() as session:
        rows = (await session.scalars(select(ChatRun).where(ChatRun.status.in_(TERMINAL),
             ChatRun.finished_at < datetime.now(UTC) - timedelta(seconds=get_settings().agent_checkpoint_retention_seconds)).limit(100))).all()
        for run in rows:
            await resources.checkpointer.adelete_thread(str(run.id))
            await resources.cache.clear(run.id)
            await session.delete(run)
        await session.commit()
        # A fenced worker can finish writing a control-only checkpoint after deletion.
        orphan_ids = (await session.execute(text("""
            SELECT DISTINCT thread_id FROM checkpoints
            WHERE NOT EXISTS (SELECT 1 FROM chat_runs WHERE chat_runs.id::text = checkpoints.thread_id)
            LIMIT 100
        """))).scalars().all()
        for thread_id in orphan_ids:
            await resources.checkpointer.adelete_thread(thread_id)
