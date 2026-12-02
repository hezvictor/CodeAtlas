from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import ModelConfig

READY_STATUSES = {"verified", "unsupported"}


async def get_active_model_config(session: AsyncSession, user_id: UUID, kind: str) -> ModelConfig | None:
    """Return the single enabled card for one kind, if any."""
    return await session.scalar(
        select(ModelConfig).where(
            ModelConfig.user_id == user_id,
            ModelConfig.kind == kind,
            ModelConfig.enabled.is_(True),
        )
    )


async def require_active_chat_config(session: AsyncSession, user_id: UUID) -> ModelConfig:
    config = await get_active_model_config(session, user_id, "chat")
    if config is None:
        raise HTTPException(409, "请先在模型配置中启用一个聊天模型")
    if config.status not in READY_STATUSES:
        raise HTTPException(409, "当前启用的聊天模型尚未通过连接测试，请先在模型配置中重新测试")
    return config
