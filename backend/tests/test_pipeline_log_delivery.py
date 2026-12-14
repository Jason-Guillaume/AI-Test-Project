"""核验尝试的字节游标、流式授权、恢复幂等与历史日志兼容性。"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.core.errors import AppError
from app.core.storage import resolve_artifact_path
from app.modules.automation.models import Pipeline, PipelineRun, PipelineStepRun
from app.modules.automation.reporters import stream_log_sse
from app.modules.automation.result_archiver import archive_pipeline_execution
from app.modules.automation.schedule_dispatcher import (
    reconcile_orphan_pipeline_runs,
    reconcile_pipeline_run_with_terminal_job,
)
from app.modules.execution.engine import ExecutionContext, execution_engine
from app.modules.execution.models import Job
from app.modules.execution.models import TestResult as ExecutionTestResult
from app.modules.execution.models import TestRun as ExecutionRun
from app.modules.projects.models import Project
from tests.conftest import register_and_login
from tests.helpers.execution_helpers import setup_execution_project


def _make_run(pid: int, status: str, content: bytes, *, legacy: bool = False, with_passed_result: bool = False) -> int:
    with SessionLocal() as db:
        org = db.get(Project, pid).organization_id
        pipe = Pipeline(project_id=pid, name="日志回放")
        job = Job(organization_id=org, project_id=pid, job_type="pipeline", status=status, finished_at=datetime.now(UTC))
        db.add_all([pipe, job])
        db.flush()
        test = ExecutionRun(organization_id=org, project_id=pid, job_id=job.id, run_type="pipeline", name="待结算")
        db.add(test)
        db.flush()
        if with_passed_result:
            db.add(ExecutionTestResult(run_id=test.id, project_id=pid, case_title="case_ok", status="passed", is_final=True))
        run = PipelineRun(project_id=pid, pipeline_id=pipe.id, job_id=job.id, test_run_id=test.id, status="running")
        db.add(run)
        db.flush()
        path = f"project_{pid}/log/run_{run.id}/sample.log"
        file = resolve_artifact_path(path)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
        attempts = [] if legacy else [
            {"attempt": 1, "log_storage_path": path, "status": "failed"},
            {"attempt": 2, "status": "succeeded" if with_passed_result else "running", "log_storage_path": path + ".retry"},
        ]
        db.add(PipelineStepRun(
            pipeline_run_id=run.id, step_key="probe", name="诊断",
            status="succeeded" if with_passed_result else "running",
            log_storage_path=path, attempts=attempts,
        ))
        db.commit()
        return run.id


def test_attempt_delivery(client: TestClient) -> None:
    headers, pid = setup_execution_project(client, "log_delivery")
    raw = ("a" * 255 + "测🙂" * 20000).encode()
    rid = _make_run(pid, "failed", raw)
    url = f"/api/v1/projects/{pid}/pipeline-runs/{rid}/steps/probe/logs"
    first = client.get(url, params={"attempt": 1, "limit_bytes": 256}, headers=headers)
    assert first.status_code == 200 and first.json()["next_offset"] == 255
    stream = client.get(url + "/stream?attempt=1&offset=255", headers=headers)
    assert stream.status_code == 200
    frames = stream.text.strip().split("\n\n")
    assert frames[-1].startswith("event: done")
    packets = [json.loads(frame.split("data: ")[1]) for frame in frames]
    assert packets[-1]["offset"] == len(raw)
    assert (first.json()["content"] + "".join(p["content"] for p in packets[:-1])).encode() == raw
    assert client.get(url + "/download?attempt=1", headers=headers).content == raw
    for suffix in ("", "/stream", "/download"):
        assert client.get(url + suffix + "?attempt=3", headers=headers).status_code == 404
        assert client.get(url + suffix + "?attempt=1").status_code == 401
        wrong = url.replace(f"projects/{pid}", f"projects/{pid+1}")
        assert client.get(wrong + suffix + "?attempt=1", headers=headers).status_code == 404

    legacy_rid = _make_run(pid, "succeeded", b"legacy-log-line\n", legacy=True)
    legacy_url = f"/api/v1/projects/{pid}/pipeline-runs/{legacy_rid}/steps/probe/logs"
    assert client.get(legacy_url, headers=headers).json()["content"] == "legacy-log-line\n"
    assert client.get(legacy_url + "/download", headers=headers).content == b"legacy-log-line\n"

    _, other_token = register_and_login(client, "other_user", "other@example.com")
    other_headers = {"Authorization": f"Bearer {other_token}"}
    for suffix in ("", "/stream", "/download"):
        assert client.get(url + suffix + "?attempt=1", headers=other_headers).status_code in {403, 404}


def test_sse_reconnect_reset_and_denied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARTIFACT_STORAGE_DIR", str(tmp_path / "logs"))
    rel = "project_1/log/run_1/sse.log"
    log_file = resolve_artifact_path(rel)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_bytes(b"hello\n")

    async def _collect(gen) -> list[str]:
        return [chunk async for chunk in gen]

    frames_reconnect = asyncio.run(_collect(
        stream_log_sse(read_state=lambda: (rel, False), offset=0, poll_interval=0.01, max_seconds=0.03)
    ))
    assert any(f.startswith("event: log") for f in frames_reconnect)
    assert frames_reconnect[-1].startswith("event: reconnect")

    frames_reset = asyncio.run(_collect(
        stream_log_sse(read_state=lambda: (rel, False), offset=100, poll_interval=0.01, max_seconds=0.2)
    ))
    assert frames_reset == ["event: reset\ndata: {}\n\n"]

    def _deny() -> tuple[str, bool]:
        raise AppError(403, "FORBIDDEN", "无权访问")

    frames_denied = asyncio.run(_collect(
        stream_log_sse(read_state=_deny, offset=0, poll_interval=0.01, max_seconds=0.2)
    ))
    assert frames_denied == ["event: denied\ndata: {}\n\n"]


def test_settlement_evidence_and_idempotency(client: TestClient, tmp_path: Path) -> None:
    headers, pid = setup_execution_project(client, "log_recovery")
    matrix = {"succeeded": "incomplete", "failed": "failed", "cancelled": "cancelled", "timed_out": "failed"}
    runs = {status: _make_run(pid, status, b"") for status in matrix}
    complete_ok_rid = _make_run(pid, "succeeded", b"ok\n", with_passed_result=True)
    cancel_api_rid = _make_run(pid, "cancelled", b"")

    resp = client.get(f"/api/v1/projects/{pid}/pipeline-runs/{cancel_api_rid}", headers=headers)
    assert resp.status_code == 200 and resp.json()["status"] == "cancelled"
    with SessionLocal() as db:
        c_run = db.get(PipelineRun, cancel_api_rid)
        c_test = db.get(ExecutionRun, c_run.test_run_id)
        c_step = db.query(PipelineStepRun).filter_by(pipeline_run_id=cancel_api_rid).one()
        assert c_run.finished_at is not None and c_test.status == "cancelled" and c_step.status == "cancelled"

        assert reconcile_orphan_pipeline_runs(db, project_id=pid + 1) == 0
        assert reconcile_orphan_pipeline_runs(db, project_id=pid) == len(matrix) + 1
        db.commit()
        assert reconcile_orphan_pipeline_runs(db, project_id=pid) == 0
        for status, rid in runs.items():
            run = db.get(PipelineRun, rid)
            expected_run_status = "incomplete" if status == "succeeded" else status
            assert run.status == expected_run_status and run.finished_at and run.report_id is None
            if status == "succeeded":
                assert run.error_message
            test = db.get(ExecutionRun, run.test_run_id)
            assert test.status == matrix[status] and test.finished_at == run.finished_at
            step = db.query(PipelineStepRun).filter_by(pipeline_run_id=rid).one()
            assert step.attempts[-1]["status"] == "interrupted"
            assert step.attempts[0]["status"] == "failed"

        ok_run = db.get(PipelineRun, complete_ok_rid)
        ok_test = db.get(ExecutionRun, ok_run.test_run_id)
        assert ok_run.status == "succeeded" and ok_test.status == "passed"

        missing_job_rid = _make_run(pid, "running", b"")
        m_run = db.get(PipelineRun, missing_job_rid)
        assert reconcile_pipeline_run_with_terminal_job(db, m_run, None) is True
        db.commit()
        assert m_run.status == "incomplete"
        assert db.get(ExecutionRun, m_run.test_run_id).status == "incomplete"

        stale_ctx = ExecutionContext(execution_engine, ok_run.job_id, pid, 20, 60, claim_token="wrong-token")
        with pytest.raises(RuntimeError, match="流水线执行权已失效"):
            archive_pipeline_execution(
                ctx=stale_ctx, project_id=pid, pipeline_run_id=complete_ok_rid, test_run_id=ok_run.test_run_id,
                triggered_by=None, run_dir=tmp_path, final_status="succeeded", first_error="", total_duration_ms=10,
                step_statuses={}, step_isolation_summary={}, step_log_paths=[], parsed_cases=[],
                allure_results_dirs=[], artifact_globs=[],
            )
