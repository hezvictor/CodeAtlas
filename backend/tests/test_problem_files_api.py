"""Testdata/config/zip/copy API tests."""

import io
import zipfile

import pytest

pytestmark = pytest.mark.integration


async def _problem(client, headers):
    response = await client.post(
        "/api/v1/problems",
        headers=headers,
        json={
            "title": "Files",
            "difficulty": "入门",
            "tags": [],
            "statement": "s",
            "input_description": "i",
            "output_description": "o",
            "examples": [{"input": "1 2", "output": "3"}],
            "constraints": "c",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _upload_pair(client, headers, problem_id):
    response = await client.post(
        f"/api/v1/problems/{problem_id}/files",
        headers=headers,
        params={"kind": "testdata"},
        files=[
            ("files", ("1.in", b"1 2\n", "text/plain")),
            ("files", ("1.out", b"3\n", "text/plain")),
            ("files", ("2.in", b"4 5\n", "text/plain")),
            ("files", ("2.out", b"9\n", "text/plain")),
        ],
    )
    assert response.status_code == 200, response.text


async def test_files_config_zip_and_copy(client, user):
    problem = await _problem(client, user.headers)
    await _upload_pair(client, user.headers, problem["id"])

    files = await client.get(f"/api/v1/problems/{problem['id']}/files", headers=user.headers)
    names = {item["name"] for item in files.json()["items"]}
    assert {"1.in", "1.out", "2.in", "2.out", "config.yaml"} <= names
    assert any(item["synthetic"] for item in files.json()["items"])

    config = await client.put(
        f"/api/v1/problems/{problem['id']}/judge-config",
        headers=user.headers,
        json={"yaml": "type: default\ntime: 1s\nmemory: 256m\n"},
    )
    assert config.status_code == 200, config.text
    assert len(config.json()["parsed"]["cases"]) == 2

    zip_response = await client.get(
        f"/api/v1/problems/{problem['id']}/testdata.zip", headers=user.headers
    )
    assert zip_response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(zip_response.content))
    assert {"1.in", "1.out", "2.in", "2.out", "config.yaml"} == set(archive.namelist())

    text = await client.get(
        f"/api/v1/problems/{problem['id']}/files/1.in", headers=user.headers
    )
    assert text.text == "1 2\n"

    renamed = await client.patch(
        f"/api/v1/problems/{problem['id']}/files/1.in",
        headers=user.headers,
        json={"new_name": "a.in"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "a.in"

    deleted = await client.delete(
        f"/api/v1/problems/{problem['id']}/files/a.in", headers=user.headers
    )
    assert deleted.status_code == 204

    copied = await client.post(
        f"/api/v1/problems/{problem['id']}/copy", headers=user.headers
    )
    assert copied.status_code == 201, copied.text
    copied_id = copied.json()["id"]
    copied_files = await client.get(
        f"/api/v1/problems/{copied_id}/files", headers=user.headers
    )
    assert "1.out" in {item["name"] for item in copied_files.json()["items"]}


async def test_zip_import_with_config(client, user):
    problem = await _problem(client, user.headers)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("data/1.in", "1 2\n")
        archive.writestr("data/1.out", "3\n")
        archive.writestr("data/config.yaml", "type: default\ntime: 1s\nmemory: 256m\n")
    response = await client.post(
        f"/api/v1/problems/{problem['id']}/files/import-zip",
        headers=user.headers,
        params={"kind": "testdata"},
        files={"file": ("testdata.zip", buffer.getvalue(), "application/zip")},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert "1.in" in body["imported"]
    assert "config.yaml" in body["imported"]
    config = await client.get(
        f"/api/v1/problems/{problem['id']}/judge-config", headers=user.headers
    )
    assert len(config.json()["parsed"]["cases"]) == 1


async def test_file_owner_isolation(client, user, other_user):
    problem = await _problem(client, user.headers)
    await _upload_pair(client, user.headers, problem["id"])
    response = await client.get(
        f"/api/v1/problems/{problem['id']}/files", headers=other_user.headers
    )
    assert response.status_code == 404


async def test_additional_files_and_config_virtual_file(client, user):
    problem = await _problem(client, user.headers)
    await _upload_pair(client, user.headers, problem["id"])

    additional = await client.post(
        f"/api/v1/problems/{problem['id']}/files",
        headers=user.headers,
        params={"kind": "additional"},
        files={"files": ("notes.md", b"# notes\n", "text/markdown")},
    )
    assert additional.status_code == 200, additional.text
    listed = await client.get(
        f"/api/v1/problems/{problem['id']}/files",
        headers=user.headers,
        params={"kind": "additional"},
    )
    assert [item["name"] for item in listed.json()["items"]] == ["notes.md"]

    created = await client.put(
        f"/api/v1/problems/{problem['id']}/files/extra.txt",
        headers=user.headers,
        params={"kind": "additional"},
        json={"content": "hello"},
    )
    assert created.status_code == 200, created.text
    renamed = await client.patch(
        f"/api/v1/problems/{problem['id']}/files/extra.txt",
        headers=user.headers,
        params={"kind": "additional"},
        json={"new_name": "renamed.txt"},
    )
    assert renamed.status_code == 200

    config_text = await client.get(
        f"/api/v1/problems/{problem['id']}/files/config.yaml", headers=user.headers
    )
    assert config_text.status_code == 200
    assert "time:" in config_text.text

    bad_config = await client.put(
        f"/api/v1/problems/{problem['id']}/judge-config",
        headers=user.headers,
        json={"yaml": "type: interactive\n"},
    )
    assert bad_config.status_code == 422
    assert bad_config.json()["code"] == "INVALID_CONFIG"

    reset = await client.delete(
        f"/api/v1/problems/{problem['id']}/files/config.yaml", headers=user.headers
    )
    assert reset.status_code == 204

    download = await client.get(
        f"/api/v1/problems/{problem['id']}/files/1.in",
        headers=user.headers,
        params={"download": 1},
        follow_redirects=False,
    )
    assert download.status_code in {302, 307}

    bad_kind = await client.get(
        f"/api/v1/problems/{problem['id']}/files",
        headers=user.headers,
        params={"kind": "wrong"},
    )
    assert bad_kind.status_code == 422


async def test_zip_path_traversal_is_rejected(client, user):
    problem = await _problem(client, user.headers)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../evil.in", "x")
    response = await client.post(
        f"/api/v1/problems/{problem['id']}/files/import-zip",
        headers=user.headers,
        files={"file": ("evil.zip", buffer.getvalue(), "application/zip")},
    )
    assert response.status_code in {400, 422}
