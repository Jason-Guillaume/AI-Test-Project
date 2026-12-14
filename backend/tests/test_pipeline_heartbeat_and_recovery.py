"""流水线执行器非阻塞日志心跳、RQ 活跃防误杀与僵尸流水线收口回归测试。"""
from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.core.storage import resolve_artifact_path
from app.modules.automation.models import Pipeline, PipelineRun, PipelineStepRun
from app.modules.automation.reporters import read_log_page
from app.modules.automation.runner import build_step_log_storage_path, run_local_command
from app.modules.automation.step_executor import _mark_step_running
from app.modules.execution.job_recovery import recover_stale_job_records
from app.modules.execution.models import Job
from app.modules.execution.models import TestRun as ExecutionTestRun
from app.modules.projects.models import Project
from tests.helpers.execution_helpers import setup_execution_project


def test_runner_heartbeat_not_blocked_by_newline_free_progress_output(tmp_path: Path) -> None:
    """模拟 pytest-xdist 持续输出无换行进度点号，验证心跳不被阻塞且最终输出完整落盘。"""
    heartbeats: list[float] = []
    # 输出点号并等待 2.4 秒后才换行退出，若使用阻塞 readline() 将导致心跳为 0 次
    script = (
        "import sys, time\n"
        "for _ in range(6):\n"
        "    sys.stdout.write('.')\n"
        "    sys.stdout.flush()\n"
        "    time.sleep(0.42)\n"
        "sys.stdout.write('F [100%]\\n')\n"
        "sys.stdout.write('::set-output name=done::yes\\n')\n"
        "sys.stdout.write('tail_without_newline')\n"
        "sys.stdout.flush()\n"
    )
    res = run_local_command(
        command=[sys.executable, "-c", script],
        workspace_root=tmp_path,
        env={},
        secret_values=[],
        project_id=99901,
        run_id=99901,
        step_key="ui_core_regression",
        timeout_seconds=15,
        on_heartbeat=lambda: heartbeats.append(1.0),
    )
    assert res.status == "succeeded"
    assert res.exit_code == 0
    assert len(heartbeats) >= 1
    assert res.output_vars.get("done") == "yes"
    log_text = resolve_artifact_path(res.log_storage_path).read_text(encoding="utf-8")
    assert "......F [100%]" in log_text
    assert "tail_without_newline" in log_text


def test_runner_flushes_realtime_logs_and_step_path_before_completion(client: TestClient, tmp_path: Path) -> None:
    """步骤运行中（尚未结束且未换行）即可实时读取增量日志，且 _mark_step_running 提前落库日志路径。"""
    _, pid = setup_execution_project(client, "realtime_log_guard")
    with SessionLocal() as db:
        proj = db.get(Project, pid)
        assert proj is not None
        pipe = Pipeline(project_id=pid, name="实时日志流水线", status="published", published_version=1)
        db.add(pipe)
        db.flush()
        job = Job(organization_id=proj.organization_id, project_id=pid, job_type="pipeline", status="running")
        db.add(job)
        db.flush()
        tr = ExecutionTestRun(
            organization_id=proj.organization_id, project_id=pid, job_id=job.id,
            run_type="pipeline", name="Realtime Run", status="running",
        )
        db.add(tr)
        db.flush()
        pr = PipelineRun(project_id=pid, pipeline_id=pipe.id, job_id=job.id, test_run_id=tr.id, status="running")
        db.add(pr)
        db.flush()
        db.add(PipelineStepRun(pipeline_run_id=pr.id, step_key="ui_step", name="UI 步骤", status="queued"))
        db.commit()
        pr_id = pr.id

    _mark_step_running(pid, pr_id, "ui_step", "pytest -n 5")
    expected_path = build_step_log_storage_path(pid, pr_id, "ui_step")
    with SessionLocal() as db:
        step_row = db.query(PipelineStepRun).filter_by(pipeline_run_id=pr_id, step_key="ui_step").one()
        assert step_row.status == "running"
        assert step_row.log_storage_path == expected_path

    mid_run_snapshots: list[str] = []

    def _on_hb() -> None:
        page = read_log_page(expected_path, offset=0, limit_bytes=65536)
        mid_run_snapshots.append(page["content"])

    script = (
        "import sys, time\n"
        "sys.stdout.write('STEP_LIVE_LINE_1\\n')\n"
        "sys.stdout.write('...LIVE_DOTS')\n"
        "sys.stdout.flush()\n"
        "time.sleep(2.4)\n"
        "sys.stdout.write('DONE\\n')\n"
        "sys.stdout.flush()\n"
    )
    res = run_local_command(
        command=[sys.executable, "-c", script],
        workspace_root=tmp_path,
        env={},
        secret_values=[],
        project_id=pid,
        run_id=pr_id,
        step_key="ui_step",
        timeout_seconds=15,
        on_heartbeat=_on_hb,
    )
    assert res.status == "succeeded"
    assert mid_run_snapshots, "运行期间应触发至少一次心跳并可实时读取日志"
    assert any("STEP_LIVE_LINE_1" in snap and "...LIVE_DOTS" in snap for snap in mid_run_snapshots)


def test_stale_recovery_preserves_active_rq_job_even_when_max_retries_is_zero(client: TestClient) -> None:
    """当 max_retries=0 且租约过期，但 RQ 中任务仍在执行时，不应判死或清空 claim_token。"""
    _, pid = setup_execution_project(client, "rq_active_guard")
    now = datetime.now(UTC)

    with SessionLocal() as db:
        proj = db.get(Project, pid)
        assert proj is not None
        job = Job(
            organization_id=proj.organization_id,
            project_id=pid,
            job_type="pipeline",
            status="running",
            is_idempotent=True,
            max_retries=0,
            retry_count=0,
            claim_token="live-claim-token-001",
            worker_id="rq-worker-1",
            started_at=now - timedelta(seconds=90),
            heartbeat_at=now - timedelta(seconds=70),
            lease_seconds=60,
            lease_expires_at=now - timedelta(seconds=10),
        )
        db.add(job)
        db.commit()
        job_id = job.id

    with patch("app.modules.execution.job_recovery.is_rq_job_active", return_value=True):
        buckets = recover_stale_job_records(check_rq=True, project_id=pid)

    assert buckets == {"requeued": [], "failed": [], "cancelled": []}
    with SessionLocal() as db:
        refreshed = db.get(Job, job_id)
        assert refreshed is not None
        assert refreshed.status == "running"
        assert refreshed.claim_token == "live-claim-token-001"
        assert refreshed.finished_at is None


def test_stale_recovery_reconciles_stale_and_orphan_pipeline_runs_and_steps(client: TestClient) -> None:
    """租约过期判死或底层 Job 早已终态的历史僵尸 PipelineRun，均应同步收口步骤与 TestRun。"""
    _, pid = setup_execution_project(client, "zombie_pipe_reconcile")
    now = datetime.now(UTC)

    with SessionLocal() as db:
        proj = db.get(Project, pid)
        assert proj is not None
        pipe = Pipeline(
            project_id=pid,
            name="UI 自动化回归流水线",
            status="published",
            published_version=1,
        )
        db.add(pipe)
        db.flush()

        # 场景 A：Job 租约过期且 RQ 已失活，本次巡检判死并联动收口 PipelineRun / Step / TestRun
        stale_job = Job(
            organization_id=proj.organization_id,
            project_id=pid,
            job_type="pipeline",
            status="running",
            is_idempotent=True,
            max_retries=0,
            claim_token="stale-token-a",
            started_at=now - timedelta(seconds=120),
            lease_seconds=60,
            lease_expires_at=now - timedelta(seconds=30),
        )
        # 场景 B：模拟 Run #41，迁服务器中断后 Job 已 failed，但 PipelineRun 与步骤仍挂在 running
        orphan_job = Job(
            organization_id=proj.organization_id,
            project_id=pid,
            job_type="pipeline",
            status="failed",
            is_idempotent=True,
            max_retries=0,
            error_message="Worker 失联且已达最大重试次数（0）",
            started_at=now - timedelta(hours=12),
            finished_at=now - timedelta(hours=11, minutes=58),
        )
        db.add_all([stale_job, orphan_job])
        db.flush()

        tr_a = ExecutionTestRun(
            organization_id=proj.organization_id, project_id=pid, job_id=stale_job.id,
            run_type="pipeline", name="Run A", status="running", started_at=now - timedelta(seconds=120),
        )
        tr_b = ExecutionTestRun(
            organization_id=proj.organization_id, project_id=pid, job_id=orphan_job.id,
            run_type="pipeline", name="Run #41", status="running", started_at=now - timedelta(hours=12),
        )
        db.add_all([tr_a, tr_b])
        db.flush()

        pr_a = PipelineRun(
            project_id=pid, pipeline_id=pipe.id, job_id=stale_job.id, test_run_id=tr_a.id,
            status="running", started_at=now - timedelta(seconds=120),
        )
        pr_b = PipelineRun(
            project_id=pid, pipeline_id=pipe.id, job_id=orphan_job.id, test_run_id=tr_b.id,
            status="running", started_at=now - timedelta(hours=12),
        )
        db.add_all([pr_a, pr_b])
        db.flush()

        db.add_all([
            PipelineStepRun(
                pipeline_run_id=pr_a.id, step_key="ui_core_regression", name="UI 回归",
                status="running", started_at=now - timedelta(seconds=110),
            ),
            PipelineStepRun(
                pipeline_run_id=pr_a.id, step_key="publish_report", name="发布报告",
                status="queued",
            ),
            PipelineStepRun(
                pipeline_run_id=pr_b.id, step_key="ui_core_regression", name="UI 回归",
                status="running", started_at=now - timedelta(hours=12),
            ),
        ])
        db.commit()
        stale_job_id, pr_a_id, pr_b_id, tr_a_id, tr_b_id = stale_job.id, pr_a.id, pr_b.id, tr_a.id, tr_b.id

    with patch("app.modules.execution.job_recovery.is_rq_job_active", return_value=False):
        buckets = recover_stale_job_records(check_rq=True, project_id=pid)

    assert stale_job_id in buckets["failed"]
    with SessionLocal() as db:
        for pr_id, tr_id in ((pr_a_id, tr_a_id), (pr_b_id, tr_b_id)):
            pr = db.get(PipelineRun, pr_id)
            tr = db.get(ExecutionTestRun, tr_id)
            assert pr is not None and pr.status == "failed" and pr.finished_at is not None and pr.duration_ms > 0
            assert tr is not None and tr.status == "failed" and tr.finished_at is not None and tr.duration_ms > 0
        steps_a = {s.step_key: s for s in db.query(PipelineStepRun).filter_by(pipeline_run_id=pr_a_id).all()}
        assert steps_a["ui_core_regression"].status == "failed"
        assert steps_a["ui_core_regression"].finished_at is not None
        assert steps_a["publish_report"].status == "skipped"
        assert steps_a["publish_report"].finished_at is not None
        step_b = db.query(PipelineStepRun).filter_by(pipeline_run_id=pr_b_id, step_key="ui_core_regression").one()
        assert step_b.status == "failed"
        assert step_b.finished_at is not None


def test_runner_high_throughput_with_secrets_preserves_heartbeat_and_redaction(tmp_path: Path) -> None:
    """高吞吐含合成密钥输出场景下，心跳与取消/超时响应正常且日志绝不泄漏明文密钥。"""
    heartbeats: list[float] = []
    secret = "SYNTHETIC_SECRET_TOKEN_987654321"
    script = (
        "import sys, time\n"
        f"secret = {secret!r}\n"
        "for idx in range(400):\n"
        "    sys.stdout.write(f'row={idx} val={secret[:12]}')\n"
        "    sys.stdout.flush()\n"
        "    sys.stdout.write(f'{secret[12:]}\\n')\n"
        "    sys.stdout.flush()\n"
        "    if idx % 100 == 0:\n"
        "        time.sleep(0.6)\n"
    )
    res = run_local_command(
        command=[sys.executable, "-c", script],
        workspace_root=tmp_path,
        env={},
        secret_values=[secret],
        project_id=99903,
        run_id=99903,
        step_key="secret_flood",
        timeout_seconds=15,
        on_heartbeat=lambda: heartbeats.append(1.0),
    )
    assert res.status == "succeeded"
    assert len(heartbeats) >= 1
    log_text = resolve_artifact_path(res.log_storage_path).read_text(encoding="utf-8")
    assert secret not in log_text
    assert "***MASKED***" in log_text

    timeout_script = f"import sys, time\nsys.stdout.write('partial {secret}')\nsys.stdout.flush()\ntime.sleep(10)\n"
    timeout_res = run_local_command(
        command=[sys.executable, "-c", timeout_script],
        workspace_root=tmp_path,
        env={},
        secret_values=[secret],
        project_id=99904,
        run_id=99904,
        step_key="secret_timeout",
        timeout_seconds=1,
    )
    assert timeout_res.status == "timed_out"
    assert secret not in resolve_artifact_path(timeout_res.log_storage_path).read_text(encoding="utf-8")
