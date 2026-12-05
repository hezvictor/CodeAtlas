"""problems 路由补充测试：错误映射与创建/更新时的配置校验分支。"""

import pytest
from fastapi import HTTPException

from app.judge.config import FormatConfigError
from app.routers import problems as router
from app.schemas import ProblemCreate, ProblemUpdate

pytestmark = pytest.mark.integration

BASE = {
    "title": "Problems Router",
    "difficulty": "入门",
    "tags": [],
    "statement": "s",
    "input_description": "i",
    "output_description": "o",
    "examples": [{"input": "1 2", "output": "3"}],
    "constraints": "c",
}

BAD_CONFIG = "type: interactive\n"


class TestConfigErrorMapping:
    def test_format_config_error_becomes_structured_422(self):
        error = router._config_error(FormatConfigError("bad type", field="type"))
        assert error.status_code == 422
        assert error.detail == {
            "code": "INVALID_CONFIG",
            "message": "bad type",
            "details": {
                "message": "bad type",
                "field": "type",
                "line": None,
                "column": None,
            },
        }


class TestCreateProblemConfigBranch:
    async def test_invalid_judge_config_in_create_is_rejected(self, user, session):
        payload = ProblemCreate(**BASE, judge_config=BAD_CONFIG)
        with pytest.raises(HTTPException) as exc_info:
            await router.create_problem_route(
                payload, user_id=user.id, session=session
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["code"] == "INVALID_CONFIG"
        assert "interactive" in exc_info.value.detail["message"]
        assert exc_info.value.detail["details"]["field"] == "type"

    async def test_valid_explicit_judge_config_is_stored(self, user, session):
        payload = ProblemCreate(
            **BASE, judge_config="type: default\ntime: 2s\nmemory: 128m\n"
        )
        detail = await router.create_problem_route(
            payload, user_id=user.id, session=session
        )
        # ProblemCreate 的 time_limit_ms/memory_limit_kb 默认值（1000/262144）
        # 非 None，会覆盖 judge_config 中的 time/memory，这是现有的优先级设计。
        assert detail.time_limit_ms == 1000
        assert detail.memory_limit_kb == 262144
        assert detail.judge_config.startswith("type: default")


class TestUpdateProblemConfigBranch:
    async def test_invalid_judge_config_in_update_is_rejected(self, client, user, session):
        created = await client.post("/api/v1/problems", headers=user.headers, json=BASE)
        assert created.status_code == 201, created.text

        with pytest.raises(HTTPException) as exc_info:
            await router.update_problem_route(
                created.json()["id"],
                ProblemUpdate(judge_config=BAD_CONFIG),
                user_id=user.id,
                session=session,
            )
        assert exc_info.value.status_code == 422
        assert exc_info.value.detail["code"] == "INVALID_CONFIG"
        assert exc_info.value.detail["details"]["field"] == "type"

    async def test_valid_update_returns_detail(self, client, user, session):
        created = await client.post("/api/v1/problems", headers=user.headers, json=BASE)
        assert created.status_code == 201, created.text

        detail = await router.update_problem_route(
            created.json()["id"],
            ProblemUpdate(title="Renamed"),
            user_id=user.id,
            session=session,
        )
        assert detail.title == "Renamed"
