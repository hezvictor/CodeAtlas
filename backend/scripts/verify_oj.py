"""End-to-end acceptance check for the online judge.

Usage (with the compose stack running):

    cd backend
    uv run python -m scripts.verify_oj

The script registers a throwaway user, exercises problem CRUD, testdata/files,
zip/copy/download, C++17/Python3 judging, self-test, rejudge, SSE, statistics
and owner isolation, then removes the problems it created.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import uuid
import zipfile

import httpx

CPP_AC = "#include <bits/stdc++.h>\nint main(){long long a,b;std::cin>>a>>b;std::cout<<a+b;}\n"
CPP_WA = "#include <bits/stdc++.h>\nint main(){long long a,b;std::cin>>a>>b;std::cout<<a-b;}\n"
CPP_CE = "#include <bits/stdc++.h>\nint main( {\n"
CPP_TLE = "#include <bits/stdc++.h>\nint main(){while(true){}}\n"
PY_AC = "a,b=map(int,input().split())\nprint(a+b)\n"


class Checker:
    def __init__(self) -> None:
        self.passed = 0
        self.failed: list[str] = []

    def check(self, name: str, condition: bool, detail: str = "") -> None:
        if condition:
            self.passed += 1
            print(f"  PASS  {name}")
        else:
            self.failed.append(name)
            print(f"  FAIL  {name}{(': ' + detail) if detail else ''}")

    def summary(self) -> int:
        print(f"\n{self.passed} passed, {len(self.failed)} failed")
        if self.failed:
            print("failed checks: " + ", ".join(self.failed))
            return 1
        return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000/api/v1")
    parser.add_argument("--keep", action="store_true", help="keep created problems")
    args = parser.parse_args()

    c = Checker()
    client = httpx.Client(timeout=60)
    email = f"verify-{uuid.uuid4().hex[:10]}@example.com"
    password = "correct-horse-battery"
    base = args.base.rstrip("/")

    print("== auth ==")
    register = client.post(
        f"{base}/auth/register",
        json={"email": email, "password": password, "nickname": "验收用户"},
    )
    c.check("register", register.status_code == 201, register.text[:200])
    if register.status_code != 201:
        return c.summary()
    headers = {"Authorization": f"Bearer {register.json()['access_token']}"}

    print("== defaults ==")
    problems = client.get(f"{base}/problems", headers=headers, params={"page_size": 100})
    c.check("list problems", problems.status_code == 200)
    items = problems.json().get("items", [])
    c.check("5 default problems", len(items) == 5, str([item["title"] for item in items]))
    aplus = next((item for item in items if item["title"] == "A + B Problem"), None)
    c.check("A + B exists", aplus is not None)
    if aplus:
        detail = client.get(f"{base}/problems/{aplus['display_id']}", headers=headers).json()
        c.check(
            "A + B has testdata",
            detail["files_summary"].get("testdata", {}).get("count", 0) >= 5,
            json.dumps(detail["files_summary"], ensure_ascii=False),
        )
        files = client.get(f"{base}/problems/{aplus['id']}/files", headers=headers).json()
        names = {item["name"] for item in files["items"]}
        c.check("A + B testdata files", {"1.in", "1.out", "2.in", "2.out", "config.yaml"} <= names, str(names))

    print("== problem CRUD ==")
    created = client.post(
        f"{base}/problems",
        headers=headers,
        json={
            "title": f"验收题 {uuid.uuid4().hex[:6]}",
            "difficulty": "入门",
            "tags": ["验收", "A+B"],
            "statement": "输入 $a,b$，输出 $a+b$。",
            "input_description": "一行两个整数。",
            "output_description": "一个整数。",
            "examples": [{"input": "1 2", "output": "3"}],
            "constraints": "$1 \\le a,b \\le 10^9$。",
        },
    )
    c.check("create problem", created.status_code == 201, created.text[:300])
    if created.status_code != 201:
        return c.summary()
    problem = created.json()
    pid = problem["id"]
    short = problem["display_id"]

    by_short = client.get(f"{base}/problems/{short}", headers=headers)
    c.check("short id lookup", by_short.status_code == 200 and by_short.json()["id"] == pid)
    edited = client.patch(f"{base}/problems/{pid}", headers=headers, json={"title": "验收题（已编辑）"})
    c.check("edit problem", edited.status_code == 200 and edited.json()["title"] == "验收题（已编辑）")

    print("== files / config / zip / copy ==")
    upload = client.post(
        f"{base}/problems/{pid}/files",
        headers=headers,
        files=[
            ("files", ("1.in", b"1 2\n", "text/plain")),
            ("files", ("1.out", b"3\n", "text/plain")),
            ("files", ("2.in", b"40 2\n", "text/plain")),
            ("files", ("2.out", b"42\n", "text/plain")),
        ],
    )
    c.check("upload testdata", upload.status_code == 200 and len(upload.json()["uploaded"]) == 4, upload.text[:300])
    config = client.put(
        f"{base}/problems/{pid}/judge-config",
        headers=headers,
        json={"yaml": "type: default\ntime: 1s\nmemory: 256m\n"},
    )
    c.check("save config", config.status_code == 200 and len(config.json()["parsed"]["cases"]) == 2, config.text[:300])
    listed = client.get(f"{base}/problems/{pid}/files", headers=headers).json()
    c.check("config virtual file", "config.yaml" in {item["name"] for item in listed["items"]})

    zip_response = client.get(f"{base}/problems/{pid}/testdata.zip", headers=headers)
    c.check("download testdata zip", zip_response.status_code == 200)
    if zip_response.status_code == 200:
        archive = zipfile.ZipFile(io.BytesIO(zip_response.content))
        c.check("zip contains config", {"1.in", "1.out", "2.in", "2.out", "config.yaml"} <= set(archive.namelist()))

    copied = client.post(f"{base}/problems/{pid}/copy", headers=headers)
    c.check("copy problem", copied.status_code == 201 and copied.json()["title"].endswith("（副本）"))
    copy_id = copied.json()["id"] if copied.status_code == 201 else None
    if copy_id:
        copy_files = client.get(f"{base}/problems/{copy_id}/files", headers=headers).json()
        c.check("copy carries testdata", "1.in" in {item["name"] for item in copy_files["items"]})

    additional = client.post(
        f"{base}/problems/{pid}/files",
        headers=headers,
        params={"kind": "additional"},
        files={"files": ("notes.md", b"# notes\n", "text/markdown")},
    )
    c.check("upload additional file", additional.status_code == 200)
    read = client.get(f"{base}/problems/{pid}/files/notes.md", headers=headers, params={"kind": "additional"})
    c.check("read additional file", read.status_code == 200 and read.text == "# notes\n")
    deleted = client.delete(f"{base}/problems/{pid}/files/notes.md", headers=headers, params={"kind": "additional"})
    c.check("delete additional file", deleted.status_code == 204)

    zip_problem = client.post(
        f"{base}/problems",
        headers=headers,
        json={
            "title": "ZIP 验收题",
            "difficulty": "入门",
            "tags": [],
            "statement": "s",
            "input_description": "i",
            "output_description": "o",
            "examples": [],
            "constraints": "c",
        },
    ).json()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("data/1.in", "1 2\n")
        archive.writestr("data/1.out", "3\n")
        archive.writestr("data/config.yaml", "type: default\ntime: 1s\nmemory: 256m\n")
    imported = client.post(
        f"{base}/problems/{zip_problem['id']}/files/import-zip",
        headers=headers,
        files={"file": ("data.zip", buffer.getvalue(), "application/zip")},
    )
    c.check("zip import", imported.status_code == 200 and "1.in" in imported.json()["imported"], imported.text[:300])

    print("== judging ==")
    def submit(code: str, language: str = "cpp17", run: bool = False, input_text: str = "") -> dict:
        endpoint = "/submissions/run" if run else "/submissions"
        payload = {"problem_id": pid, "language": language, "code": code}
        if run:
            payload["input"] = input_text
        response = client.post(f"{base}{endpoint}", headers=headers, json=payload)
        c.check(f"submit {language}{' run' if run else ''}", response.status_code == 202, response.text[:200])
        if response.status_code != 202:
            return {}
        return response.json()

    def wait(submission_id: str, timeout: int = 90) -> dict:
        for _ in range(timeout):
            detail = client.get(f"{base}/submissions/{submission_id}", headers=headers).json()
            if detail["status"] not in (0, 20, 21, 22):
                return detail
            time.sleep(1)
        return {"status": -1, "cases": []}

    print("== all default problems judgeable ==")
    default_solutions = {
        "Hello World": '#include <bits/stdc++.h>\nint main(){std::cout<<"Hello World";}\n',
        "基础输入输出": "#include <bits/stdc++.h>\nint main(){long long n;double x;std::cin>>n>>x;std::cout<<n<<\" \"<<x;}\n",
        "分支判断": '#include <bits/stdc++.h>\nint main(){long long n;std::cin>>n;std::cout<<(n>0?"positive":n<0?"negative":"zero");}\n',
        "简单循环": "#include <bits/stdc++.h>\nint main(){long long n,s=0;std::cin>>n;for(long long i=1;i<=n;i++)s+=i;std::cout<<s;}\n",
    }
    for title, code in default_solutions.items():
        target = next((item for item in items if item["title"] == title), None)
        if not target:
            c.check(f"default {title} exists", False)
            continue
        response = client.post(
            f"{base}/submissions",
            headers=headers,
            json={"problem_id": target["id"], "language": "cpp17", "code": code},
        )
        if response.status_code != 202:
            c.check(f"default {title} submit", False, response.text[:200])
            continue
        detail = wait(response.json()["id"])
        c.check(f"default {title} AC", detail.get("status") == 1, str(detail)[:400])

    ac = submit(CPP_AC)
    ac_detail = wait(ac.get("id", ""))
    c.check("C++17 AC", ac_detail.get("status") == 1 and ac_detail.get("score") == 100, str(ac_detail)[:500])

    wa = submit(CPP_WA)
    wa_detail = wait(wa.get("id", ""))
    c.check("WA", wa_detail.get("status") == 2 and bool(wa_detail.get("cases")), str(wa_detail)[:500])

    ce = submit(CPP_CE)
    ce_detail = wait(ce.get("id", ""))
    c.check("CE", ce_detail.get("status") == 7 and bool(ce_detail.get("compile_output")), str(ce_detail)[:500])

    tle = submit(CPP_TLE)
    tle_detail = wait(tle.get("id", ""))
    c.check("TLE", tle_detail.get("status") == 3, str(tle_detail)[:500])

    py = submit(PY_AC, "python3")
    py_detail = wait(py.get("id", ""))
    c.check("Python3 AC", py_detail.get("status") == 1, str(py_detail)[:500])

    run = submit(CPP_AC, run=True, input_text="40 2\n")
    run_detail = wait(run.get("id", ""))
    c.check("self test stdout", run_detail.get("status") == 1 and run_detail.get("stdout", "").strip() == "42", str(run_detail)[:500])

    print("== submissions / statistics / SSE ==")
    listing = client.get(f"{base}/submissions", headers=headers).json()
    c.check("submission list", listing.get("total", 0) >= 5, str(listing.get("total")))
    detail = client.get(f"{base}/submissions/{ac['id']}", headers=headers)
    c.check("submission detail", detail.status_code == 200 and detail.json()["code"] == CPP_AC)
    stats = client.get(f"{base}/problems/{pid}/statistics", headers=headers).json()
    c.check("statistics", stats.get("total_submissions", 0) >= 5 and stats.get("accepted_submissions", 0) >= 1, str(stats)[:500])

    sse_id = submit(CPP_AC).get("id")
    sse_events: list[str] = []
    if sse_id:
        with client.stream("GET", f"{base}/submissions/{sse_id}/stream", headers=headers, timeout=90) as stream:
            for line in stream.iter_lines():
                if line.startswith("event:"):
                    sse_events.append(line.split(":", 1)[1].strip())
                if line.startswith("event: done"):
                    break
        c.check(
            "SSE snapshot/case/done",
            "snapshot" in sse_events and ({"case", "done"} & set(sse_events)),
            str(sse_events),
        )

    print("== rejudge ==")
    rejudge_one = client.post(f"{base}/submissions/{ac['id']}/rejudge", headers=headers)
    c.check("rejudge one", rejudge_one.status_code == 202)
    c.check("rejudge one AC again", wait(ac["id"]).get("status") == 1)

    rejudge_all = client.post(f"{base}/problems/{pid}/rejudge", headers=headers)
    c.check("rejudge whole problem", rejudge_all.status_code == 200 and rejudge_all.json().get("queued", 0) >= 1, rejudge_all.text[:200])
    c.check("rejudge whole AC again", wait(ac["id"]).get("status") == 1)

    print("== isolation ==")
    other_email = f"verify-other-{uuid.uuid4().hex[:8]}@example.com"
    other = client.post(
        f"{base}/auth/register",
        json={"email": other_email, "password": password, "nickname": "另一个验收用户"},
    )
    if other.status_code == 201:
        other_headers = {"Authorization": f"Bearer {other.json()['access_token']}"}
        foreign = client.get(f"{base}/problems/{pid}", headers=other_headers)
        c.check("owner isolation", foreign.status_code == 404, str(foreign.status_code))
    else:
        c.check("other user register", False, other.text[:200])

    print("== cleanup ==")
    if not args.keep:
        for identifier in [pid, copy_id, zip_problem["id"]]:
            if identifier:
                client.delete(f"{base}/problems/{identifier}", headers=headers)
        c.check("cleanup", client.get(f"{base}/problems/{pid}", headers=headers).status_code == 404)

    return c.summary()


if __name__ == "__main__":
    sys.exit(main())
