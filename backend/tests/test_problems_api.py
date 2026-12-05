"""Problem API tests: CRUD, short ids, filters, copy and owner boundaries."""

import uuid

import pytest

pytestmark = pytest.mark.integration


def problem_payload(**overrides):
    payload = {
        "title": "Two Sum",
        "difficulty": "简单",
        "tags": ["数组"],
        "statement": "Find two numbers that add up to target.",
        "input_description": "An integer array and a target integer.",
        "output_description": "Two indices.",
        "examples": [{"input": "2 7 11 15", "output": "0 1"}],
        "constraints": "2 <= n <= 10^4",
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
    response = await client.post(
        "/api/v1/problems",
        headers=user.headers,
        json=problem_payload(
            title="  Two Sum  ",
            statement="  Find two numbers.  ",
            tags=[" dp ", "dp", "", "graph"],
        ),
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["title"] == "Two Sum"
    assert body["statement"] == "Find two numbers."
    assert body["tags"] == ["dp", "graph"]
    assert body["supported_languages"] == ["cpp17", "python3"]
    assert body["source_type"] == "user"
    assert body["slug"].startswith("custom-")
    assert body["display_id"] >= 1
    assert len(body["examples"]) == 1
    assert body["examples"][0]["input"] == "2 7 11 15"
    assert body["examples"][0]["output"] == "0 1"


async def test_create_problem_rejects_empty_supported_languages(client, user):
    response = await client.post(
        "/api/v1/problems",
        headers=user.headers,
        json=problem_payload(supported_languages=[]),
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_create_problem_rejects_unknown_language(client, user):
    response = await client.post(
        "/api/v1/problems",
        headers=user.headers,
        json=problem_payload(supported_languages=["java"]),
    )

    assert response.status_code == 422


async def test_list_problems_only_returns_own_library(client, session, user, other_user):
    first = await _create_problem(client, user.headers, title="Mine One")
    second = await _create_problem(client, user.headers, title="Mine Two")
    foreign = await _create_problem(client, other_user.headers, title="Theirs")

    response = await client.get(
        "/api/v1/problems", headers=user.headers, params={"page_size": 100}
    )

    assert response.status_code == 200
    body = response.json()
    ids = {item["id"] for item in body["items"]}
    assert {first["id"], second["id"]} <= ids
    assert foreign["id"] not in ids
    assert body["total"] == 7  # five registration defaults + two created


async def test_list_problems_paginates_with_page_and_page_size(client, user):
    created = [
        await _create_problem(client, user.headers, title=f"Problem {index}")
        for index in range(3)
    ]

    first_page = await client.get(
        "/api/v1/problems", headers=user.headers, params={"page": 1, "page_size": 2}
    )
    body = first_page.json()
    assert first_page.status_code == 200
    assert body["page"] == 1 and body["page_size"] == 2 and body["total"] == 8
    assert len(body["items"]) == 2

    second_page = await client.get(
        "/api/v1/problems", headers=user.headers, params={"page": 2, "page_size": 2}
    )
    second_body = second_page.json()
    assert second_body["page"] == 2
    assert len(second_body["items"]) == 2
    assert {item["id"] for item in second_body["items"]}.isdisjoint(
        {item["id"] for item in body["items"]}
    )

    empty = await client.get(
        "/api/v1/problems", headers=user.headers, params={"page": 99, "page_size": 2}
    )
    assert empty.json()["items"] == []
    assert empty.json()["total"] == 8
    assert {item["id"] for item in created} <= set(
        item["id"] for item in (await client.get(
            "/api/v1/problems", headers=user.headers, params={"page_size": 100}
        )).json()["items"]
    )


async def test_list_problems_filters_by_query_difficulty_and_tag(client, user):
    await _create_problem(
        client, user.headers, title="Alpha", difficulty="困难", tags=["dp"]
    )
    await _create_problem(
        client, user.headers, title="Beta", difficulty="简单", tags=["graph"]
    )

    by_query = await client.get(
        "/api/v1/problems", headers=user.headers, params={"query": "alph"}
    )
    assert [item["title"] for item in by_query.json()["items"]] == ["Alpha"]

    by_difficulty = await client.get(
        "/api/v1/problems", headers=user.headers, params={"difficulty": "困难"}
    )
    assert {item["title"] for item in by_difficulty.json()["items"]} == {"Alpha"}

    by_tag = await client.get(
        "/api/v1/problems", headers=user.headers, params={"tag": "graph"}
    )
    assert {item["title"] for item in by_tag.json()["items"]} == {"Beta"}


async def test_facets_only_include_own_distinct_values(client, user):
    await _create_problem(client, user.headers, title="A", difficulty="困难", tags=["z", "a"])
    await _create_problem(client, user.headers, title="B", difficulty="简单", tags=["a"])

    response = await client.get("/api/v1/problems/facets", headers=user.headers)
    body = response.json()
    assert "困难" in body["difficulties"]
    assert "a" in body["tags"]
    assert "z" in body["tags"]


async def test_problem_detail_hides_other_users_problem(client, user, other_user):
    foreign = await _create_problem(client, other_user.headers)

    response = await client.get(
        f"/api/v1/problems/{foreign['id']}", headers=user.headers
    )
    assert response.status_code == 404


async def test_problem_detail_accepts_uuid_and_short_id(client, user):
    problem = await _create_problem(client, user.headers)
    by_uuid = await client.get(f"/api/v1/problems/{problem['id']}", headers=user.headers)
    by_short = await client.get(
        f"/api/v1/problems/{problem['display_id']}", headers=user.headers
    )
    assert by_uuid.status_code == 200
    assert by_short.status_code == 200
    assert by_uuid.json()["id"] == by_short.json()["id"]


async def test_update_problem_only_applies_provided_fields(client, user):
    problem = await _create_problem(client, user.headers)

    response = await client.patch(
        f"/api/v1/problems/{problem['id']}",
        headers=user.headers,
        json={"title": "新标题"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "新标题"
    assert body["statement"] == problem["statement"]
    assert body["time_limit_ms"] == 1000


async def test_update_problem_rejects_empty_payload_and_languages(client, user):
    problem = await _create_problem(client, user.headers)

    empty = await client.patch(
        f"/api/v1/problems/{problem['id']}", headers=user.headers, json={}
    )
    assert empty.status_code == 422

    languages = await client.patch(
        f"/api/v1/problems/{problem['id']}",
        headers=user.headers,
        json={"supported_languages": []},
    )
    assert languages.status_code == 422


async def test_update_problem_hides_other_users_problem(client, user, other_user):
    foreign = await _create_problem(client, other_user.headers)
    response = await client.patch(
        f"/api/v1/problems/{foreign['id']}",
        headers=user.headers,
        json={"title": "hacked"},
    )
    assert response.status_code == 404


async def test_delete_problem_removes_own_problem(client, user):
    problem = await _create_problem(client, user.headers)
    response = await client.delete(
        f"/api/v1/problems/{problem['id']}", headers=user.headers
    )
    assert response.status_code == 204

    detail = await client.get(
        f"/api/v1/problems/{problem['id']}", headers=user.headers
    )
    assert detail.status_code == 404


async def test_delete_problem_cannot_touch_other_users_problem(client, user, other_user):
    foreign = await _create_problem(client, other_user.headers)
    response = await client.delete(
        f"/api/v1/problems/{foreign['id']}", headers=user.headers
    )
    assert response.status_code == 404

    still_there = await client.get(
        f"/api/v1/problems/{foreign['id']}", headers=other_user.headers
    )
    assert still_there.status_code == 200


async def test_copy_problem_creates_independent_copy(client, user):
    source = await _create_problem(client, user.headers, title="Original")
    response = await client.post(
        f"/api/v1/problems/{source['id']}/copy", headers=user.headers
    )

    assert response.status_code == 201, response.text
    copied = response.json()
    assert copied["id"] != source["id"]
    assert copied["display_id"] != source["display_id"]
    assert copied["title"] == "Original（副本）"
    assert copied["statement"] == source["statement"]
    assert copied["source_type"] == "user"
    assert uuid.UUID(copied["id"])
