"""用例直接运行服务：预览、启动（无需测试计划）、手工结果登记、完成收尾与失败重跑。

一次运行 = 一个 TestRun；自动目标交由 case_run 后台任务执行，手工目标预先登记为 unexecuted 待测试人员逐条录入，
专业执行器与仅证据类目标如实记录为未执行及原因。全部目标未执行时运行结论为 incomplete，绝不判定为通过。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.engine import execution_engine
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import TERMINAL_JOB_STATUSES, Job, TestResult, TestRun
from app.modules.execution.schemas import TestResultOut, TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.execution import (
    CaseRunPreviewOut,
    CaseRunSelection,
    CaseRunStart,
    ManualResultUpdate,
)
from app.modules.test_management.services.case_run_executor import CASE_RUN_JOB_TYPE, finalize_case_run
from app.modules.test_management.services.case_selection import build_preview

RUN_TYPE = "case_run"


def _load_run(db: Session, project_id: int, run_id: int) -> TestRun:
    run = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id, TestRun.run_type == RUN_TYPE))
    if run is None:
        raise AppError(404, "RUN_NOT_FOUND", "用例运行记录不存在")
    return run


def _pending_job(db: Session, run: TestRun) -> Job | None:
    if run.job_id is None:
        return None
    job = db.get(Job, run.job_id)
    return job if job is not None and job.status not in TERMINAL_JOB_STATUSES else None


def _precreate_results(db: Session, run: TestRun, preview: CaseRunPreviewOut, user_id: int) -> None:
    for t in preview.targets:
        if t.mode == "auto":
            continue
        provenance = "manual" if t.mode == "manual" else t.mode
        scope = "manual_steps" if t.mode == "manual" else ("code_test" if t.mode == "evidence" else "partial_binding")
        envelope = build_evidence_envelope(
            project_id=run.project_id, run_id=run.id, case_key=t.case_key, case_version=t.case_version,
            binding_id=t.link_id, binding_version=t.binding_version, asset_type=t.asset_type,
            asset_id=t.asset_id, asset_revision=t.asset_revision,
            coverage_role="full" if t.mode == "manual" else t.coverage_role,
            is_required=t.is_required, environment_id=run.environment_id,
            test_identity=f"{t.case_key}:{t.mode}", provenance=provenance, evidence_scope=scope,
        )
        metrics = attach_evidence_envelope(
            {"mode": t.mode, "case_key": t.case_key, "case_version": t.case_version, "link_id": t.link_id,
             "asset_type": t.asset_type, "asset_id": t.asset_id, "asset_revision": t.asset_revision},
            envelope,
        )
        ExecutionService.add_result(
            db, run=run, case_id=t.case_id, case_title=t.case_title, status="unexecuted",
            actual_result=t.reason, metrics_json=metrics,
        )


class CaseRunService:
    """无需测试计划的用例直接运行入口。"""

    @staticmethod
    def preview(db: Session, auth: AuthContext, project_id: int, body: CaseRunSelection) -> CaseRunPreviewOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        return build_preview(db, project_id, body)

    @staticmethod
    def start(db: Session, auth: AuthContext, project_id: int, body: CaseRunStart) -> TestRunOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        idem = f"case-run:{project_id}:{body.idempotency_key}" if body.idempotency_key else None
        if idem:
            existing = db.scalar(select(TestRun).where(TestRun.import_idempotency_key == idem))
            if existing is not None:
                return TestRunOut.model_validate(existing)
        preview = build_preview(db, project_id, body)
        if preview.case_count == 0:
            raise AppError(422, "RUN_SELECTION_EMPTY", "未选择任何有效用例")
        if preview.ambiguous_count:
            raise AppError(422, "RUN_BINDING_AMBIGUOUS", f"{preview.ambiguous_count} 条用例存在多个可执行绑定，请先在预览中选择")
        auto = [t for t in preview.targets if t.mode == "auto"]
        summary = {"case_count": preview.case_count, "manual_count": preview.manual_count, "auto_count": preview.auto_count,
                   "unique_auto_target_count": preview.unique_auto_target_count, "not_runnable_count": preview.not_runnable_count,
                   "execution_set_id": body.execution_set_id}
        run = ExecutionService.create_run(
            db, org_id=org_id, project_id=project_id, run_type=RUN_TYPE, user_id=auth.user_id,
            name=body.name.strip() or f"用例运行：{preview.case_count} 条", environment_id=body.environment_id,
        )
        run.import_idempotency_key = idem
        run.summary_json = {"status": "running", **summary}
        _precreate_results(db, run, preview, auth.user_id)
        if auto:
            job, _ = execution_engine.submit_job(
                db, org_id=org_id, project_id=project_id, job_type=CASE_RUN_JOB_TYPE, user_id=auth.user_id,
                payload={"run_id": run.id, "environment_id": body.environment_id, "execution_mode": body.execution_mode,
                         "max_concurrency": body.max_concurrency, "timeout_seconds": body.timeout_seconds,
                         "targets": [t.model_dump() for t in auto], "summary": summary},
                concurrency_key=f"case-run:{run.id}", is_idempotent=False, max_retries=0,
                timeout_seconds=int(body.timeout_seconds * max(len(auto), 1)) + 60, auto_dispatch=False,
            )
            run.job_id = job.id
        db.commit()
        if auto:
            execution_engine.dispatch_pending_jobs()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def record_manual_result(
        db: Session, auth: AuthContext, project_id: int, run_id: int, result_id: int, body: ManualResultUpdate
    ) -> TestResultOut:
        require_project_role(db, auth, project_id, min_role="tester")
        run = _load_run(db, project_id, run_id)
        if run.finished_at is not None:
            raise AppError(409, "RUN_ALREADY_COMPLETED", "运行已完成，结果不可再修改")
        res = db.scalar(select(TestResult).where(TestResult.id == result_id, TestResult.run_id == run.id))
        if res is None or (res.metrics_json or {}).get("mode") != "manual":
            raise AppError(404, "MANUAL_RESULT_NOT_FOUND", "该结果不是待登记的手工结果")
        case = db.get(TestCase, res.case_id) if res.case_id else None
        steps = (case.steps if case else []) or []
        step_logs = []
        for sr in body.step_results:
            spec = steps[sr.index] if sr.index < len(steps) and isinstance(steps[sr.index], dict) else {}
            step_logs.append({"index": sr.index, "action": spec.get("action") or spec.get("step") or "",
                              "expected": spec.get("expected") or "", "status": sr.status, "actual": sr.actual})
        res.status = body.status
        res.actual_result = body.actual_result
        res.error_message = body.comment if body.status in {"failed", "blocked"} else ""
        res.step_logs = step_logs
        res.executed_by = auth.user_id
        now_iso = datetime.now(UTC).isoformat()
        existing_metrics = dict(res.metrics_json or {})
        envelope = build_evidence_envelope(
            project_id=run.project_id, run_id=run.id,
            case_key=str(existing_metrics.get("case_key") or ""),
            case_version=existing_metrics.get("case_version"),
            coverage_role="full", is_required=bool(existing_metrics.get("is_required", False)),
            environment_id=run.environment_id, test_identity=f"{existing_metrics.get('case_key') or res.case_id}:manual",
            attempt_no=res.attempt_no, is_final=res.is_final, executed_at=now_iso,
            provenance="manual", evidence_scope="manual_steps",
        )
        res.metrics_json = attach_evidence_envelope(
            {**existing_metrics, "recorded_at": now_iso, "comment": body.comment}, envelope
        )
        db.commit()
        db.refresh(res)
        return TestResultOut.model_validate(res)

    @staticmethod
    def complete(db: Session, auth: AuthContext, project_id: int, run_id: int) -> TestRunOut:
        require_project_role(db, auth, project_id, min_role="tester")
        run = _load_run(db, project_id, run_id)
        if run.finished_at is not None:
            return TestRunOut.model_validate(run)
        if _pending_job(db, run) is not None:
            raise AppError(409, "RUN_AUTO_PART_RUNNING", "自动执行部分尚未结束，请稍后再完成")
        finalize_case_run(db, run, {k: v for k, v in (run.summary_json or {}).items() if k != "status"})
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def rerun_failed(db: Session, auth: AuthContext, project_id: int, run_id: int) -> TestRunOut:
        """从历史运行（含已下线测试计划产生的运行）提取失败用例，发起新的直接运行。"""
        source = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id))
        if source is None:
            raise AppError(404, "RUN_NOT_FOUND", "源运行记录不存在")
        failed: list[Any] = list(dict.fromkeys(db.scalars(select(TestResult.case_id).where(
            TestResult.run_id == run_id, TestResult.is_final.is_(True), TestResult.case_id.is_not(None),
            TestResult.status.in_(["failed", "error", "blocked"]),
        )).all()))
        if not failed:
            raise AppError(400, "NO_FAILED_CASES_TO_RERUN", "源运行记录中没有可重跑的失败用例")
        body = CaseRunStart(case_ids=failed, environment_id=source.environment_id, name=f"失败重跑：源运行 #{run_id}")
        return CaseRunService.start(db, auth, project_id, body)
