"""main.py 装配层补充测试：CORS 派生、embedding 校验、lifespan 与 HSTS。"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.responses import Response

from app import main as main_module

pytestmark = pytest.mark.integration


class _FakeConnection:
    def __init__(self, value=None, error=None):
        self.value = value
        self.error = error

    async def scalar(self, query):
        if self.error is not None:
            raise self.error
        return self.value


class _FakeConnectionContext:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class _FakeEngine:
    def __init__(self, connection):
        self.connection = connection

    def connect(self):
        return _FakeConnectionContext(self.connection)


class TestFrontendOrigins:
    def test_localhost_is_expanded_to_loopback_aliases(self, monkeypatch):
        monkeypatch.setattr(
            main_module, "settings", SimpleNamespace(frontend_url="http://localhost:3000")
        )
        origins = main_module._frontend_origins()
        assert origins == [
            "http://127.0.0.1:3000",
            "http://[::1]:3000",
            "http://localhost:3000",
        ]

    def test_loopback_ip_is_expanded_to_localhost_alias(self, monkeypatch):
        monkeypatch.setattr(
            main_module,
            "settings",
            SimpleNamespace(frontend_url="http://127.0.0.1:5173/"),
        )
        origins = main_module._frontend_origins()
        assert origins == [
            "http://127.0.0.1:5173",
            "http://[::1]:5173",
            "http://localhost:5173",
        ]

    def test_remote_url_is_left_untouched(self, monkeypatch):
        monkeypatch.setattr(
            main_module,
            "settings",
            SimpleNamespace(frontend_url="https://codeatlas.example.com"),
        )
        assert main_module._frontend_origins() == ["https://codeatlas.example.com"]


class TestEmbeddingValidation:
    async def test_matching_vector_dimension_passes(self, monkeypatch):
        monkeypatch.setattr(
            main_module, "engine", _FakeEngine(_FakeConnection(value="vector(1024)"))
        )
        await main_module._validate_embedding_database()

    async def test_missing_embedding_column_raises(self, monkeypatch):
        monkeypatch.setattr(
            main_module, "engine", _FakeEngine(_FakeConnection(value=None))
        )
        with pytest.raises(RuntimeError) as exc_info:
            await main_module._validate_embedding_database()
        assert "document_chunks.embedding was not found" in str(exc_info.value)

    async def test_dimension_mismatch_raises(self, monkeypatch):
        monkeypatch.setattr(
            main_module, "engine", _FakeEngine(_FakeConnection(value="vector(512)"))
        )
        with pytest.raises(RuntimeError) as exc_info:
            await main_module._validate_embedding_database()
        assert "vector(1024)" in str(exc_info.value)
        assert "vector(512)" in str(exc_info.value)


class TestLifespan:
    async def test_lifespan_opens_and_closes_runtime(self, monkeypatch):
        from app.chat_runtime import infrastructure

        events: list[str] = []

        class _Runtime:
            async def open(self):
                events.append("open")
                return self

            async def close(self):
                events.append("close")

        async def _validate():
            events.append("validate")

        monkeypatch.setattr(infrastructure, "RuntimeResources", _Runtime)
        monkeypatch.setattr(main_module, "_validate_embedding_database", _validate)
        application = FastAPI()

        async with main_module.lifespan(application):
            assert isinstance(application.state.runtime, _Runtime)
            events.append("body")

        assert events == ["validate", "open", "body", "close"]

    async def test_lifespan_closes_runtime_when_open_fails(self, monkeypatch):
        from app.chat_runtime import infrastructure

        events: list[str] = []

        class _BrokenRuntime:
            async def open(self):
                events.append("open")
                raise RuntimeError("runtime unavailable")

            async def close(self):
                events.append("close")

        async def _validate():
            events.append("validate")

        monkeypatch.setattr(infrastructure, "RuntimeResources", _BrokenRuntime)
        monkeypatch.setattr(main_module, "_validate_embedding_database", _validate)

        with pytest.raises(RuntimeError, match="runtime unavailable"):
            async with main_module.lifespan(FastAPI()):
                events.append("unreachable")

        assert events == ["validate", "open", "close"]


class TestSecurityHeadersMiddleware:
    async def test_hsts_added_in_production(self, monkeypatch):
        monkeypatch.setattr(main_module.settings, "app_env", "production")

        async def call_next(request):
            return Response()

        response = await main_module.security_headers(SimpleNamespace(), call_next)
        assert (
            response.headers["Strict-Transport-Security"]
            == "max-age=31536000; includeSubDomains"
        )
        assert response.headers["X-Content-Type-Options"] == "nosniff"

    async def test_existing_headers_are_not_overwritten(self, monkeypatch):
        monkeypatch.setattr(main_module.settings, "app_env", "test")

        async def call_next(request):
            return Response(headers={"X-Frame-Options": "SAMEORIGIN"})

        response = await main_module.security_headers(SimpleNamespace(), call_next)
        assert response.headers["X-Frame-Options"] == "SAMEORIGIN"
        assert "Strict-Transport-Security" not in response.headers
