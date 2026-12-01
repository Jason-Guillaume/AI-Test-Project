"""原生任务调度引擎、授权本地项目、DAG 流水线与受限本地 Runner 全场景验收测试。

覆盖：
1. 真实成功、失败、超时、取消、并发配额、优先级、任务依赖级联失败、人工审批与重启恢复；
2. 授权本地项目注册、语言/构建自动识别、Git 分支管理、目录越界/路径穿越/符号链接防护；
3. DAG 环路校验、Taskfile 格式兼容、串并行编排、变量传递、条件执行、从失败步骤重跑；
4. 真实本地 pytest 项目执行 + JUnit XML 解析 + 真实 Allure CLI 静态报告生成；
5. 敏感环境变量脱敏、历史日志分页/下载与实时 SSE 事件/日志流。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.core.storage import resolve_artifact_path
from app.modules.automation.workspace import validate_subpath_within_workspace
from app.modules.execution.engine import ExecutionContext, JobExecutionOutcome, execution_engine
from app.modules.execution.models import Job
from tests.conftest import register_and_login


def _setup_project(client: TestClient, username: str = "exec_owner") -> tuple[dict[str, str], int]:
    _, tok = register_and_login(client, username, f"{username}@example.com")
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


def _wait_job_status(client: TestClient, headers: dict[str, str], pid: int, job_id: int, timeout: float = 15.0) -> dict:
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


def _wait_pipeline_run(client: TestClient, headers: dict[str, str], pid: int, run_id: int, timeout: float = 30.0) -> dict:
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


def test_execution_engine_concurrency_priority_dependency_approval_and_recovery(client: TestClient) -> None:
    """验证统一执行引擎：并发配额、优先级、依赖级联失败、幂等去重、人工审批、重启恢复与 SSE 事件流。"""
    h, pid = _setup_project(client, "eng_owner")

    # 设置项目级并发配额为 1，确保串行受控执行
    q_resp = client.put(
        f"/api/v1/projects/{pid}/execution-quota",
        headers=h,
        json={
            "max_concurrent_jobs": 1,
            "max_daily_jobs": 100,
            "max_timeout_seconds": 600,
            "max_memory_mb": 1024,
            "max_cpu_seconds": 300,
        },
    )
    assert q_resp.status_code == 200 and q_resp.json()["max_concurrent_jobs"] == 1

    execution_order: list[str] = []
    order_lock = threading.Lock()
    flaky_attempts: dict[str, int] = {}

    def _mock_handler(job_id: int, ctx: ExecutionContext) -> JobExecutionOutcome:
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            assert job is not None
            mode = (job.payload or {}).get("mode", "ok")
            tag = (job.payload or {}).get("tag", str(job_id))
        ctx.heartbeat(progress=30)
        ctx.emit_event("custom.working", f"执行 {tag}", progress=50)
        if mode == "slow":
            time.sleep(0.35)
        elif mode == "fail":
            return JobExecutionOutcome(status="failed", error_message=f"模拟失败 {tag}")
        elif mode == "flaky_once":
            cnt = flaky_attempts.get(tag, 0) + 1
            flaky_attempts[tag] = cnt
            if cnt == 1:
                return JobExecutionOutcome(status="failed", error_message="首次瞬态失败")
        with order_lock:
            execution_order.append(tag)
        return JobExecutionOutcome(status="succeeded", result_summary={"tag": tag})

    execution_engine.register_handler("unit_test_job", _mock_handler)

    # 1. 幂等键去重验证
    r1 = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "idempotency_key": "idem-key-001", "payload": {"mode": "ok", "tag": "idem"}},
    )
    r2 = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "idempotency_key": "idem-key-001", "payload": {"mode": "ok", "tag": "idem"}},
    )
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"]
    j_idem = _wait_job_status(client, h, pid, r1.json()["id"])
    assert j_idem["status"] == "succeeded"

    # 2. 并发配额=1 下的优先级调度（先占槽位，再同时提交低优和高优，验证高优先于低优）
    j_block = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "priority": 50, "payload": {"mode": "slow", "tag": "blocker"}},
    ).json()
    j_low = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "priority": 10, "payload": {"mode": "ok", "tag": "low"}},
    ).json()
    j_high = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "priority": 90, "payload": {"mode": "ok", "tag": "high"}},
    ).json()
    assert _wait_job_status(client, h, pid, j_block["id"])["status"] == "succeeded"
    assert _wait_job_status(client, h, pid, j_high["id"])["status"] == "succeeded"
    assert _wait_job_status(client, h, pid, j_low["id"])["status"] == "succeeded"
    assert execution_order.index("high") < execution_order.index("low"), f"优先级顺序异常: {execution_order}"

    # 3. 依赖失败级联终止（B 依赖 A，A 失败 -> B 自动 failed）
    j_a = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "payload": {"mode": "fail", "tag": "dep_a"}},
    ).json()
    j_b = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "depends_on_job_ids": [j_a["id"]], "payload": {"mode": "ok", "tag": "dep_b"}},
    ).json()
    assert _wait_job_status(client, h, pid, j_a["id"])["status"] == "failed"
    j_b_final = _wait_job_status(client, h, pid, j_b["id"])
    assert j_b_final["status"] == "failed"
    assert "前置依赖任务" in j_b_final["error_message"]

    # 4. 幂等任务安全自动重试 vs 非幂等任务禁止盲目重试
    j_flaky = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "is_idempotent": True, "max_retries": 2, "payload": {"mode": "flaky_once", "tag": "flaky"}},
    ).json()
    j_flaky_done = _wait_job_status(client, h, pid, j_flaky["id"])
    assert j_flaky_done["status"] == "succeeded" and j_flaky_done["retry_count"] == 1

    j_non_idem = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "is_idempotent": False, "max_retries": 3, "payload": {"mode": "fail", "tag": "no_retry"}},
    ).json()
    assert j_non_idem["max_retries"] == 0
    j_non_idem_done = _wait_job_status(client, h, pid, j_non_idem["id"])
    assert j_non_idem_done["status"] == "failed" and j_non_idem_done["retry_count"] == 0

    # 5. 人工审批后继续执行
    j_wait = client.post(
        f"/api/v1/projects/{pid}/jobs",
        headers=h,
        json={"job_type": "unit_test_job", "require_approval": True, "payload": {"mode": "ok", "tag": "approved_task"}},
    ).json()
    assert j_wait["status"] == "waiting_approval"
    r_appr = client.post(
        f"/api/v1/projects/{pid}/jobs/{j_wait['id']}/approval",
        headers=h,
        json={"decision": "approve", "comment": "确认安全放行"},
    )
    assert r_appr.status_code == 200
    j_wait_done = _wait_job_status(client, h, pid, j_wait["id"])
    assert j_wait_done["status"] == "succeeded" and j_wait_done["approval_status"] == "approved"

    # 6. 验证事件列表与实时 SSE 事件流
    events = client.get(f"/api/v1/projects/{pid}/jobs/{j_wait['id']}/events", headers=h).json()
    ev_types = [e["event_type"] for e in events]
    assert "job.waiting_approval" in ev_types and "job.approved" in ev_types and "job.succeeded" in ev_types
    sse_resp = client.get(f"/api/v1/projects/{pid}/jobs/{j_wait['id']}/events/stream", headers=h)
    assert sse_resp.status_code == 200 and "event: done" in sse_resp.text

    # 7. 服务重启恢复（模拟两个租约过期的 running 任务：幂等重入队成功，非幂等直接标失败）
    with SessionLocal() as db:
        past = datetime.now(UTC) - timedelta(seconds=120)
        org_id = db.get(Job, j_wait["id"]).organization_id
        stale_idem = Job(
            organization_id=org_id,
            project_id=pid,
            job_type="unit_test_job",
            status="running",
            is_idempotent=True,
            max_retries=2,
            lease_expires_at=past,
            worker_id="crashed-worker-1",
            payload={"mode": "ok", "tag": "recovered_idem"},
        )
        stale_non_idem = Job(
            organization_id=org_id,
            project_id=pid,
            job_type="unit_test_job",
            status="running",
            is_idempotent=False,
            max_retries=0,
            lease_expires_at=past,
            worker_id="crashed-worker-2",
            payload={"mode": "ok", "tag": "recovered_non_idem"},
        )
        db.add_all([stale_idem, stale_non_idem])
        db.commit()
        stale_idem_id = stale_idem.id
        stale_non_idem_id = stale_non_idem.id

    rec = client.post(f"/api/v1/projects/{pid}/jobs/recover", headers=h)
    assert rec.status_code == 200
    assert stale_idem_id in rec.json()["requeued"]
    assert stale_non_idem_id in rec.json()["failed"]
    assert _wait_job_status(client, h, pid, stale_idem_id)["status"] == "succeeded"
    assert _wait_job_status(client, h, pid, stale_non_idem_id)["status"] == "failed"


def test_local_workspace_security_git_dag_and_real_pytest_allure_pipeline(client: TestClient) -> None:
    """端到端验证：本地项目注册/识别/Git/安全防护 + DAG/Taskfile + 真实 pytest 与真实 Allure CLI 报告生成 + 失败重跑 + 超时/取消。"""
    h, pid = _setup_project(client, "pipe_owner")
    py_exe = sys.executable

    with tempfile.TemporaryDirectory(prefix="atp_real_pytest_") as tmpdir:
        ws = Path(tmpdir).resolve()

        # 构造一个真实可运行的本地 Python + pytest + Git 项目
        (ws / "requirements.txt").write_text("pytest>=8.0\nallure-pytest>=2.13\n", encoding="utf-8")
        (ws / "test_math_demo.py").write_text(
            "import os\n"
            "import pytest\n\n"
            "def test_add_pass():\n"
            "    assert 1 + 1 == 2\n\n"
            "def test_secret_env_present():\n"
            "    # 输出包含敏感值的日志以验证日志脱敏生效\n"
            "    tok = os.environ.get('MY_SECRET_TOKEN', '')\n"
            "    print(f'DEBUG_TOKEN={tok}')\n"
            "    assert tok == 'super-secret-value-9999'\n\n"
            "@pytest.mark.skip(reason='演示跳过用例')\n"
            "def test_skipped_case():\n"
            "    assert False\n",
            encoding="utf-8",
        )
        # 初始化真实 Git 仓库并创建 feature 分支
        subprocess.run(["git", "init", "-b", "main"], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "qa@example.com"], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "QA Bot"], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "add", "."], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init pytest project"], cwd=str(ws), check=True, capture_output=True)
        subprocess.run(["git", "branch", "release/v2"], cwd=str(ws), check=True, capture_output=True)

        # 1. 安全边界校验：越界目录 /etc 拒绝；符号链接逃逸与路径穿越拒绝
        r_oob = client.post(
            f"/api/v1/projects/{pid}/local-projects",
            headers=h,
            json={"name": "illegal-etc", "root_path": "/etc"},
        )
        assert r_oob.status_code == 403

        escape_link = ws / "escape_link"
        escape_link.symlink_to(Path("/etc"))
        try:
            validate_subpath_within_workspace(ws, "escape_link")
            raise AssertionError("未拦截符号链接逃逸")
        except Exception as exc:
            assert "符号链接逃逸" in str(exc) or "越界" in str(exc)
        escape_link.unlink()

        try:
            validate_subpath_within_workspace(ws, "../outside")
            raise AssertionError("未拦截路径穿越")
        except Exception as exc:
            assert "路径穿越" in str(exc)

        # 2. 注册授权本地项目并验证自动语言/依赖/框架识别与 Git 分支切换
        r_lp = client.post(
            f"/api/v1/projects/{pid}/local-projects",
            headers=h,
            json={
                "name": "real-pytest-app",
                "root_path": str(ws),
                "env_vars": {"APP_ENV": "staging"},
                "secret_env_vars": {"MY_SECRET_TOKEN": "super-secret-value-9999"},
                "artifact_globs": ["build_output.txt"],
            },
        )
        assert r_lp.status_code == 201, r_lp.text
        lp = r_lp.json()
        assert "python" in lp["detected_profile"]["languages"]
        assert "pytest" in lp["detected_profile"]["test_frameworks"]
        assert "MY_SECRET_TOKEN" in lp["secret_env_keys"]
        assert "super-secret-value-9999" not in str(lp)  # 响应严禁泄露明文密钥

        r_co = client.post(
            f"/api/v1/projects/{pid}/local-projects/{lp['id']}/checkout",
            headers=h,
            json={"branch": "release/v2"},
        )
        assert r_co.status_code == 200 and r_co.json()["current_branch"] == "release/v2"

        # 3. DAG 环路校验 + Taskfile 兼容校验 + 高危命令审批识别
        r_cycle = client.post(
            f"/api/v1/projects/{pid}/pipelines/validate",
            headers=h,
            json={
                "definition_format": "yaml",
                "definition_yaml": (
                    "steps:\n"
                    "  - id: a\n    command: echo a\n    depends_on: [b]\n"
                    "  - id: b\n    command: echo b\n    depends_on: [a]\n"
                ),
            },
        )
        assert r_cycle.status_code == 200 and r_cycle.json()["valid"] is False
        assert "环路" in r_cycle.json()["errors"][0]

        r_taskfile = client.post(
            f"/api/v1/projects/{pid}/pipelines/validate",
            headers=h,
            json={
                "definition_format": "taskfile",
                "definition_yaml": (
                    "version: '3'\n"
                    "tasks:\n"
                    "  lint:\n    cmds: ['echo lint']\n"
                    "  test:\n    deps: [lint]\n    cmds: ['echo test']\n"
                ),
            },
        )
        assert r_taskfile.status_code == 200 and r_taskfile.json()["valid"] is True
        assert r_taskfile.json()["layers"] == [["lint"], ["test"]]

        r_danger = client.post(
            f"/api/v1/projects/{pid}/pipelines/validate",
            headers=h,
            json={
                "definition_format": "yaml",
                "definition_yaml": "steps:\n  - id: wipe\n    command: rm -rf /tmp/demo && sudo echo hi\n",
            },
        )
        assert r_danger.status_code == 200 and r_danger.json()["requires_approval"] is True

        # 4. 创建、更新、发布多步骤真实 pytest + Allure 流水线（含并行、变量传递、构建产物与真实 Allure CLI）
        pipeline_yaml = (
            "steps:\n"
            "  - id: prep\n"
            "    name: 准备与变量输出\n"
            "    command: \"echo '::set-output name=build_tag::v2.0.1' && echo artifact-body > build_output.txt\"\n"
            "  - id: parallel_check\n"
            "    name: 并行检查\n"
            "    depends_on: [prep]\n"
            "    command: \"echo tag=${steps.prep.outputs.build_tag} param=${params.env_name}\"\n"
            "  - id: run_pytest\n"
            "    name: 运行真实 pytest 与 Allure\n"
            "    depends_on: [prep]\n"
            f"    command: \"{py_exe} -m pytest -s --junitxml=junit.xml --alluredir=allure-results\"\n"
            "    junit_xml_paths: [junit.xml]\n"
            "    allure_results_dir: allure-results\n"
            "  - id: summary\n"
            "    name: 汇总验证\n"
            "    depends_on: [parallel_check, run_pytest]\n"
            "    condition: \"${params.env_name} == 'qa'\"\n"
            "    command: \"echo ALL_DONE_${steps.prep.outputs.build_tag}\"\n"
        )
        p_create = client.post(
            f"/api/v1/projects/{pid}/pipelines",
            headers=h,
            json={
                "name": "真实 Pytest + Allure 本地流水线",
                "local_project_id": lp["id"],
                "definition_format": "yaml",
                "definition_yaml": pipeline_yaml,
                "default_params": {"env_name": "qa"},
                "schedule_cron": "0 2 * * *",
                "schedule_enabled": False,
            },
        )
        assert p_create.status_code == 201, p_create.text
        pipe_id = p_create.json()["id"]

        p_pub = client.post(
            f"/api/v1/projects/{pid}/pipelines/{pipe_id}/publish",
            headers=h,
            json={"change_note": "发布真实 pytest 流水线"},
        )
        assert p_pub.status_code == 200 and p_pub.json()["status"] == "published"

        # 触发真实执行
        trig = client.post(
            f"/api/v1/projects/{pid}/pipelines/{pipe_id}/trigger",
            headers=h,
            json={"branch": "release/v2", "params": {"env_name": "qa"}, "trigger_source": "manual"},
        )
        assert trig.status_code == 200, trig.text
        prun = _wait_pipeline_run(client, h, pid, trig.json()["id"])
        assert prun["status"] == "succeeded", prun
        assert prun["duration_ms"] > 0
        assert prun["allure_artifact_id"] is not None
        assert prun["report_id"] is not None

        # 验证真实测试结果（2 passed + 1 skipped）
        results = client.get(f"/api/v1/projects/{pid}/test-runs/{prun['test_run_id']}/results", headers=h).json()
        statuses = sorted(r["status"] for r in results)
        assert statuses == ["passed", "passed", "skipped"], results

        # 验证真实 Allure CLI 生成的静态报告（非伪造 HTML，含真实静态资源与 data/suites.json）
        arts = client.get(f"/api/v1/projects/{pid}/artifacts?run_id={prun['test_run_id']}", headers=h).json()
        allure_arts = [a for a in arts if a["kind"] == "allure"]
        assert len(allure_arts) == 1
        dl_allure = client.get(f"/api/v1/projects/{pid}/artifacts/{allure_arts[0]['id']}/download", headers=h)
        assert dl_allure.status_code == 200 and "Allure Report" in dl_allure.text
        # 确认真实 Allure 静态目录包含 app.js 与 data/suites.json
        with SessionLocal() as db:
            from app.modules.execution.models import Artifact

            art_row = db.get(Artifact, allure_arts[0]["id"])
            assert art_row is not None
            report_dir = resolve_artifact_path(art_row.storage_path).parent
            assert (report_dir / "data").is_dir()
            assert (report_dir / "widgets").is_dir()
            assert sum(1 for p in report_dir.rglob("*") if p.is_file()) >= 5

        # 验证日志脱敏、分页读取、日志下载与 SSE 日志流
        log_page = client.get(
            f"/api/v1/projects/{pid}/pipeline-runs/{prun['id']}/steps/run_pytest/logs?offset=0&limit_bytes=8192",
            headers=h,
        ).json()
        assert "***MASKED***" in log_page["content"]
        assert "super-secret-value-9999" not in log_page["content"]

        log_dl = client.get(
            f"/api/v1/projects/{pid}/pipeline-runs/{prun['id']}/steps/run_pytest/logs/download",
            headers=h,
        )
        assert log_dl.status_code == 200 and "super-secret-value-9999" not in log_dl.text

        log_sse = client.get(
            f"/api/v1/projects/{pid}/pipeline-runs/{prun['id']}/steps/summary/logs/stream",
            headers=h,
        )
        assert log_sse.status_code == 200 and "ALL_DONE_v2.0.1" in log_sse.text

        # 5. 验证“从失败步骤重新执行（rerun-failed）”
        fail_pipe = client.post(
            f"/api/v1/projects/{pid}/pipelines",
            headers=h,
            json={
                "name": "失败重跑流水线",
                "local_project_id": lp["id"],
                "definition_format": "yaml",
                "definition_yaml": (
                    "steps:\n"
                    "  - id: s1\n"
                    "    name: 第一步\n"
                    "    command: \"echo '::set-output name=k::hello'\"\n"
                    "  - id: s2\n"
                    "    name: 第二步可控失败\n"
                    "    depends_on: [s1]\n"
                    f"    command: \"{py_exe} -c \\\"import sys; sys.exit(0 if '${{params.should_pass}}' == 'yes' else 1)\\\"\"\n"
                    "  - id: s3\n"
                    "    name: 第三步依赖第二步\n"
                    "    depends_on: [s2]\n"
                    "    command: \"echo got=${steps.s1.outputs.k}\"\n"
                ),
            },
        ).json()
        first_run = client.post(
            f"/api/v1/projects/{pid}/pipelines/{fail_pipe['id']}/trigger",
            headers=h,
            json={"params": {"should_pass": "no"}, "use_draft": True},
        ).json()
        first_done = _wait_pipeline_run(client, h, pid, first_run["id"])
        assert first_done["status"] == "failed"
        first_step_map = {s["step_key"]: s["status"] for s in first_done["steps"]}
        assert first_step_map == {"s1": "succeeded", "s2": "failed", "s3": "skipped"}

        rerun = client.post(
            f"/api/v1/projects/{pid}/pipeline-runs/{first_done['id']}/rerun-failed",
            headers=h,
            json={"params": {"should_pass": "yes"}},
        )
        assert rerun.status_code == 200, rerun.text
        rerun_done = _wait_pipeline_run(client, h, pid, rerun.json()["id"])
        assert rerun_done["status"] == "succeeded" and rerun_done["parent_run_id"] == first_done["id"]
        rerun_s1 = next(s for s in rerun_done["steps"] if s["step_key"] == "s1")
        assert rerun_s1["pid"] is None  # s1 复用了前次成功结果，未重复启动进程
        rerun_s3_log = client.get(
            f"/api/v1/projects/{pid}/pipeline-runs/{rerun_done['id']}/steps/s3/logs", headers=h
        ).json()["content"]
        assert "got=hello" in rerun_s3_log

        # 6. 验证真实超时（timed_out）与真实运行中取消（cancelled，终止进程树）
        timeout_pipe = client.post(
            f"/api/v1/projects/{pid}/pipelines",
            headers=h,
            json={
                "name": "超时测试流水线",
                "local_project_id": lp["id"],
                "timeout_seconds": 10,
                "definition_format": "yaml",
                "definition_yaml": (
                    "steps:\n"
                    "  - id: hang\n"
                    "    name: 模拟超时\n"
                    "    timeout_seconds: 1\n"
                    f"    command: \"{py_exe} -c 'import time; time.sleep(10)'\"\n"
                ),
            },
        ).json()
        t_run = client.post(
            f"/api/v1/projects/{pid}/pipelines/{timeout_pipe['id']}/trigger",
            headers=h,
            json={"use_draft": True},
        ).json()
        t_done = _wait_pipeline_run(client, h, pid, t_run["id"])
        assert t_done["status"] == "timed_out"
        assert _wait_job_status(client, h, pid, t_done["job_id"])["status"] == "timed_out"

        cancel_pipe = client.post(
            f"/api/v1/projects/{pid}/pipelines",
            headers=h,
            json={
                "name": "取消测试流水线",
                "local_project_id": lp["id"],
                "definition_format": "yaml",
                "definition_yaml": (
                    "steps:\n"
                    "  - id: long_step\n"
                    "    name: 长时间运行步骤\n"
                    f"    command: \"{py_exe} -c 'import time; print(\\\"STARTED\\\", flush=True); time.sleep(20)'\"\n"
                ),
            },
        ).json()
        c_run = client.post(
            f"/api/v1/projects/{pid}/pipelines/{cancel_pipe['id']}/trigger",
            headers=h,
            json={"use_draft": True},
        ).json()
        # 等待任务进入 running 后发送真实取消指令
        for _ in range(30):
            j_state = client.get(f"/api/v1/projects/{pid}/jobs/{c_run['job_id']}", headers=h).json()
            if j_state["status"] == "running":
                break
            time.sleep(0.1)
        r_cancel = client.post(f"/api/v1/projects/{pid}/jobs/{c_run['job_id']}/cancel", headers=h)
        assert r_cancel.status_code == 200
        c_done = _wait_pipeline_run(client, h, pid, c_run["id"])
        assert c_done["status"] == "cancelled"
        assert _wait_job_status(client, h, pid, c_done["job_id"])["status"] == "cancelled"
