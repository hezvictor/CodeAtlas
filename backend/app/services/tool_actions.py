"""Human confirmation actions produced by agent tools."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Message, ToolAction
from .problems import delete_problem, get_owned_problem


async def pending_for_run(session: AsyncSession, run_id: UUID, action: str) -> list[ToolAction]:
    return list(
        (
            await session.scalars(
                select(ToolAction)
                .where(ToolAction.run_id == run_id, ToolAction.action == action,
                       ToolAction.status == "pending")
                .order_by(ToolAction.created_at.asc())
            )
        ).all()
    )


async def _sync_message_summary(session: AsyncSession, action: ToolAction) -> None:
    """Keep the persisted chat card consistent with the resolved action."""
    message = await session.get(Message, action.message_id)
    if message is None or not isinstance(message.tool_summary, dict):
        return
    items = message.tool_summary.get("items")
    if not isinstance(items, list):
        return
    updated = []
    for item in items:
        if isinstance(item, dict) and str(item.get("action_id")) == str(action.id):
            item = {
                **item,
                "status": action.status,
                "message": "已确认删除。" if action.status == "confirmed" else "已取消删除。",
            }
        updated.append(item)
    message.tool_summary = {**message.tool_summary, "items": updated}


async def resolve(
    session: AsyncSession, action_id: UUID, user_id: UUID, *, confirm: bool
) -> dict:
    action = await session.scalar(
        select(ToolAction)
        .where(ToolAction.id == action_id, ToolAction.user_id == user_id)
        .with_for_update()
    )
    if action is None:
        raise HTTPException(404, {"code": "TOOL_ACTION_NOT_FOUND", "message": "待确认操作不存在"})
    if action.status != "pending":
        raise HTTPException(409, {"code": "TOOL_ACTION_RESOLVED", "message": "该操作已经处理过了"})
    now = datetime.now(UTC)
    expires_at = action.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at < now:
        action.status = "expired"
        action.resolved_at = now
        await _sync_message_summary(session, action)
        await session.commit()
        raise HTTPException(409, {"code": "TOOL_ACTION_EXPIRED", "message": "确认已过期，请重新发起"})

    if not confirm:
        action.status = "cancelled"
        action.resolved_at = now
        await _sync_message_summary(session, action)
        await session.commit()
        return {"status": "cancelled", "action_id": str(action.id)}

    if action.action != "delete_problem":
        raise HTTPException(422, {"code": "UNSUPPORTED_ACTION", "message": "不支持的确认操作"})
    problem_id = str((action.payload or {}).get("problem_id") or "")
    if not problem_id:
        raise HTTPException(422, {"code": "INVALID_ACTION", "message": "待确认操作缺少题目"})
    problem = await get_owned_problem(session, problem_id, user_id)
    title = problem.title
    await delete_problem(session, problem)
    action.status = "confirmed"
    action.resolved_at = now
    await _sync_message_summary(session, action)
    await session.commit()
    return {
        "status": "confirmed",
        "action_id": str(action.id),
        "problem_id": problem_id,
        "title": title,
    }
