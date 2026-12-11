"""执行引擎与本地流水线测试公共辅助函数。"""
from __future__ import annotations

import time

from fastapi.testclient import TestClient

from tests.conftest import create_admin_and_login


def setup_execution_project(client: TestClient, username: str = "exec_owner") -> tuple[dict[str, str], int]:
    _, tok = create_admin_and_login(client, username, f"{username}@example.com")
    headers = {"Authorization": f"Bearer {tok}"}
    slug = f"exec-org-{username}".replace("_", "-")
    org_resp = client.post(
        "/api/v1/organizations",
        headers=headers,
        json={"name": f"执行引擎组织-{username}", "slug": slug},
    )
    assert org_resp.status_code == 201, org_resp.text
    org_id = org_resp.json()["id"]
    proj_resp = client.post(
        "/api/v1/projects",
        headers=headers,
        json={"organization_id": org_id, "name": "原生本地流水线项目", "key": f"LOC{username[:4].upper()}"},
    )
    assert proj_resp.status_code == 201, proj_resp.text
    pid = proj_resp.json()["id"]
    return headers, pid


def wait_job_status(client: TestClient, headers: dict[str, str], pid: int, job_id: int, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/projects/{pid}/jobs/{job_id}", headers=headers)
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in {"succeeded", "failed", "cancelled", "timed_out"}:
            return last
        time.sleep(0.1)
    return last


def wait_pipeline_run(client: TestClient, headers: dict[str, str], pid: int, run_id: int, timeout: float = 30.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/projects/{pid}/pipeline-runs/{run_id}", headers=headers)
        assert r.status_code == 200, r.text
        last = r.json()
        if last["status"] in {"succeeded", "failed", "cancelled", "timed_out"}:
            return last
        time.sleep(0.15)
    return last



def wait_case_run(client: TestClient, headers: dict[str, str], pid: int, run_id: int, timeout: float = 30.0) -> dict:
    """等待用例直接运行的自动部分结束（finished_at 非空，或只剩待登记的手工结果）。"""
    deadline = time.time() + timeout
    run: dict = {}
    while time.time() < deadline:
        run = client.get(f"/api/v1/projects/{pid}/test-runs/{run_id}", headers=headers).json()
        if run.get("finished_at"):
            return run
        if run.get("job_id"):
            job = client.get(f"/api/v1/projects/{pid}/jobs/{run['job_id']}", headers=headers).json()
            if job.get("status") in {"succeeded", "failed", "cancelled", "timed_out"}:
                return client.get(f"/api/v1/projects/{pid}/test-runs/{run_id}", headers=headers).json()
        time.sleep(0.2)
    raise AssertionError(f"用例运行 #{run_id} 未在 {timeout}s 内结束：{run}")


def wait_web_run(client: TestClient, headers: dict[str, str], pid: int, run_id: int, timeout: float = 30.0) -> dict:
    """轮询等待异步 Web UI 测试运行进入终态。"""
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        r = client.get(f"/api/v1/projects/{pid}/test-runs/{run_id}", headers=headers)
        assert r.status_code == 200, r.text
        last = r.json()
        if last.get("status") not in {"queued", "running"}:
            return last
        time.sleep(0.15)
    raise AssertionError(f"Web UI 运行 #{run_id} 未在 {timeout}s 内进入终态：{last}")
