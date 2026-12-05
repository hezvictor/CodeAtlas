"""Submission creation, listing and rejudge API tests (no judge worker needed)."""

import uuid

import pytest

from app.judge import status
from app.models import Submission, SubmissionCase

pytestmark = pytest.mark.integration

CPP = "#include <bits/stdc++.h>\nint main(){long long a,b;std::cin>>a>>b;std::cout<<a+b;}\n"


async def _problem_with_data(client, headers):
    created = await client.post(
        "/api/v1/problems",
        headers=headers,
        json={
            "title": "Submit",
            "difficulty": "入门",
            "tags": [],
            "statement": "s",
            "input_description": "i",
            "output_description": "o",
            "examples": [{"input": "1 2", "output": "3"}],
            "constraints": "c",
        },
    )
    problem = created.json()
    await client.post(
        f"/api/v1/problems/{problem['id']}/files",
        headers=headers,
        files=[
            ("files", ("1.in", b"1 2\n", "text/plain")),
            ("files", ("1.out", b"3\n", "text/plain")),
        ],
    )
    await client.put(
        f"/api/v1/problems/{problem['id']}/judge-config",
        headers=headers,
        json={"yaml": "type: default\ntime: 1s\nmemory: 256m\n"},
    )
    return problem


async def test_submit_list_detail_and_rejudge(client, user):
    problem = await _problem_with_data(client, user.headers)
    response = await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "cpp17", "code": CPP},
    )
    assert response.status_code == 202, response.text
    submission_id = response.json()["id"]

    listing = await client.get("/api/v1/submissions", headers=user.headers)
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["problem_title"] == "Submit"

    detail = await client.get(f"/api/v1/submissions/{submission_id}", headers=user.headers)
    assert detail.status_code == 200
    assert detail.json()["type"] == "submit"
    assert detail.json()["status"] == 0

    rejudge = await client.post(
        f"/api/v1/submissions/{submission_id}/rejudge", headers=user.headers
    )
    assert rejudge.status_code == 202


async def test_submit_is_blocked_when_testdata_is_missing_but_run_is_allowed(client, user):
    created = await client.post(
        "/api/v1/problems",
        headers=user.headers,
        json={
            "title": "No data", "difficulty": "入门", "tags": [], "statement": "s",
            "input_description": "i", "output_description": "o",
            "examples": [{"input": "1", "output": "1"}], "constraints": "c",
        },
    )
    problem = created.json()
    assert problem["testdata_status"] == "missing"

    blocked = await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "cpp17", "code": CPP},
    )
    assert blocked.status_code == 422
    assert blocked.json()["code"] == "TESTDATA_NOT_READY"

    self_test = await client.post(
        "/api/v1/submissions/run",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "python3", "code": "print(1)", "input": ""},
    )
    assert self_test.status_code == 202, self_test.text


async def test_run_submission_is_hidden_from_default_list(client, user):
    problem = await _problem_with_data(client, user.headers)
    response = await client.post(
        "/api/v1/submissions/run",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "python3", "code": "print(1)", "input": ""},
    )
    assert response.status_code == 202, response.text
    listing = await client.get("/api/v1/submissions", headers=user.headers)
    assert listing.json()["total"] == 0
    runs = await client.get(
        "/api/v1/submissions", headers=user.headers, params={"type": "run"}
    )
    assert runs.json()["total"] == 1


async def test_submission_is_owner_only(client, user, other_user):
    problem = await _problem_with_data(client, user.headers)
    response = await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "cpp17", "code": CPP},
    )
    submission_id = response.json()["id"]
    foreign = await client.get(
        f"/api/v1/submissions/{submission_id}", headers=other_user.headers
    )
    assert foreign.status_code == 404


async def test_submit_rejects_unsupported_language(client, user):
    problem = await _problem_with_data(client, user.headers)
    response = await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "java", "code": "class Main {}"},
    )
    assert response.status_code == 422


async def test_submit_rejects_problem_without_testdata(client, user):
    created = await client.post(
        "/api/v1/problems",
        headers=user.headers,
        json={
            "title": "No data",
            "difficulty": "入门",
            "tags": [],
            "statement": "s",
            "input_description": "i",
            "output_description": "o",
            "examples": [],
            "constraints": "c",
        },
    )
    response = await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={"problem_id": created.json()["id"], "language": "cpp17", "code": CPP},
    )
    assert response.status_code == 422


async def test_problem_statistics_endpoint(client, session, user):
    problem = await _problem_with_data(client, user.headers)
    response = await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "cpp17", "code": CPP},
    )
    submission_id = uuid.UUID(response.json()["id"])
    submission = await session.get(Submission, submission_id)
    submission.status = status.ACCEPTED
    submission.score = 100
    submission.time_ms = 10
    submission.memory_kb = 512
    session.add(
        SubmissionCase(
            submission_id=submission.id,
            case_no=1,
            status=status.ACCEPTED,
            score=100,
            time_ms=10,
            memory_kb=512,
        )
    )
    await session.commit()

    stats = await client.get(
        f"/api/v1/problems/{problem['id']}/statistics", headers=user.headers
    )
    assert stats.status_code == 200, stats.text
    body = stats.json()
    assert body["total_submissions"] == 1
    assert body["accepted_submissions"] == 1
    assert body["case_stats"][0]["passed"] == 1


async def test_rejudge_whole_problem_and_languages(client, session, user):
    problem = await _problem_with_data(client, user.headers)
    first = await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "cpp17", "code": CPP},
    )
    first_row = await session.get(Submission, uuid.UUID(first.json()["id"]))
    first_row.status = status.ACCEPTED
    await session.commit()
    await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "cpp17", "code": CPP},
    )
    response = await client.post(
        f"/api/v1/problems/{problem['id']}/rejudge", headers=user.headers
    )
    assert response.status_code == 200, response.text
    assert response.json()["queued"] == 2

    languages = await client.get("/api/v1/languages")
    assert languages.status_code == 200
    assert [item["id"] for item in languages.json()] == ["cpp17", "python3"]


async def test_sse_returns_terminal_snapshot(client, session, user):
    problem = await _problem_with_data(client, user.headers)
    created = await client.post(
        "/api/v1/submissions",
        headers=user.headers,
        json={"problem_id": problem["id"], "language": "cpp17", "code": CPP},
    )
    submission = await session.get(Submission, uuid.UUID(created.json()["id"]))
    submission.status = status.ACCEPTED
    submission.score = 100
    await session.commit()

    chunks: list[str] = []
    async with client.stream(
        "GET",
        f"/api/v1/submissions/{submission.id}/stream",
        headers=user.headers,
    ) as response:
        assert response.status_code == 200
        async for line in response.aiter_lines():
            chunks.append(line)
    text = "\n".join(chunks)
    assert "event: snapshot" in text
    assert '"status": 1' in text
