"""登录限流与日志过滤器的单元测试。"""

import logging
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app import logging_config
from app.config import Settings
from app.logging_config import RequestIdFilter, TemporaryAccessFilter, request_id
from app.rate_limit import client_ip, enforce_rate_limit


class FakeRedis:
    def __init__(self, fail: bool = False):
        self.values: dict[str, int] = {}
        self.expires: dict[str, int] = {}
        self.fail = fail

    async def incr(self, key: str) -> int:
        if self.fail:
            raise RuntimeError("redis down")
        self.values[key] = self.values.get(key, 0) + 1
        return self.values[key]

    async def expire(self, key: str, seconds: int) -> bool:
        self.expires[key] = seconds
        return True


def make_request(host: str | None = "1.2.3.4", queue=None) -> Request:
    """构造带可选 client 与 app.state.runtime 的 Starlette Request。"""
    app = SimpleNamespace(state=SimpleNamespace(runtime=SimpleNamespace(queue=queue)))
    client = (host, 5000) if host else None
    return Request({"type": "http", "client": client, "app": app, "headers": [], "method": "POST", "path": "/"})


class TestClientIp:
    def test_uses_transport_peer(self):
        assert client_ip(make_request("10.0.0.9")) == "10.0.0.9"

    def test_ignores_forwarded_for_header(self):
        """X-Forwarded-For 由调用方可控，绝不能用来绕过限流。"""
        request = make_request("10.0.0.9")
        request.scope["headers"] = [(b"x-forwarded-for", b"8.8.8.8")]
        assert client_ip(request) == "10.0.0.9"

    def test_missing_client_falls_back_to_unknown(self):
        assert client_ip(make_request(None)) == "unknown"


class TestEnforceRateLimit:
    async def test_allows_requests_within_window(self, monkeypatch):
        monkeypatch.setattr(
            "app.rate_limit.get_settings",
            lambda: Settings(rate_limit_enabled=True, auth_rate_limit_per_minute=2),
        )
        redis = FakeRedis()
        request = make_request(queue=redis)

        await enforce_rate_limit(request, "login")
        await enforce_rate_limit(request, "login")
        assert redis.values["codeatlas:ratelimit:login:1.2.3.4"] == 2
        assert redis.expires["codeatlas:ratelimit:login:1.2.3.4"] == 60

    async def test_rejects_over_limit_with_429(self, monkeypatch):
        monkeypatch.setattr(
            "app.rate_limit.get_settings",
            lambda: Settings(rate_limit_enabled=True, auth_rate_limit_per_minute=1),
        )
        request = make_request(queue=FakeRedis())

        await enforce_rate_limit(request, "login")
        with pytest.raises(HTTPException) as error:
            await enforce_rate_limit(request, "login")

        assert error.value.status_code == 429
        assert error.value.detail["code"] == "RATE_LIMITED"

    async def test_disabled_switch_skips_redis(self, monkeypatch):
        monkeypatch.setattr(
            "app.rate_limit.get_settings",
            lambda: Settings(rate_limit_enabled=False, auth_rate_limit_per_minute=1),
        )
        redis = FakeRedis(fail=True)
        await enforce_rate_limit(make_request(queue=redis), "login")
        assert redis.values == {}

    async def test_zero_limit_disables_check(self, monkeypatch):
        monkeypatch.setattr(
            "app.rate_limit.get_settings",
            lambda: Settings(rate_limit_enabled=True, auth_rate_limit_per_minute=0),
        )
        redis = FakeRedis()
        for _ in range(5):
            await enforce_rate_limit(make_request(queue=redis), "login")
        assert redis.values == {}

    async def test_redis_failure_never_blocks_login(self, monkeypatch):
        """限流是可用性之外的附加保护，Redis 故障时认证必须继续。"""
        monkeypatch.setattr(
            "app.rate_limit.get_settings",
            lambda: Settings(rate_limit_enabled=True, auth_rate_limit_per_minute=1),
        )
        await enforce_rate_limit(make_request(queue=FakeRedis(fail=True)), "login")

    async def test_scopes_are_counted_separately(self, monkeypatch):
        monkeypatch.setattr(
            "app.rate_limit.get_settings",
            lambda: Settings(rate_limit_enabled=True, auth_rate_limit_per_minute=1),
        )
        redis = FakeRedis()
        request = make_request(queue=redis)

        await enforce_rate_limit(request, "login")
        await enforce_rate_limit(request, "register")
        assert set(redis.values) == {
            "codeatlas:ratelimit:login:1.2.3.4",
            "codeatlas:ratelimit:register:1.2.3.4",
        }


class TestLoggingFilters:
    def test_request_id_filter_injects_context_value(self):
        token = request_id.set("req-123")
        try:
            record = logging.LogRecord("test", logging.INFO, __file__, 1, "msg", None, None)
            assert RequestIdFilter().filter(record) is True
            assert record.request_id == "req-123"
        finally:
            request_id.reset(token)

    def test_request_id_filter_defaults_to_dash(self):
        record = logging.LogRecord("test", logging.INFO, __file__, 1, "msg", None, None)
        RequestIdFilter().filter(record)
        assert record.request_id == "-"

    def test_temporary_access_paths_are_dropped(self):
        """临时文件访问日志含短期文件 ID，不能写进持久日志。"""
        record = logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1, 'GET /api/v1/temporary-files/abc', None, None
        )
        assert TemporaryAccessFilter().filter(record) is False

    def test_regular_paths_are_kept(self):
        record = logging.LogRecord(
            "uvicorn.access", logging.INFO, __file__, 1, 'GET /api/v1/users/me', None, None
        )
        assert TemporaryAccessFilter().filter(record) is True

    def test_configure_logging_sets_root_level_and_attaches_filter(self):
        logging_config.configure_logging("DEBUG")
        try:
            assert logging.getLogger().level == logging.DEBUG
            uvicorn_access = logging.getLogger("uvicorn.access")
            assert any(isinstance(item, TemporaryAccessFilter) for item in uvicorn_access.filters)
        finally:
            logging_config.configure_logging("WARNING")
