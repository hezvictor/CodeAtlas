"""题库 API 测试：分页/筛选/facets、题目 CRUD 与“仅限本人题目”的访问边界。"""

import uuid

import pytest

pytestmark = pytest.mark.integration


def problem_payload(**overrides):
    """构造一份字段完整、可提交的题目载荷。"""
    payload = {
        "title": "Two Sum",
        "difficulty": "easy",
        "tags": ["array"],
        "statement": "Find two numbers that add up to target.",
        "input_description": "An integer array and a target integer.",
        "output_description": "Two indices.",
        "examples": [{"input": "2 7 11 15", "output": "0 1"}],
        "constraints": "2 <= n <= 10^4",
        "supported_languages": ["cpp", "java", "python"],
    }
    payload.update(overrides)
    return payload


async def _create_problem(client, headers, **overrides):
    response = await client.post(
        "/api/v1/problems", headers=headers, json=problem_payload(**overrides)
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_create_problem_normalizes_text_and_lists(client, session, user):
    """创建题目会清理正文空白、对标签与语言去重，并标记为当前用户的自建题。"""
    response = await client.post(
        "/api/v1/problems",
        headers=user.headers,
        json=problem_payload(
            title="  Two Sum  ",
            statement="  Find two numbers.  ",
            tags=[" dp ", "dp", "", "graph"],
            supported_languages=["cpp", "cpp", "python", " "],
        ),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["title"] == "Two Sum"
    assert body["statement"] == "Find two numbers."
    assert body["tags"] == ["dp", "graph"]
    assert body["supported_languages"] == ["cpp", "python"]
    assert body["owner_user_id"] == str(user.id)
    assert body["source_type"] == "user"
    assert body["slug"].startswith("custom-")
    assert body["examples"] == [{"input": "2 7 11 15", "output": "0 1"}]


async def test_create_problem_rejects_empty_supported_languages(client, user):
    """supported_languages 为空数组时模型校验给出 422，而不是存成不可用的题目。"""
    response = await client.post(
        "/api/v1/problems",
        headers=user.headers,
        json=problem_payload(supported_languages=[]),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize("missing_field", ["title", "statement", "difficulty", "constraints"])
async def test_create_problem_rejects_missing_required_fields(client, user, missing_field):
    """缺少标题/题面/难度/约束等必填字段时返回 422。"""
    payload = problem_payload()
    payload.pop(missing_field)

    response = await client.post("/api/v1/problems", headers=user.headers, json=payload)

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_list_problems_only_returns_own_library(client, session, user, other_user):
    """列表只包含当前用户自己的题目，别人的题目既不计入 total 也不出现在 items。"""
    first = await _create_problem(client, user.headers, title="Mine One")
    second = await _create_problem(client, user.headers, title="Mine Two")
    foreign = await _create_problem(client, other_user.headers, title="Theirs")

    response = await client.get(
        "/api/v1/problems", headers=user.headers, params={"page_size": 100}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 2
    ids = {item["id"] for item in body["items"]}
    assert ids == {first["id"], second["id"]}
    assert foreign["id"] not in ids


async def test_list_problems_paginates_with_page_and_page_size(client, user):
    """分页参数生效：page_size 控制单页条数，page 越界返回空 items 但 total 不变。"""
    created = [
        await _create_problem(client, user.headers, title=f"Problem {index}")
        for index in range(3)
    ]

    first_page = await client.get(
        "/api/v1/problems", headers=user.headers, params={"page": 1, "page_size": 2}
    )
    body = first_page.json()
    assert first_page.status_code == 200
    assert body["page"] == 1 and body["page_size"] == 2 and body["total"] == 3
    assert len(body["items"]) == 2

    second_page = await client.get(
        "/api/v1/problems", headers=user.headers, params={"page": 2, "page_size": 2}
    )
    second_body = second_page.json()
    assert len(second_body["items"]) == 1
    assert second_body["total"] == 3

    beyond = await client.get(
        "/api/v1/problems", headers=user.headers, params={"page": 3, "page_size": 2}
    )
    assert beyond.json()["items"] == []
    assert beyond.json()["total"] == 3

    # 上界 100 是允许的，且返回全部 3 条。
    largest = await client.get(
        "/api/v1/problems", headers=user.headers, params={"page_size": 100}
    )
    assert largest.status_code == 200
    assert {item["id"] for item in largest.json()["items"]} == {item["id"] for item in created}


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"page": -1},
        {"page_size": 0},
        {"page_size": 101},
    ],
)
async def test_list_problems_rejects_invalid_pagination(client, user, params):
    """page 必须 >=1、page_size 必须在 1..100，越界参数在 Query 层直接 422。"""
    response = await client.get("/api/v1/problems", headers=user.headers, params=params)

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_list_problems_filters_by_query_difficulty_and_tag(client, user):
    """关键词命中标题或题面，难度精确匹配，标签按 JSONB 包含关系精确匹配。"""
    await _create_problem(
        client,
        user.headers,
        title="Two Sum",
        difficulty="easy",
        tags=["array"],
        statement="Find two numbers that sum to target.",
    )
    await _create_problem(
        client,
        user.headers,
        title="Graph Path",
        difficulty="hard",
        tags=["graph"],
        statement="Find the shortest needle path in a graph.",
    )

    async def ids(params):
        response = await client.get("/api/v1/problems", headers=user.headers, params=params)
        assert response.status_code == 200, response.text
        return [item["title"] for item in response.json()["items"]]

    assert await ids({"query": "two"}) == ["Two Sum"]
    assert await ids({"query": "NEEDLE"}) == ["Graph Path"]
    assert await ids({"difficulty": "hard"}) == ["Graph Path"]
    assert await ids({"tag": "array"}) == ["Two Sum"]
    assert await ids({"tag": "arr"}) == []
    assert await ids({"difficulty": "easy", "tag": "graph"}) == []


async def test_facets_only_include_own_distinct_values(client, session, user, other_user):
    """facets 汇总当前用户题库里的去重难度与标签，并排除其他用户的数据。"""
    await _create_problem(
        client, user.headers, title="A", difficulty="easy", tags=["dp", "array"]
    )
    await _create_problem(
        client, user.headers, title="B", difficulty="hard", tags=["graph", "array"]
    )
    await _create_problem(
        client, other_user.headers, title="C", difficulty="expert", tags=["secret"]
    )

    response = await client.get("/api/v1/problems/facets", headers=user.headers)

    assert response.status_code == 200
    body = response.json()
    assert body["difficulties"] == ["easy", "hard"]
    assert body["tags"] == ["array", "dp", "graph"]


async def test_problem_detail_hides_other_users_problem(client, session, user, other_user):
    """详情按 owner 过滤：自己的题 200，别人的题一律 404，避免泄露存在性。"""
    mine = await _create_problem(client, user.headers, title="Mine Detail")
    foreign = await _create_problem(client, other_user.headers, title="Foreign Detail")

    own = await client.get(f"/api/v1/problems/{mine['id']}", headers=user.headers)
    assert own.status_code == 200
    assert own.json()["title"] == "Mine Detail"

    hidden = await client.get(f"/api/v1/problems/{foreign['id']}", headers=user.headers)
    assert hidden.status_code == 404
    assert hidden.json()["message"] == "Problem not found"

    unknown = await client.get(f"/api/v1/problems/{uuid.uuid4()}", headers=user.headers)
    assert unknown.status_code == 404


async def test_update_problem_only_applies_provided_fields(client, user):
    """PATCH 只更新传入字段：标题与标签被规范化，未传入的题面/难度保持原值。"""
    created = await _create_problem(client, user.headers, title="Before")

    response = await client.patch(
        f"/api/v1/problems/{created['id']}",
        headers=user.headers,
        json={"title": "  After  ", "tags": [" b ", "b", ""]},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "After"
    assert body["tags"] == ["b"]
    assert body["difficulty"] == created["difficulty"]
    assert body["statement"] == created["statement"]
    assert body["supported_languages"] == created["supported_languages"]


async def test_update_problem_hides_other_users_problem(client, session, user, other_user):
    """不能修改他人题目：PATCH 返回 404，且原题内容保持不变。"""
    foreign = await _create_problem(client, other_user.headers, title="Keep Me")

    response = await client.patch(
        f"/api/v1/problems/{foreign['id']}",
        headers=user.headers,
        json={"title": "Hacked"},
    )

    assert response.status_code == 404

    still_there = await client.get(
        f"/api/v1/problems/{foreign['id']}", headers=other_user.headers
    )
    assert still_there.status_code == 200
    assert still_there.json()["title"] == "Keep Me"


async def test_update_problem_rejects_empty_payload_and_languages(client, user):
    """空 PATCH 与被清空的 supported_languages 都返回 422。"""
    created = await _create_problem(client, user.headers, title="Validate Update")

    empty = await client.patch(
        f"/api/v1/problems/{created['id']}", headers=user.headers, json={}
    )
    assert empty.status_code == 422
    assert empty.json()["code"] == "VALIDATION_ERROR"

    no_languages = await client.patch(
        f"/api/v1/problems/{created['id']}",
        headers=user.headers,
        json={"supported_languages": []},
    )
    assert no_languages.status_code == 422
    assert no_languages.json()["code"] == "VALIDATION_ERROR"


async def test_delete_problem_removes_own_problem(client, user):
    """删除自己的题目返回 204，之后详情与列表都不再包含它。"""
    created = await _create_problem(client, user.headers, title="To Delete")

    response = await client.delete(f"/api/v1/problems/{created['id']}", headers=user.headers)
    assert response.status_code == 204

    detail = await client.get(f"/api/v1/problems/{created['id']}", headers=user.headers)
    assert detail.status_code == 404

    listing = await client.get("/api/v1/problems", headers=user.headers)
    assert listing.json()["total"] == 0


async def test_delete_problem_cannot_touch_other_users_problem(client, session, user, other_user):
    """删除他人题目返回 404，且该题目对所有者仍然可读。"""
    foreign = await _create_problem(client, other_user.headers, title="Not Yours")

    response = await client.delete(
        f"/api/v1/problems/{foreign['id']}", headers=user.headers
    )
    assert response.status_code == 404

    still_there = await client.get(
        f"/api/v1/problems/{foreign['id']}", headers=other_user.headers
    )
    assert still_there.status_code == 200

    unknown = await client.delete(f"/api/v1/problems/{uuid.uuid4()}", headers=user.headers)
    assert unknown.status_code == 404
