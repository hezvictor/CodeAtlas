"""应用装配层测试：健康检查、安全响应头、请求 ID 与错误响应契约。"""

import pytest

from app.config import get_settings


class TestHealthEndpoints:
    async def test_health_endpoint_is_liveness_only(self, client):
        """health 不碰数据库，容器编排可用它判断进程是否活着。"""
        response = await client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "service": "codeatlas-backend"}

    async def test_api_health_is_namespaced(self, client):
        response = await client.get("/api/v1/health")
        assert response.status_code == 200
        assert response.json()["service"] == "codeatlas-api"

    @pytest.mark.integration
    async def test_ready_checks_database(self, client, session):
        """ready 必须真的查询数据库，而不是只回 200。"""
        response = await client.get("/ready")
        assert response.status_code == 200
        assert response.json()["status"] == "ready"


class TestOpenApi:
    async def test_schema_lists_public_and_namespaced_routes(self, client):
        schema = (await client.get("/openapi.json")).json()
        paths = set(schema["paths"])
        assert {"/health", "/ready", "/api/v1/health"} <= paths
        assert "/api/v1/auth/register" in paths
        assert "/api/v1/users/me" in paths

    async def test_docs_are_served(self, client):
        assert (await client.get("/docs")).status_code == 200


class TestRequestHandling:
    async def test_unknown_route_returns_404(self, client):
        assert (await client.get("/api/v1/does-not-exist")).status_code == 404

    async def test_validation_error_uses_structured_contract(self, client):
        """422 走统一错误体，前端可以按 code 分支处理。"""
        response = await client.post("/api/v1/auth/register", json={"email": "bad"})
        body = response.json()

        assert response.status_code == 422
        assert body["code"] == "VALIDATION_ERROR"
        assert body["message"] == "请求参数不合法"
        assert body["details"]

    async def test_missing_token_uses_structured_contract(self, client):
        response = await client.get("/api/v1/users/me")
        body = response.json()

        assert response.status_code == 401
        assert body["code"] == "REQUEST_FAILED"
        assert body["message"] == "Authentication required"

    async def test_security_headers_are_present(self, client):
        """点击劫持、MIME 嗅探与 Referer 泄漏在中间件层统一关掉。"""
        headers = (await client.get("/health")).headers

        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["X-Frame-Options"] == "DENY"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert "geolocation=()" in headers["Permissions-Policy"]
        assert headers["Cross-Origin-Opener-Policy"] == "same-origin"

    async def test_hsts_is_only_sent_in_production(self, client):
        """开发环境不加 HSTS，避免把本地 http 访问锁死。"""
        assert "Strict-Transport-Security" not in (await client.get("/health")).headers

    async def test_request_id_is_echoed_when_provided(self, client):
        response = await client.get("/health", headers={"X-Request-ID": "trace-abc"})
        assert response.headers["X-Request-ID"] == "trace-abc"

    async def test_request_id_is_generated_when_missing(self, client):
        response = await client.get("/health")
        assert response.headers["X-Request-ID"]
        assert response.headers["X-Request-ID"] != "trace-abc"

    async def test_cors_preflight_allows_frontend_origin(self, client):
        """只有配置的前端地址被放行，且允许携带凭证。"""
        origin = get_settings().frontend_url
        response = await client.options(
            "/api/v1/auth/login",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin
        assert response.headers["access-control-allow-credentials"] == "true"

    async def test_cors_rejects_unknown_origin(self, client):
        response = await client.options(
            "/api/v1/auth/login",
            headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "POST"},
        )
        assert response.headers.get("access-control-allow-origin") != "https://evil.example.com"
