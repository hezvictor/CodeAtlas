from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import (
    create_access_token,
    create_refresh_token,
    hash_password,
    hash_refresh_token,
    verify_password,
)
from ..db import get_session
from ..models import RefreshToken, User
from ..rate_limit import enforce_rate_limit
from ..schemas import (
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)
from ..services.problems import clone_system_problems

router = APIRouter(prefix="/auth", tags=["auth"])

def token_response(user: User, refresh: str) -> TokenResponse:
    return TokenResponse(access_token=create_access_token(user.id, user.auth_version), refresh_token=refresh, user=UserResponse.model_validate(user))

@router.post("/register", response_model=TokenResponse, status_code=201)
async def register(payload: RegisterRequest, request: Request, session: AsyncSession = Depends(get_session)):
    await enforce_rate_limit(request, "register")
    email = str(payload.email).lower()
    if await session.scalar(select(User).where(User.email == email)):
        raise HTTPException(status_code=409, detail="Email already registered")
    user = User(email=email, nickname=payload.nickname, password_hash=hash_password(payload.password))
    raw, token_hash, expires = create_refresh_token()
    session.add(user)
    await session.flush()
    await clone_system_problems(session, user.id)
    session.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=expires))
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Email already registered") from None
    await session.refresh(user)
    return token_response(user, raw)

@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, request: Request, session: AsyncSession = Depends(get_session)):
    await enforce_rate_limit(request, "login")
    user = await session.scalar(select(User).where(User.email == str(payload.email).lower()))
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    raw, token_hash, expires = create_refresh_token()
    session.add(RefreshToken(user_id=user.id, token_hash=token_hash, expires_at=expires))
    await session.commit()
    return token_response(user, raw)

@router.post("/refresh", response_model=TokenResponse)
async def refresh(payload: RefreshRequest, request: Request, session: AsyncSession = Depends(get_session)):
    await enforce_rate_limit(request, "refresh")
    record = await session.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_refresh_token(payload.refresh_token)).with_for_update())
    if not record or record.revoked_at or record.expires_at <= datetime.now(UTC):
        raise HTTPException(status_code=401, detail="Invalid or expired refresh token")
    record.revoked_at = datetime.now(UTC)
    user = await session.get(User, record.user_id)
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    raw, token_hash, expires = create_refresh_token()
    session.add(RefreshToken(user_id=record.user_id, token_hash=token_hash, expires_at=expires))
    await session.commit()
    return token_response(user, raw)

@router.post("/logout", status_code=204)
async def logout(payload: LogoutRequest, session: AsyncSession = Depends(get_session)):
    record = await session.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == hash_refresh_token(payload.refresh_token))
        .with_for_update()
    )
    if record and not record.revoked_at:
        record.revoked_at = datetime.now(UTC)
        user = await session.get(User, record.user_id)
        if user:
            user.auth_version += 1
            await session.execute(
                RefreshToken.__table__.update()
                .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
                .values(revoked_at=func.now())
            )
        await session.commit()
