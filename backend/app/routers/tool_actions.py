from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..dependencies import current_user_id
from ..services import tool_actions

router = APIRouter(prefix="/tool-actions", tags=["tool-actions"])


@router.post("/{action_id}/confirm")
async def confirm_action(
    action_id: UUID,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    return await tool_actions.resolve(session, action_id, user_id, confirm=True)


@router.post("/{action_id}/cancel")
async def cancel_action(
    action_id: UUID,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    return await tool_actions.resolve(session, action_id, user_id, confirm=False)
