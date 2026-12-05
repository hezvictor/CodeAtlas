import uuid
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import get_session
from ..dependencies import current_user_id
from ..models import ModelConfig
from ..providers.openai_compatible import OpenAICompatibleChatProvider
from ..providers.url_validation import validate_provider_base_url
from ..schemas import (
    ModelConfigCreate,
    ModelConfigResponse,
    ModelConfigUpdate,
    ModelKind,
    RemoteModelsRequest,
    RemoteModelsResponse,
)
from ..security.provider_credentials import decrypt_secret, encrypt_secret
from ..services.model_probe import probe_model_capabilities

router = APIRouter(prefix="/model-configs", tags=["models"])

READY_STATUSES = {"verified", "unsupported"}


async def owned_config(config_id: uuid.UUID, user_id: uuid.UUID, session: AsyncSession) -> ModelConfig:
    config = await session.scalar(
        select(ModelConfig).where(ModelConfig.id == config_id, ModelConfig.user_id == user_id)
    )
    if config is None:
        raise HTTPException(404, "Model configuration not found")
    return config


def config_response(config: ModelConfig) -> ModelConfigResponse:
    return ModelConfigResponse(
        id=config.id,
        kind=config.kind,
        name=config.name,
        base_url=config.base_url,
        model_name=config.model_name,
        context_window_tokens=config.context_window_tokens,
        enabled=config.enabled,
        status=config.status,
        verification_error=config.verification_error,
        usability_status=config.usability_status,
        usability_error=config.usability_error,
        usability_tested_at=config.usability_tested_at,
        tool_capability=config.tool_capability,
        tool_probe_error=config.tool_probe_error,
        tool_tested_at=config.tool_tested_at,
        last_tested_at=config.last_tested_at,
        has_api_key=bool(config.api_key_ciphertext),
        created_at=config.created_at,
        updated_at=config.updated_at,
    )


async def probe_connection(base_url: str, api_key: str) -> tuple[str, str | None, list[str]]:
    """Probe an OpenAI-compatible endpoint with GET /models only.

    No chat, embedding, rerank or tool request is sent, so the probe cannot
    create provider-side message usage.
    """
    provider = OpenAICompatibleChatProvider(base_url, api_key, timeout_seconds=15)
    try:
        names = await provider.list_models()
    except httpx.HTTPStatusError as error:
        status_code = error.response.status_code
        if status_code in {404, 405}:
            return "unsupported", "服务商不支持 GET /models，无法自动验证连接", []
        if status_code in {401, 403}:
            return "failed", "API Key 无效或无权限", []
        return "failed", f"连接失败（HTTP {status_code}）", []
    except httpx.HTTPError:
        return "failed", "连接超时或网络异常，请重试", []
    except Exception:
        return "failed", "连接验证失败", []
    return "verified", None, names


@router.get("", response_model=list[ModelConfigResponse])
async def list_configs(
    kind: ModelKind | None = Query(default=None),
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    query = select(ModelConfig).where(ModelConfig.user_id == user_id)
    if kind is not None:
        query = query.where(ModelConfig.kind == kind)
    rows = await session.scalars(query.order_by(ModelConfig.enabled.desc(), ModelConfig.updated_at.desc()))
    return [config_response(item) for item in rows]


@router.post("", response_model=ModelConfigResponse, status_code=201)
async def create_config(
    payload: ModelConfigCreate,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    try:
        base_url = validate_provider_base_url(payload.base_url)
        secret = encrypt_secret(payload.api_key)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    config = ModelConfig(
        user_id=user_id,
        kind=payload.kind,
        name=payload.name,
        base_url=base_url,
        model_name=payload.model_name,
        api_key_ciphertext=secret.ciphertext,
        api_key_nonce=secret.nonce,
        context_window_tokens=payload.context_window_tokens,
        enabled=False,
        status="unverified",
    )
    session.add(config)
    await session.commit()
    await session.refresh(config)
    return config_response(config)


@router.patch("/{config_id}", response_model=ModelConfigResponse)
async def update_config(
    config_id: uuid.UUID,
    payload: ModelConfigUpdate,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    config = await owned_config(config_id, user_id, session)
    changes = payload.model_dump(exclude_unset=True)
    if "api_key" in changes and changes["api_key"] is None:
        raise HTTPException(422, "api_key must not be null")
    if config.kind != "chat" and "context_window_tokens" in changes:
        raise HTTPException(422, "context_window_tokens is only available for chat models")

    credentials_changed = False
    if "name" in changes:
        config.name = changes["name"]
    if "base_url" in changes:
        try:
            base_url = validate_provider_base_url(changes["base_url"])
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        credentials_changed = credentials_changed or base_url != config.base_url
        config.base_url = base_url
    if "model_name" in changes:
        credentials_changed = credentials_changed or changes["model_name"] != config.model_name
        config.model_name = changes["model_name"]
    if "api_key" in changes:
        secret = encrypt_secret(changes["api_key"])
        config.api_key_ciphertext = secret.ciphertext
        config.api_key_nonce = secret.nonce
        credentials_changed = True
    if "context_window_tokens" in changes:
        config.context_window_tokens = changes["context_window_tokens"]

    if credentials_changed:
        config.status = "unverified"
        config.verification_error = None
        config.last_tested_at = None
        config.usability_status = "unverified"
        config.usability_error = None
        config.usability_tested_at = None
        config.tool_capability = "unknown"
        config.tool_probe_error = None
        config.tool_tested_at = None
        # Enabling is only meaningful for a tested card; force a retest.
        config.enabled = False
    await session.commit()
    await session.refresh(config)
    return config_response(config)


@router.delete("/{config_id}", status_code=204)
async def delete_config(
    config_id: uuid.UUID,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    config = await owned_config(config_id, user_id, session)
    await session.delete(config)
    await session.commit()


@router.post("/{config_id}/test", response_model=ModelConfigResponse)
async def test_config(
    config_id: uuid.UUID,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    config = await owned_config(config_id, user_id, session)
    key = decrypt_secret(config.api_key_ciphertext, config.api_key_nonce)
    credentials = (config.base_url, config.api_key_ciphertext, config.api_key_nonce)
    status, error, _names = await probe_connection(config.base_url, key)
    await session.refresh(config, with_for_update=True)
    if (config.base_url, config.api_key_ciphertext, config.api_key_nonce) != credentials:
        raise HTTPException(409, "配置在测试期间已变更，请重新测试")
    config.status = status
    config.verification_error = error
    config.last_tested_at = datetime.now(UTC)
    if status == "failed":
        config.enabled = False
    await session.commit()
    await session.refresh(config)
    return config_response(config)


@router.post("/{config_id}/verify-model", response_model=ModelConfigResponse)
async def verify_model(
    config_id: uuid.UUID,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    """Send one minimal real request to prove the configured model is usable."""
    config = await owned_config(config_id, user_id, session)
    key = decrypt_secret(config.api_key_ciphertext, config.api_key_nonce)
    credentials = (config.base_url, config.api_key_ciphertext, config.api_key_nonce, config.model_name)
    status, error, tool_capability, tool_error = await probe_model_capabilities(
        config.kind, config.base_url, key, config.model_name
    )
    await session.refresh(config, with_for_update=True)
    if (config.base_url, config.api_key_ciphertext, config.api_key_nonce, config.model_name) != credentials:
        raise HTTPException(409, "配置在测试期间已变更，请重新测试")
    config.usability_status = status
    config.usability_error = error
    config.usability_tested_at = datetime.now(UTC)
    config.tool_capability = tool_capability
    config.tool_probe_error = tool_error
    config.tool_tested_at = datetime.now(UTC) if config.kind == "chat" else None
    if status == "failed":
        config.enabled = False
    await session.commit()
    await session.refresh(config)
    return config_response(config)


@router.post("/{config_id}/enable", response_model=ModelConfigResponse)
async def enable_config(
    config_id: uuid.UUID,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    config = await owned_config(config_id, user_id, session)
    if config.status not in READY_STATUSES:
        raise HTTPException(409, "请先测试连接，确认可用后再启用")
    if config.usability_status != "verified":
        raise HTTPException(409, "请先完成「模型可用性测试」，确认模型能真实调用后再启用")
    await session.execute(
        update(ModelConfig)
        .where(
            ModelConfig.user_id == user_id,
            ModelConfig.kind == config.kind,
            ModelConfig.id != config.id,
            ModelConfig.enabled.is_(True),
        )
        .values(enabled=False)
    )
    config.enabled = True
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(409, "启用失败，请重试") from None
    await session.refresh(config)
    return config_response(config)


@router.post("/{config_id}/disable", response_model=ModelConfigResponse)
async def disable_config(
    config_id: uuid.UUID,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    config = await owned_config(config_id, user_id, session)
    config.enabled = False
    await session.commit()
    await session.refresh(config)
    return config_response(config)


@router.post("/remote-models", response_model=RemoteModelsResponse)
async def remote_models_unsaved(
    payload: RemoteModelsRequest,
    user_id=Depends(current_user_id),
):
    try:
        base_url = validate_provider_base_url(payload.base_url)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    _status, error, names = await probe_connection(base_url, payload.api_key)
    return RemoteModelsResponse(items=names, error=error)


@router.post("/{config_id}/remote-models", response_model=RemoteModelsResponse)
async def remote_models_saved(
    config_id: uuid.UUID,
    user_id=Depends(current_user_id),
    session: AsyncSession = Depends(get_session),
):
    config = await owned_config(config_id, user_id, session)
    key = decrypt_secret(config.api_key_ciphertext, config.api_key_nonce)
    _status, error, names = await probe_connection(config.base_url, key)
    return RemoteModelsResponse(items=names, error=error)
