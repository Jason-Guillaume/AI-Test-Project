"""TestRun / TestResult / Artifact 协议创建、状态聚合与查询服务。"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.core.storage import resolve_artifact_path, save_artifact_bytes
from app.modules.execution.models import Artifact, TestResult, TestRun
from app.modules.execution.schemas import ArtifactOut, TestResultOut, TestRunOut


class RunArtifactService:
    """统一 TestRun / TestResult / Artifact 托管与状态聚合服务。"""

    @staticmethod
    def create_run(
        db: Session,
        *,
        org_id: int,
        project_id: int,
        run_type: str,
        name: str,
        user_id: int | None,
        job_id: int | None = None,
        plan_id: int | None = None,
        suite_id: int | None = None,
        environment_id: int | None = None,
    ) -> TestRun:
        run = TestRun(
            organization_id=org_id,
            project_id=project_id,
            job_id=job_id,
            plan_id=plan_id,
            suite_id=suite_id,
            environment_id=environment_id,
            run_type=run_type,
            name=name,
            status="running",
            triggered_by=user_id,
            started_at=datetime.now(UTC),
        )
        db.add(run)
        db.flush()
        return run

    @staticmethod
    def add_result(
        db: Session,
        *,
        run: TestRun,
        case_title: str,
        status: str,
        duration_ms: int = 0,
        case_id: int | None = None,
        actual_result: str = "",
        error_message: str = "",
        step_logs: list | None = None,
        metrics_json: dict | None = None,
    ) -> TestResult:
        res = TestResult(
            run_id=run.id,
            project_id=run.project_id,
            case_id=case_id,
            case_title=case_title,
            status=status,
            duration_ms=duration_ms,
            actual_result=actual_result,
            error_message=error_message,
            step_logs=step_logs or [],
            metrics_json=metrics_json or {},
        )
        db.add(res)
        db.flush()
        return res

    @staticmethod
    def evaluate_run_status(
        *,
        total_count: int,
        passed_count: int,
        failed_count: int,
        blocked_count: int,
        skipped_count: int,
        cancelled_count: int,
        unexecuted_count: int,
    ) -> str:
        """统一测试运行结论判定（严禁将全量未执行、全量阻塞或空结果集判定为 passed）。"""
        if total_count <= 0:
            return "incomplete"
        if failed_count > 0:
            return "failed"
        if cancelled_count == total_count:
            return "cancelled"
        if blocked_count > 0:
            return "blocked"
        executed_count = passed_count + failed_count + blocked_count
        if executed_count <= 0 or passed_count <= 0:
            return "incomplete"
        return "passed"

    @staticmethod
    def finalize_run(
        db: Session,
        run: TestRun,
        *,
        summary_extra: dict[str, Any] | None = None,
        override_status: str | None = None,
        override_duration_ms: int | None = None,
        preserve_finished_at: bool = False,
    ) -> TestRun:
        # 仅统计每个逻辑测试的最终结论，重试尝试单独保留但不重复计数
        rows = db.scalars(select(TestResult).where(TestResult.run_id == run.id, TestResult.is_final.is_(True))).all()
        run.total_count = len(rows)
        run.passed_count = sum(1 for r in rows if r.status == "passed")
        run.failed_count = sum(1 for r in rows if r.status in {"failed", "error"})
        run.blocked_count = sum(1 for r in rows if r.status == "blocked")
        run.skipped_count = sum(1 for r in rows if r.status == "skipped")
        run.cancelled_count = sum(1 for r in rows if r.status == "cancelled")
        run.unexecuted_count = sum(1 for r in rows if r.status in {"unexecuted", "pending", "not_run"})
        run.duration_ms = override_duration_ms if override_duration_ms is not None else sum(r.duration_ms for r in rows)
        run.status = override_status or RunArtifactService.evaluate_run_status(
            total_count=run.total_count,
            passed_count=run.passed_count,
            failed_count=run.failed_count,
            blocked_count=run.blocked_count,
            skipped_count=run.skipped_count,
            cancelled_count=run.cancelled_count,
            unexecuted_count=run.unexecuted_count,
        )
        if not preserve_finished_at or run.finished_at is None:
            run.finished_at = datetime.now(UTC)
        executed_count = run.passed_count + run.failed_count + run.blocked_count
        pass_rate = round((run.passed_count / run.total_count) * 100, 2) if run.total_count else 0.0
        run.summary_json = {
            "status": run.status,
            "total_count": run.total_count,
            "executed_count": executed_count,
            "passed_count": run.passed_count,
            "failed_count": run.failed_count,
            "blocked_count": run.blocked_count,
            "skipped_count": run.skipped_count,
            "cancelled_count": run.cancelled_count,
            "unexecuted_count": run.unexecuted_count,
            "duration_ms": run.duration_ms,
            "pass_rate": pass_rate,
            **(summary_extra or {}),
        }
        db.flush()
        return run

    @staticmethod
    def save_artifact(
        db: Session,
        *,
        project_id: int,
        kind: str,
        filename: str,
        content: bytes,
        content_type: str = "application/octet-stream",
        run_id: int | None = None,
        result_id: int | None = None,
    ) -> Artifact:
        rel_path, size_bytes, digest = save_artifact_bytes(
            project_id=project_id, category=kind, filename=filename, content=content
        )
        art = Artifact(
            project_id=project_id,
            run_id=run_id,
            result_id=result_id,
            kind=kind,
            name=filename,
            content_type=content_type,
            storage_path=rel_path,
            size_bytes=size_bytes,
            sha256=digest,
        )
        db.add(art)
        db.flush()
        return art

    @staticmethod
    def register_existing_artifact(
        db: Session,
        *,
        project_id: int,
        kind: str,
        name: str,
        storage_path: str,
        size_bytes: int,
        sha256: str,
        content_type: str = "application/octet-stream",
        run_id: int | None = None,
        result_id: int | None = None,
    ) -> Artifact:
        """登记已落盘到受控产物目录的文件元数据（如真实 Allure 静态报告目录入口或增量日志文件）。"""
        resolve_artifact_path(storage_path)
        art = Artifact(
            project_id=project_id,
            run_id=run_id,
            result_id=result_id,
            kind=kind,
            name=name,
            content_type=content_type,
            storage_path=storage_path,
            size_bytes=size_bytes,
            sha256=sha256,
        )
        db.add(art)
        db.flush()
        return art

    @staticmethod
    def list_runs(
        db: Session, auth: AuthContext, project_id: int, *, page: int, page_size: int, run_type: str | None = None
    ) -> PaginatedResponse[TestRunOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(TestRun).where(TestRun.project_id == project_id)
        if run_type:
            stmt = stmt.where(TestRun.run_type == run_type)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(TestRun.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
        return PaginatedResponse(
            items=[TestRunOut.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    @staticmethod
    def get_run(db: Session, auth: AuthContext, project_id: int, run_id: int) -> TestRunOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        run = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id))
        if run is None:
            raise AppError(404, "RUN_NOT_FOUND", "执行记录不存在")
        return TestRunOut.model_validate(run)

    @staticmethod
    def list_results(db: Session, auth: AuthContext, project_id: int, run_id: int) -> list[TestResultOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        run = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id))
        if run is None:
            raise AppError(404, "RUN_NOT_FOUND", "执行记录不存在")
        rows = db.scalars(select(TestResult).where(TestResult.run_id == run_id).order_by(TestResult.id.asc())).all()
        return [TestResultOut.model_validate(r) for r in rows]

    @staticmethod
    def list_artifacts(db: Session, auth: AuthContext, project_id: int, run_id: int | None = None) -> list[ArtifactOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Artifact).where(Artifact.project_id == project_id)
        if run_id is not None:
            stmt = stmt.where(Artifact.run_id == run_id)
        rows = db.scalars(stmt.order_by(Artifact.id.desc()).limit(200)).all()
        return [ArtifactOut.model_validate(a) for a in rows]

    @staticmethod
    def get_artifact_file(db: Session, auth: AuthContext, project_id: int, artifact_id: int) -> tuple[Artifact, Path]:
        require_project_role(db, auth, project_id, min_role="viewer")
        art = db.scalar(select(Artifact).where(Artifact.id == artifact_id, Artifact.project_id == project_id))
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "测试产物不存在")
        path = resolve_artifact_path(art.storage_path)
        if not path.exists():
            raise AppError(404, "ARTIFACT_FILE_MISSING", "产物文件不存在")
        return art, path
