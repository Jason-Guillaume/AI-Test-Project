"""验证本机自动化工作区、真实子进程及执行记录的接口闭环。"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from tests.conftest import API, unique


@pytest.fixture()
def local_project(tmp_path, monkeypatch, api, admin):
    """配置隔离 Git 仓库和本机账号，并创建没有 Jenkins 连接的项目。"""
    root = tmp_path / "worktree"
    root.mkdir()

    def git(*args):
        """在隔离仓库运行 Git，不触碰用户工作区。"""
        return subprocess.check_output(["git", "-C", str(root), *args]).strip().decode()

    git("init", "-b", "local-test")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "测试")
    git("config", "commit.gpgsign", "false")
    passing = root / "通过 test.py"
    passing.write_text("print('已提交版本')\n")
    git("add", ".")
    git("commit", "-m", "初始版本")
    passing.write_text("import os\nprint('运行未提交脚本', os.environ['TEST_ENVIRONMENT'], flush=True)\n"
                       "assert 'DATABASE_URL' not in os.environ\n")
    (root / "fail.py").write_text("import sys\nprint('真实失败', file=sys.stderr)\nsys.exit(7)\n")
    (root / "timeout.py").write_text("import time\nprint('超时前日志', flush=True)\ntime.sleep(30)\n")
    (root / "long.py").write_text("print('x' * 220000 + '日志结尾')\n")
    outside = tmp_path / "outside.py"
    outside.write_text("raise Exception('不得执行')\n")
    (root / "escape.py").symlink_to(outside)
    project_id = api.post("/projects", username=admin, json={"name": unique("local")}).json()["id"]
    user_id = api.get("/me", username=admin).json()["id"]
    config = tmp_path / "automation.json"
    config.write_text(json.dumps([{
        "name": "本机试跑", "project_id": project_id, "user_id": user_id,
        "working_directory": str(root), "argv": [sys.executable, "-u"],
        "scripts": [passing.name, "fail.py", "timeout.py", "long.py", "escape.py", "../outside.py"],
        "environments": ["本机测试"], "timeout_seconds": 2,
    }]))
    monkeypatch.setattr(settings, "APP_ENV", "development")
    monkeypatch.setattr(settings, "AUTOMATION_LOCAL_PROFILES_FILE", str(config))
    url = f"/projects/{project_id}/automation-projects"
    created = api.post(url, username=admin, json={"name": "本地自动化"})
    assert created.status_code == 201, created.text
    project = created.json()
    assert project["integration_config_id"] is None
    assert project["binding_status"] == "LOCAL_ONLY"
    return root, git, project_id, project["id"], passing, api.headers(admin)


def test_local_results_and_version_evidence(client, local_project):
    """经真实鉴权接口运行成功、失败、超时和长日志，复查数据库中的结果。"""
    root, git, project_id, automation_id, passing, headers = local_project
    original_state = git("status", "--porcelain", "--untracked-files=all")
    with TestClient(client.app, client=("127.0.0.1", 12345), headers=headers) as local:
        profiles = local.get(f"{API}/projects/{project_id}/automation-local-profiles")
        assert profiles.status_code == 200, profiles.text
        assert set(profiles.json()[0]) == {"name", "scripts", "environments"}
        version = local.get(f"{API}/projects/{project_id}/automation-local-version", params={"profile": "本机试跑"}).json()
        assert version == {"commit_sha": git("rev-parse", "HEAD"), "branch": "local-test", "worktree_dirty": True}
        body = {
            "profile": "本机试跑", "environment_name": "本机测试",
            "branch": version["branch"], "commit_sha": version["commit_sha"],
        }
        trigger = f"{API}/automation-projects/{automation_id}/local-executions"
        results = []
        for index, (script, status, exit_code, output, truncated) in enumerate((
            (passing.name, "SUCCESS", 0, "运行未提交脚本 本机测试", False),
            ("fail.py", "FAILED", 7, "真实失败", False),
            ("timeout.py", "TIMEOUT", -9, "超时前日志", False),
            ("long.py", "SUCCESS", 0, "日志结尾", True),
        )):
            payload = {**body, "script": script, "idempotency_key": f"local-test-{index}"}
            response = local.post(trigger, json=payload)
            assert response.status_code == 201, response.text
            row = response.json()
            assert row["status"] == status
            assert row["provider_type"] == "LOCAL"
            assert row["actual_commit_sha"] == version["commit_sha"]
            assert row["local_execution"]["exit_code"] == exit_code
            assert row["local_execution"]["script_sha256"] == hashlib.sha256((root / script).read_bytes()).hexdigest()
            assert row["local_execution"]["worktree_dirty"]
            assert any(entry.startswith("?? fail.py") for entry in row["local_execution"]["worktree_status"])
            detail_path = f"{API}/automation-executions/{row['id']}"
            assert local.get(detail_path).json() == row
            log = local.get(f"{detail_path}/console-log").json()
            assert output in log["content"]
            assert log["truncated"] is truncated
            assert local.post(trigger, json=payload).json()["id"] == row["id"]
            results.append(row["id"])
        history = local.get(f"{API}/projects/{project_id}/automation-executions", params={"provider_type": "LOCAL"}).json()
        assert {item["id"] for item in history["items"]} == set(results)
        assert git("status", "--porcelain", "--untracked-files=all") == original_state
        assert local.post(f"{API}/automation-projects/{automation_id}/executions", json={}).status_code == 400


def test_local_rejects_wrong_scope_paths_and_revision(client, local_project, monkeypatch):
    """拒绝远程、生产、越界路径、任意命令及与预览不一致的版本。"""
    _, git, project_id, automation_id, passing, headers = local_project
    url = f"{API}/automation-projects/{automation_id}/local-executions"
    body = {"profile": "本机试跑", "script": passing.name, "commit_sha": git("rev-parse", "HEAD"),
            "branch": "local-test", "idempotency_key": "local-rejected"}
    assert client.post(url, headers=headers, json=body).status_code == 404
    with TestClient(client.app, client=("127.0.0.1", 12345), headers=headers) as local:
        assert local.post(url, json={**body, "branch": "other-branch"}).status_code == 409
        for script in ("escape.py", "../outside.py", "/bin/sh", "not-configured.py"):
            assert local.post(url, json={**body, "script": script}).status_code == 400
        assert local.post(url, json={**body, "argv": ["sh"]}).status_code == 422
        assert local.post(url, json={**body, "environment_name": "未配置环境"}).status_code == 400
        monkeypatch.setattr(settings, "APP_ENV", "production")
        assert local.post(url, json=body).status_code == 404
        assert local.get(f"{API}/projects/{project_id}/automation-executions").json()["total"] == 0
