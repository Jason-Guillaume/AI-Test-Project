"""定时 CI 流水线本地验收测试：覆盖 L01（Git 检出）、L02（pytest 真实结果）、L03（Allure 2 报告）、L05（权威口径）与 L07（权限与安全）。"""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.automation.allure_publisher import build_canonical_summary
from app.modules.automation.git_checkout import validate_git_source_url
from app.modules.reports.models import PublicReport
from tests.conftest import create_admin_and_login, register_and_login


def _setup_project(client: TestClient, username: str) -> tuple[dict[str, str], int]:
    _, token = create_admin_and_login(client, username, f"{username}@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    slug = f"org-{username.replace('_', '-')}"
    key = username.replace("_", "")[:10].upper()
    org = client.post("/api/v1/organizations", headers=headers, json={"name": f"Org-{username}", "slug": slug})
    assert org.status_code == 201, org.text
    proj = client.post(
        "/api/v1/projects",
        headers=headers,
        json={"organization_id": org.json()["id"], "name": f"Proj-{username}", "key": key},
    )
    assert proj.status_code == 201, proj.text
    return headers, proj.json()["id"]


def _wait_run(client: TestClient, headers: dict[str, str], project_id: int, run_id: int, timeout: float = 35.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/projects/{project_id}/pipeline-runs/{run_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["status"] in {"succeeded", "failed", "cancelled", "timed_out"}:
            return last
        time.sleep(0.2)
    raise AssertionError(f"流水线运行超时：{last}")


def _create_bare_git_fixture(root: Path) -> tuple[Path, str, str]:
    """创建包含 2 个提交与 2 个分支（main / release/ci）的真实裸 Git 仓库夹具。"""
    bare = root / "remote.git"
    work = root / "work"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    subprocess.run(["git", "clone", str(bare), str(work)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ci@example.com"], cwd=str(work), check=True)
    subprocess.run(["git", "config", "user.name", "CI Fixture"], cwd=str(work), check=True)
    subprocess.run(["git", "checkout", "-b", "main"], cwd=str(work), check=True, capture_output=True)

    (work / "test_suite_a.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.parametrize('x', [1, 2])\n"
        "def test_param_pass(x):\n"
        "    assert x > 0\n\n"
        "def test_assert_fail():\n"
        "    assert 1 == 2, '刻意断言失败'\n\n"
        "@pytest.fixture\n"
        "def broken_fix():\n"
        "    raise RuntimeError('fixture 异常')\n\n"
        "def test_fixture_error(broken_fix):\n"
        "    assert True\n\n"
        "@pytest.mark.skip(reason='跳过示例')\n"
        "def test_skip_demo():\n"
        "    assert False\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(work), check=True)
    subprocess.run(["git", "commit", "-m", "commit-1: mixed pytest suite"], cwd=str(work), check=True, capture_output=True)
    sha1 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(work), check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "push", "origin", "main"], cwd=str(work), check=True, capture_output=True)

    subprocess.run(["git", "checkout", "-b", "release/ci"], cwd=str(work), check=True, capture_output=True)
    (work / "test_suite_b.py").write_text(
        "def test_release_pass():\n    assert 2 + 2 == 4\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(work), check=True)
    subprocess.run(["git", "commit", "-m", "commit-2: add release suite"], cwd=str(work), check=True, capture_output=True)
    sha2 = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(work), check=True, capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "push", "origin", "release/ci"], cwd=str(work), check=True, capture_output=True)
    return bare, sha1, sha2


def test_l01_l02_l03_l05_l07_git_pytest_allure_and_security(client: TestClient) -> None:
    """端到端覆盖 L01/L02/L03/L05/L07：真实 Git 检出、混合 pytest、双分片 Allure 2、口径一致与令牌安全。"""
    h, pid = _setup_project(client, "ci_l01_owner")
    h_other, pid_other = _setup_project(client, "ci_l07_other")
    py_exe = sys.executable

    # L01 安全校验：拒绝 URL 内嵌凭据与未授权主机
    try:
        validate_git_source_url("https://user:secret-token@codeup.aliyun.com/org/repo.git")
        raise AssertionError("未拦截 URL 内嵌凭据")
    except Exception as exc:
        assert "禁止在仓库 URL 中内嵌" in str(exc)

    # Runner 预检接口应返回 ready=True（本机已安装 git/python/pytest/allure-pytest/java/allure）
    pf = client.get(f"/api/v1/projects/{pid}/pipelines/runner-preflight", headers=h)
    assert pf.status_code == 200, pf.text
    assert pf.json()["ready"] is True, pf.json()

    with tempfile.TemporaryDirectory(prefix="atp_ci_git_fixture_") as tmpdir:
        bare, sha1, sha2 = _create_bare_git_fixture(Path(tmpdir).resolve())
        repo_resp = client.post(
            f"/api/v1/projects/{pid}/git-repositories",
            headers=h,
            json={"name": "local-bare-codeup-fixture", "repo_url": f"file://{bare}", "default_branch": "main"},
        )
        assert repo_resp.status_code == 201, repo_resp.text
        repo_id = repo_resp.json()["id"]

        # 双步骤产生两个分片 Allure Results 目录，验证聚合而非仅取首个目录
        yaml_def = (
            "steps:\n"
            "  - id: shard_a\n"
            "    name: 混合套件A\n"
            f"    command: [\"{py_exe}\", \"-m\", \"pytest\", \"test_suite_a.py\", \"--junitxml=junit_a.xml\", \"--alluredir=allure_a\"]\n"
            "    junit_xml_paths: [junit_a.xml]\n"
            "    allure_results_dir: allure_a\n"
            "  - id: shard_b\n"
            "    name: 附加套件B\n"
            "    depends_on: [shard_a]\n"
            "    condition: always\n"
            f"    command: [\"{py_exe}\", \"-m\", \"pytest\", \"test_suite_b.py\", \"--junitxml=junit_b.xml\", \"--alluredir=allure_b\"]\n"
            "    junit_xml_paths: [junit_b.xml]\n"
            "    allure_results_dir: allure_b\n"
        )
        p_resp = client.post(
            f"/api/v1/projects/{pid}/pipelines",
            headers=h,
            json={
                "name": "API 定时回归流水线",
                "repository_id": repo_id,
                "definition_format": "yaml",
                "definition_yaml": yaml_def,
                "fail_fast": False,
                "schedule_branch": "release/ci",
            },
        )
        assert p_resp.status_code == 201, p_resp.text
        pipe_id = p_resp.json()["id"]
        assert client.post(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/publish", headers=h, json={}).status_code == 200

        # Run 1：检出 release/ci 最新 SHA（sha2），包含断言失败与 fixture 异常，退出码非 0 但仍产出完整 Allure 报告
        t1 = client.post(
            f"/api/v1/projects/{pid}/pipelines/{pipe_id}/trigger",
            headers=h,
            json={"branch": "release/ci", "trigger_source": "manual"},
        )
        assert t1.status_code == 200, t1.text
        r1 = _wait_run(client, h, pid, t1.json()["id"])
        assert r1["status"] == "failed", r1
        assert r1["resolved_commit_sha"] == sha2
        assert r1["allure_report_status"] == "published"
        assert r1["allure_version_id"] is not None

        # L05 权威口径：shard_a(2 passed, 1 failed, 1 broken, 1 skipped) + shard_b(1 passed) => total=6, passed=3, failed=1, broken=1, skipped=1, eligible=5, pass_rate=60.0%
        summary1 = r1["canonical_summary_json"]
        assert summary1["source"] == "allure_widgets_summary"
        assert summary1["total"] == 6
        assert summary1["passed"] == 3
        assert summary1["failed"] == 1
        assert summary1["broken"] == 1
        assert summary1["skipped"] == 1
        assert summary1["eligible_total"] == 5
        assert summary1["pass_rate"] == 60.0

        # L01 历史固定 SHA 检出：检出 sha1（不含 test_suite_b.py），验证记录精确 SHA 且两次运行有独立报告 URL
        t2 = client.post(
            f"/api/v1/projects/{pid}/pipelines/{pipe_id}/trigger",
            headers=h,
            json={"branch": "main", "requested_commit_sha": sha1, "trigger_source": "manual"},
        )
        assert t2.status_code == 200, t2.text
        r2 = _wait_run(client, h, pid, t2.json()["id"])
        assert r2["resolved_commit_sha"] == sha1
        assert r2["allure_version_id"] != r1["allure_version_id"]

        # L01 无效分支必须显式失败，绝不静默回退旧代码
        t_bad = client.post(
            f"/api/v1/projects/{pid}/pipelines/{pipe_id}/trigger",
            headers=h,
            json={"branch": "non-existent-branch-xyz", "trigger_source": "manual"},
        )
        assert t_bad.status_code == 200
        r_bad = _wait_run(client, h, pid, t_bad.json()["id"])
        assert r_bad["status"] == "failed"
        assert "代码检出失败" in r_bad["error_message"]

        # L03 & L07：双版本分享链接均有效、含安全响应头、防路径穿越、跨项目拒绝、ZIP 完整、吊销与过期失效
        sh1 = client.post(f"/api/v1/projects/{pid}/pipeline-runs/{r1['id']}/share-link", headers=h).json()
        sh2 = client.post(f"/api/v1/projects/{pid}/pipeline-runs/{r2['id']}/share-link", headers=h).json()
        assert sh1["allure_report_url"] != sh2["allure_report_url"]

        v1_idx = client.get(sh1["allure_report_url"])
        assert v1_idx.status_code == 200 and "Allure Report" in v1_idx.text
        assert v1_idx.headers.get("x-content-type-options") == "nosniff"
        assert "object-src 'none'" in (v1_idx.headers.get("content-security-policy") or "")

        v1_sum = client.get(sh1["allure_report_url"].replace("index.html", "widgets/summary.json"))
        assert v1_sum.status_code == 200 and v1_sum.json()["statistic"]["total"] == 6

        # 路径穿越拦截
        trav = client.get(
            f"/api/v1/public/reports/{sh1['share_token']}/allure/{r1['allure_version_id']}/view/..%2F..%2Fetc%2Fpasswd"
        )
        assert trav.status_code in {400, 404}

        # 跨项目访问拒绝（404）：跨 project_id 与非项目成员均不可读取
        cross = client.get(
            f"/api/v1/projects/{pid_other}/allure-reports/{r1['allure_version_id']}/view/index.html",
            headers=h_other,
        )
        assert cross.status_code == 404
        _, outsider_token = register_and_login(client, "ci_l07_outsider", "ci_l07_outsider@example.com")
        assert client.get(
            f"/api/v1/projects/{pid}/allure-reports/{r1['allure_version_id']}/view/index.html",
            headers={"Authorization": f"Bearer {outsider_token}"},
        ).status_code == 404

        # 完整 ZIP 下载校验
        dl_zip = client.get(f"/api/v1/projects/{pid}/allure-reports/{r1['allure_version_id']}/download", headers=h)
        assert dl_zip.status_code == 200
        with zipfile.ZipFile(io.BytesIO(dl_zip.content)) as zf:
            assert "index.html" in zf.namelist() and "widgets/summary.json" in zf.namelist()

        # 留存清理保护存在有效分享的版本
        clean_resp = client.post(
            f"/api/v1/projects/{pid}/allure-reports/cleanup",
            headers=h,
            json={"keep_latest_versions": 0, "older_than_days": 0},
        )
        assert clean_resp.status_code == 200
        assert client.get(sh1["allure_report_url"]).status_code == 200

        # 过期/吊销后拒绝访问
        with SessionLocal() as db:
            pub = db.get(PublicReport, r1["report_share_id"])
            assert pub is not None
            pub.expires_at = datetime.now(UTC) - timedelta(minutes=5)
            db.commit()
        assert client.get(sh1["allure_report_url"]).status_code == 404

        # 非管理员无权限创建本地项目/越权触发校验
        _, viewer_token = register_and_login(client, "ci_outsider", "ci_outsider@example.com")
        assert client.get(
            f"/api/v1/projects/{pid}/pipelines", headers={"Authorization": f"Bearer {viewer_token}"}
        ).status_code == 404


def test_l05_canonical_summary_zero_eligible_and_retries() -> None:
    """L05 边界：零有效用例返回 N/A，重试次数独立对账且不丢弃失败。"""
    zero_summary = build_canonical_summary(
        widgets_summary={"statistic": {"passed": 0, "failed": 0, "broken": 0, "skipped": 2, "unknown": 0}},
        parsed_cases=[],
        raw_attempt_count=2,
        pipeline_status="succeeded",
    )
    assert zero_summary["eligible_total"] == 0
    assert zero_summary["pass_rate"] is None
    assert zero_summary["pass_rate_display"] == "N/A"

    retry_summary = build_canonical_summary(
        widgets_summary={"statistic": {"passed": 2, "failed": 1, "broken": 0, "skipped": 0, "unknown": 0}},
        parsed_cases=[],
        raw_attempt_count=5,
        pipeline_status="failed",
    )
    assert retry_summary["total"] == 3
    assert retry_summary["retry_count"] == 2
    assert retry_summary["pass_rate"] == 66.67
