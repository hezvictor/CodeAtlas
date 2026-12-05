"""Smoke tests for the new problem/file/submission API surface."""

import pytest

pytestmark = pytest.mark.integration


async def test_registration_receives_default_templates(client, user):
    response = await client.get("/api/v1/problems", headers=user.headers, params={"page_size": 100})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total"] == 5
    titles = {item["title"] for item in body["items"]}
    assert "A + B Problem" in titles
    assert all(item["display_id"] for item in body["items"])
    assert all(item["supported_languages"] == ["cpp17", "python3"] for item in body["items"])


async def test_create_upload_config_and_submit(client, user):
    create = await client.post(
        "/api/v1/problems",
        headers=user.headers,
        json={
            "title": "Smoke A+B",
            "difficulty": "入门",
            "tags": ["输入输出"],
            "statement": "输入两个整数，输出和。",
            "input_description": "两个整数。",
            "output_description": "一个整数。",
            "examples": [{"input": "1 2", "output": "3"}],
            "constraints": "1 <= a, b <= 10^9",
        },
    )
    assert create.status_code == 201, create.text
    problem = create.json()
    problem_id = problem["id"]

    upload = await client.post(
        f"/api/v1/problems/{problem_id}/files",
        headers=user.headers,
        params={"kind": "testdata"},
        files=[
            ("files", ("1.in", b"1 2\n", "text/plain")),
            ("files", ("1.out", b"3\n", "text/plain")),
            ("files", ("2.in", b"1000000000 1000000000\n", "text/plain")),
            ("files", ("2.out", b"2000000000\n", "text/plain")),
        ],
    )
    assert upload.status_code == 200, upload.text
    assert len(upload.json()["uploaded"]) == 4

    config = await client.put(
        f"/api/v1/problems/{problem_id}/judge-config",
        headers=user.headers,
        json={"yaml": "type: default\ntime: 1s\nmemory: 256m\n"},
    )
    assert config.status_code == 200, config.text
    assert len(config.json()["parsed"]["cases"]) == 2

    files = await client.get(
        f"/api/v1/problems/{problem_id}/files", headers=user.headers
    )
    names = {item["name"] for item in files.json()["items"]}
    assert {"1.in", "1.out", "2.in", "2.out", "config.yaml"} <= names

    submit = await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={
            "problem_id": problem_id,
            "language": "cpp17",
            "code": "#include <bits/stdc++.h>\nint main(){long long a,b;std::cin>>a>>b;std::cout<<a+b;}\\n",
        },
    )
    assert submit.status_code == 202, submit.text
    submission_id = submit.json()["id"]

    detail = await client.get(
        f"/api/v1/submissions/{submission_id}", headers=user.headers
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == 0
    assert detail.json()["type"] == "submit"

    listing = await client.get("/api/v1/submissions", headers=user.headers)
    assert listing.status_code == 200, listing.text
    assert listing.json()["total"] == 1


async def test_file_owner_isolation(client, user, other_user):
    create = await client.post(
        "/api/v1/problems",
        headers=user.headers,
        json={
            "title": "Private",
            "difficulty": "入门",
            "tags": [],
            "statement": "x",
            "input_description": "x",
            "output_description": "x",
            "examples": [],
            "constraints": "x",
        },
    )
    problem_id = create.json()["id"]
    response = await client.get(
        f"/api/v1/problems/{problem_id}", headers=other_user.headers
    )
    assert response.status_code == 404
