"""Integration tests for problem share codes."""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.integration


async def _problem_with_data(client, headers) -> dict:
    created = await client.post(
        "/api/v1/problems",
        headers=headers,
        json={
            "title": "分享测试题",
            "difficulty": "入门",
            "tags": ["分支判断"],
            "statement": "输入一个整数，输出它的符号。",
            "input_description": "一个整数。",
            "output_description": "positive / negative / zero。",
            "examples": [{"input": "1", "output": "positive"}],
            "constraints": "整数。",
        },
    )
    problem = created.json()
    await client.post(
        f"/api/v1/problems/{problem['id']}/files",
        headers=headers,
        files=[
            ("files", ("1.in", b"1\n", "text/plain")),
            ("files", ("1.out", b"positive\n", "text/plain")),
        ],
    )
    return problem


async def test_share_create_preview_import_and_revoke(client, user, other_user):
    problem = await _problem_with_data(client, user.headers)

    created = await client.post(
        f"/api/v1/problems/{problem['id']}/share",
        headers=user.headers,
        json={"include_testdata": True, "expires_in_days": 30},
    )
    assert created.status_code == 201, created.text
    share = created.json()
    assert share["display_code"].startswith("CA-")
    assert len(share["display_code"]) == 17

    preview = await client.get(f"/api/v1/problem-shares/{share['display_code']}", headers=other_user.headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["title"] == "分享测试题"
    assert preview.json()["testdata_count"] == 1

    imported = await client.post(
        f"/api/v1/problem-shares/{share['display_code']}/import", headers=other_user.headers,
    )
    assert imported.status_code == 200, imported.text
    copy = imported.json()
    assert copy["title"] == "分享测试题"
    assert copy["source_type"] == "shared"
    assert copy["testdata_status"] == "manual"
    assert copy["files_summary"]["testdata"]["count"] == 3

    again = await client.post(
        f"/api/v1/problem-shares/{share['display_code']}/import", headers=other_user.headers,
    )
    assert again.status_code == 200
    assert again.json()["title"] == "分享测试题（分享）"

    revoked = await client.delete(f"/api/v1/problem-shares/{share['id']}", headers=user.headers)
    assert revoked.status_code == 204
    missing = await client.get(f"/api/v1/problem-shares/{share['display_code']}", headers=other_user.headers)
    assert missing.status_code == 404


async def test_share_without_testdata_and_invalid_codes(client, user, other_user):
    problem = await _problem_with_data(client, user.headers)
    created = await client.post(
        f"/api/v1/problems/{problem['id']}/share",
        headers=user.headers,
        json={"include_testdata": False, "expires_in_days": 1},
    )
    share = created.json()
    imported = await client.post(
        f"/api/v1/problem-shares/{share['display_code']}/import", headers=other_user.headers,
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["testdata_status"] == "missing"

    assert (await client.get("/api/v1/problem-shares/NOT-A-CODE", headers=user.headers)).status_code == 404
