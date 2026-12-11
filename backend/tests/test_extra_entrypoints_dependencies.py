"""入口模块（worker_runner / judge_runner）与鉴权依赖的补充测试。"""

import asyncio
import importlib
import runpy
import sys
import uuid

import jwt
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.config import get_settings
from app.dependencies import current_user_id
from app.models import User

pytestmark = pytest.mark.integration


def _credentials(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def _token(**claims) -> str:
    payload = {
        "sub": str(uuid.uuid4()),
        "type": "access",
        "auth_version": 1,
    }
    payload.update(claims)
    return jwt.encode(payload, get_settings().jwt_secret_key, algorithm="HS256")


async def _assert_invalid(coro):
    with pytest.raises(HTTPException) as exc_info:
        await coro
    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Invalid or expired access token"


class TestCurrentUserId:
    async def test_valid_access_token_returns_user_id(self, user, session):
        result = await current_user_id(_credentials(_token(sub=str(user.id))), session)
        assert result == user.id

    async def test_refresh_token_is_rejected(self, user, session):
        await _assert_invalid(
            current_user_id(
                _credentials(_token(sub=str(user.id), type="refresh")), session
            )
        )

    async def test_missing_auth_version_is_rejected(self, user, session):
        token = jwt.encode(
            {"sub": str(user.id), "type": "access"},
            get_settings().jwt_secret_key,
            algorithm="HS256",
        )
        await _assert_invalid(current_user_id(_credentials(token), session))

    async def test_unknown_user_is_rejected(self, session):
        await _assert_invalid(current_user_id(_credentials(_token()), session))

    async def test_stale_auth_version_is_rejected(self, user, session):
        row = await session.get(User, user.id)
        row.auth_version = 2
        await session.commit()

        await _assert_invalid(
            current_user_id(
                _credentials(_token(sub=str(user.id), auth_version=1)), session
            )
        )

    async def test_malformed_token_is_rejected(self, session):
        await _assert_invalid(current_user_id(_credentials("not-a-jwt"), session))

    async def test_non_uuid_subject_is_rejected(self, session):
        await _assert_invalid(
            current_user_id(_credentials(_token(sub="not-a-uuid")), session)
        )

    async def test_missing_credentials_is_rejected(self, session):
        with pytest.raises(HTTPException) as exc_info:
            await current_user_id(None, session)
        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Authentication required"


class TestWorkerRunner:
    @pytest.mark.skipif(
        not hasattr(asyncio, "WindowsSelectorEventLoopPolicy"),
        reason="WindowsSelectorEventLoopPolicy 仅存在于 Windows",
    )
    def test_windows_entrypoint_sets_policy_and_runs_worker(self, monkeypatch):
        import arq.worker

        calls: list[object] = []
        monkeypatch.setattr(
            arq.worker, "run_worker", lambda settings: calls.append(settings)
        )
        monkeypatch.setattr(
            asyncio,
            "set_event_loop_policy",
            lambda policy: calls.append(("policy", type(policy).__name__)),
        )
        monkeypatch.setattr(sys, "platform", "win32")

        runpy.run_module("app.worker_runner", run_name="__main__")

        assert calls[0][0] == "policy"
        assert calls[0][1] == "WindowsSelectorEventLoopPolicy"
        from app.worker import WorkerSettings

        assert calls[1] is WorkerSettings

    def test_non_windows_entrypoint_skips_policy(self, monkeypatch):
        import arq.worker

        calls: list[object] = []
        monkeypatch.setattr(
            arq.worker, "run_worker", lambda settings: calls.append(settings)
        )
        monkeypatch.setattr(
            asyncio,
            "set_event_loop_policy",
            lambda policy: calls.append(("policy", policy)),
        )
        monkeypatch.setattr(sys, "platform", "linux")

        runpy.run_module("app.worker_runner", run_name="__main__")

        assert all(not isinstance(item, tuple) for item in calls)
        assert len(calls) == 1

    def test_importing_worker_runner_has_no_side_effect(self, monkeypatch):
        import arq.worker

        calls: list[object] = []
        monkeypatch.setattr(
            arq.worker, "run_worker", lambda settings: calls.append(settings)
        )
        import app.worker_runner as module

        importlib.reload(module)
        assert calls == []


class TestJudgeRunner:
    def test_entrypoint_configures_logging_and_runs_main(self, monkeypatch):
        import app.judge.runner as runner_module
        import app.logging_config as logging_module

        events: list[object] = []

        async def fake_main():
            events.append("main")

        monkeypatch.setattr(runner_module, "main", fake_main)
        monkeypatch.setattr(
            logging_module,
            "configure_logging",
            lambda level: events.append(("logging", level)),
        )

        runpy.run_module("app.judge_runner", run_name="__main__")

        assert events[0] == ("logging", get_settings().log_level)
        assert events[1] == "main"

    def test_importing_judge_runner_has_no_side_effect(self):
        import app.judge.runner as runner_module
        import app.logging_config as logging_module

        events: list[object] = []
        with pytest.MonkeyPatch.context() as patcher:
            patcher.setattr(runner_module, "main", lambda: events.append("main"))
            patcher.setattr(
                logging_module,
                "configure_logging",
                lambda level: events.append(("logging", level)),
            )
            import app.judge_runner as module

            importlib.reload(module)
            assert events == []
        # 还原为真实依赖，避免把 monkeypatch 的替身留在模块全局里
        importlib.reload(module)
