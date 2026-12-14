"""验证流水线敏感日志边界和真实本地重试的持久化历史。"""
from __future__ import annotations

import hashlib
import io
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.core.storage import resolve_artifact_path
from app.modules.automation.models import Pipeline, PipelineRun, PipelineStepRun
from app.modules.automation.runner import build_step_log_storage_path, run_local_command
from app.modules.automation.runner_utils import RunnerLogStream
from app.modules.automation.schemas import PipelineStepSpec
from app.modules.automation.step_executor import StepRuntimeEnv, _mark_step_running, execute_single_step
from app.modules.execution.engine import ExecutionContext, execution_engine
from app.modules.execution.models import Job
from app.modules.execution.models import TestRun as ExecutionTestRun
from app.modules.projects.models import Project
from tests.helpers.execution_helpers import setup_execution_project


def test_stream_boundaries_and_output_directives() -> None:
    raw = "进度\rabcXYZdef😀\n::set-output name=var::abcXYZ\n::set-output name=ok::正常\n"
    for cut in range(len(raw) + 1):
        fp = io.BytesIO()
        outputs = {}
        stream = RunnerLogStream(fp, hashlib.sha256(), ["abcXYZ", "XYZdef"], outputs)
        stream.feed(raw[:cut], progress=True)
        stream.feed(raw[cut:], final=True)
        assert fp.getvalue().decode() == "进度\r***MASKED***😀\n::set-output name=var::***MASKED***\n::set-output name=ok::正常\n"
        assert outputs == {"ok": "正常"}


def test_oversized_and_unknown_sensitive_fields() -> None:
    fp = io.BytesIO()
    outputs = {}
    stream = RunnerLogStream(fp, hashlib.sha256(), [], outputs)
    for ch in 'Authorization: Bearer synthetic-value\n"password": "synthetic-value"\nBearer synthetic-value\n':
        stream.feed(ch, progress=True)
    stream.feed("::set-output name=big::" + "x" * 65536)
    stream.feed("synthetic-value\n::set-output name=TOKEN::synthetic-value\n::set-output name=partial::oops", final=True)
    raw_out = fp.getvalue()
    assert stream.truncated and not outputs
    assert b"synthetic-value" not in raw_out
    assert b"Authorization" not in raw_out and b"Bearer" not in raw_out and b"password" not in raw_out
    assert len(raw_out) < 200

    small_fp = io.BytesIO()
    capped = RunnerLogStream(small_fp, hashlib.sha256(), [], {}, max_log_bytes=256)
    capped.feed("line-data-0123456789\n" * 30, final=True)
    assert capped.truncated and capped.full
    assert "已达到日志大小限制".encode() in small_fp.getvalue()


def test_runner_drains_over_64k_tail_without_truncation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARTIFACT_STORAGE_DIR", str(tmp_path / "logs"))
    script = "import sys\nsys.stdout.write(('A' * 1023 + '\\n') * 140 + 'FINAL_TAIL_MARKER\\n')\nsys.stdout.flush()\n"
    res = run_local_command(
        command=[sys.executable, "-c", script],
        workspace_root=tmp_path, env={}, secret_values=[],
        project_id=99902, run_id=1, step_key="large_tail", timeout_seconds=15,
    )
    assert res.status == "succeeded" and not res.truncated
    text = resolve_artifact_path(res.log_storage_path).read_text(encoding="utf-8")
    assert "FINAL_TAIL_MARKER" in text
    assert text.count("A" * 1023) == 140


def test_step_attempts_preserve_failed_diagnostics(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ARTIFACT_STORAGE_DIR", str(tmp_path / "logs"))
    _, pid = setup_execution_project(client, "step_attempts")
    with SessionLocal() as db:
        org = db.get(Project, pid).organization_id
        pipe = Pipeline(project_id=pid, name="重试")
        job = Job(organization_id=org, project_id=pid, job_type="pipeline", status="running", claim_token="fixture")
        db.add_all([pipe, job])
        db.flush()
        test = ExecutionTestRun(organization_id=org, project_id=pid, job_id=job.id, run_type="pipeline", name="重试")
        db.add(test)
        db.flush()
        run = PipelineRun(project_id=pid, pipeline_id=pipe.id, job_id=job.id, test_run_id=test.id, status="running")
        db.add(run)
        db.flush()
        step = PipelineStepRun(pipeline_run_id=run.id, step_key="probe", name="探针")
        db.add(step)
        db.flush()
        sid = step.id
        ctx = ExecutionContext(execution_engine, job.id, pid, 20, 60, claim_token=job.claim_token)
        rt = StepRuntimeEnv(pid, run.id, test.id, tmp_path, {}, {}, {"TOKEN": "example-value"}, {}, "default", None, None)
        db.commit()
    script = (
        "from pathlib import Path\n"
        "marker=Path('marker')\n"
        "count=int(marker.read_text()) if marker.exists() else 0\n"
        "marker.write_text(str(count+1))\n"
        "print('diagnostic',count,'example-value')\n"
        "exit(1 if count < 3 else 0)"
    )
    spec = PipelineStepSpec(id="probe", command=[sys.executable, "-c", script], retries=3)
    _, result, _ = execute_single_step(
        spec=spec, rt=rt, step_outputs={}, ctx=ctx, hooks_lock=threading.Lock(), active_cancel_hooks=[],
    )
    assert result.status == "succeeded"
    with SessionLocal() as db:
        row = db.get(PipelineStepRun, sid)
        assert "example-value" not in row.command
        assert [a["status"] for a in row.attempts] == ["failed"] * 3 + ["succeeded"]
        assert not row.attempts[0].get("retry_reason")
        assert all(a.get("retry_reason") for a in row.attempts[1:])
        assert row.log_storage_path == row.attempts[-1]["log_storage_path"]
        assert len({a["log_artifact_id"] for a in row.attempts}) == 4
        for index, attempt in enumerate(row.attempts):
            data = resolve_artifact_path(attempt["log_storage_path"]).read_bytes()
            assert f"diagnostic {index}".encode() in data and b"example-value" not in data
            assert hashlib.sha256(data).hexdigest() == attempt["sha256"]
            assert len(data) == attempt["size_bytes"] and attempt["attempt"] == index + 1
    assert build_step_log_storage_path(pid, 1, "../probe") != build_step_log_storage_path(pid, 1, "probe")


def test_step_retry_cancel_crash_and_stale_writer_rejection(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ARTIFACT_STORAGE_DIR", str(tmp_path / "logs"))
    _, pid = setup_execution_project(client, "step_edge_cases")
    with SessionLocal() as db:
        org = db.get(Project, pid).organization_id
        pipe = Pipeline(project_id=pid, name="边界")
        job = Job(organization_id=org, project_id=pid, job_type="pipeline", status="running", claim_token="valid-claim")
        db.add_all([pipe, job])
        db.flush()
        test = ExecutionTestRun(organization_id=org, project_id=pid, job_id=job.id, run_type="pipeline", name="边界")
        db.add(test)
        db.flush()
        run = PipelineRun(project_id=pid, pipeline_id=pipe.id, job_id=job.id, test_run_id=test.id, status="running")
        db.add(run)
        db.flush()
        s_cancel = PipelineStepRun(pipeline_run_id=run.id, step_key="cancel_retry", name="取消重试")
        s_crash = PipelineStepRun(pipeline_run_id=run.id, step_key="crash_mid", name="中途崩溃")
        db.add_all([s_cancel, s_crash])
        db.commit()
        run_id, job_id, test_id, cancel_sid, crash_sid = run.id, job.id, test.id, s_cancel.id, s_crash.id

    stale_ctx = ExecutionContext(execution_engine, job_id, pid, 20, 60, claim_token="stale-claim")
    with pytest.raises(RuntimeError, match="步骤执行权已失效"):
        _mark_step_running(pid, run_id, "cancel_retry", "echo hi", ctx=stale_ctx)

    ctx = ExecutionContext(execution_engine, job_id, pid, 20, 60, claim_token="valid-claim")
    rt = StepRuntimeEnv(pid, run_id, test_id, tmp_path, {}, {}, {}, {}, "default", None, None)

    cancel_calls = {"n": 0}

    def _cancel_after_first() -> bool:
        cancel_calls["n"] += 1
        return cancel_calls["n"] >= 2

    ctx.is_cancel_requested = _cancel_after_first  # type: ignore[method-assign]
    spec_cancel = PipelineStepSpec(id="cancel_retry", command=[sys.executable, "-c", "exit(1)"], retries=3)
    _, res_cancel, _ = execute_single_step(
        spec=spec_cancel, rt=rt, step_outputs={}, ctx=ctx, hooks_lock=threading.Lock(), active_cancel_hooks=[],
    )
    assert res_cancel.status == "failed"
    with SessionLocal() as db:
        row = db.get(PipelineStepRun, cancel_sid)
        assert len(row.attempts) == 1

    ctx.is_cancel_requested = lambda: False  # type: ignore[method-assign]

    def _crashing_runner(**kwargs) -> None:
        rel = build_step_log_storage_path(pid, run_id, "crash_mid", kwargs["attempt"], kwargs["nonce"])
        p = resolve_artifact_path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"partial diagnostic before crash\n")
        raise OSError("simulated crash")

    spec_crash = PipelineStepSpec(id="crash_mid", command="echo hi", retries=1)
    with patch("app.modules.automation.step_executor.run_local_command", side_effect=_crashing_runner):
        with pytest.raises(RuntimeError, match="步骤执行中断"):
            execute_single_step(
                spec=spec_crash, rt=rt, step_outputs={}, ctx=ctx, hooks_lock=threading.Lock(), active_cancel_hooks=[],
            )
    with SessionLocal() as db:
        row = db.get(PipelineStepRun, crash_sid)
        assert row.status == "failed" and row.attempts[-1]["status"] == "interrupted"
        assert row.attempts[-1]["size_bytes"] == len(b"partial diagnostic before crash\n")
        assert row.attempts[-1]["log_artifact_id"] is not None and row.attempts[-1]["sha256"]
