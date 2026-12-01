"""流水线执行结果、日志、构建产物与真实 Allure 报告归档模块。"""
from __future__ import annotations

import mimetypes
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.storage import resolve_artifact_path
from app.modules.automation.models import PipelineRun, PipelineStepRun
from app.modules.automation.reporters import ParsedTestCaseResult, generate_real_allure_report
from app.modules.automation.runner import collect_workspace_artifacts
from app.modules.execution.models import TestRun
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report


def _save_combined_log(
    db: Session,
    *,
    project_id: int,
    test_run_id: int,
    pipeline_run_id: int,
    step_log_paths: list[tuple[str, str]],
) -> int:
    combined_parts: list[str] = []
    for sid, rel_p in step_log_paths:
        abs_p = resolve_artifact_path(rel_p)
        if abs_p.exists():
            combined_parts.append(f"===== STEP: {sid} =====\n" + abs_p.read_text(encoding="utf-8", errors="replace"))
    combined_bytes = ("\n".join(combined_parts) or "无输出日志\n").encode()
    art = ExecutionService.save_artifact(
        db,
        project_id=project_id,
        run_id=test_run_id,
        kind="log",
        filename=f"pipeline_run_{pipeline_run_id}.log",
        content=combined_bytes,
        content_type="text/plain; charset=utf-8",
    )
    return art.id


def _persist_test_results(
    db: Session,
    *,
    t_run: TestRun,
    pipeline_run_id: int,
    parsed_cases: list[ParsedTestCaseResult],
) -> None:
    if parsed_cases:
        for tc in parsed_cases:
            ExecutionService.add_result(
                db,
                run=t_run,
                case_title=tc.case_title,
                status=tc.status,
                duration_ms=tc.duration_ms,
                actual_result=tc.actual_result,
                error_message=tc.error_message,
                metrics_json=tc.metrics_json or {},
            )
        return

    step_rows = db.scalars(
        select(PipelineStepRun)
        .where(PipelineStepRun.pipeline_run_id == pipeline_run_id)
        .order_by(PipelineStepRun.id.asc())
    ).all()
    for srow in step_rows:
        mapped = "passed" if srow.status == "succeeded" else "skipped" if srow.status == "skipped" else "failed"
        ExecutionService.add_result(
            db,
            run=t_run,
            case_title=f"步骤: {srow.name} ({srow.step_key})",
            status=mapped,
            duration_ms=srow.duration_ms,
            error_message=srow.error_message,
            metrics_json={"exit_code": srow.exit_code, "step_status": srow.status},
        )


def _archive_workspace_artifacts(
    db: Session,
    *,
    project_id: int,
    test_run_id: int,
    run_dir: Path,
    artifact_globs: list[str],
) -> list[int]:
    collected_files = collect_workspace_artifacts(run_dir, artifact_globs)
    ids: list[int] = []
    for fpath in collected_files:
        ctype = mimetypes.guess_type(fpath.name)[0] or "application/octet-stream"
        art = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=test_run_id,
            kind="attachment",
            filename=fpath.name,
            content=fpath.read_bytes(),
            content_type=ctype,
        )
        ids.append(art.id)
    return ids


def _archive_allure_report(
    db: Session,
    *,
    project_id: int,
    test_run_id: int,
    allure_results_dirs: list[Path],
) -> tuple[int | None, dict[str, Any]]:
    for adir in allure_results_dirs:
        if list(adir.glob("*-result.json")):
            bundle = generate_real_allure_report(results_dir=adir, project_id=project_id, run_id=test_run_id)
            allure_art = ExecutionService.register_existing_artifact(
                db,
                project_id=project_id,
                run_id=test_run_id,
                kind="allure",
                name="index.html",
                storage_path=bundle.index_rel_path,
                size_bytes=bundle.size_bytes,
                sha256=bundle.sha256,
                content_type="text/html; charset=utf-8",
            )
            return allure_art.id, {
                "allure_artifact_id": allure_art.id,
                "allure_report_dir": bundle.report_dir_rel_path,
                "allure_file_count": bundle.file_count,
                "allure_cli_version": bundle.allure_version,
            }
    return None, {}


def _finalize_and_create_report(
    db: Session,
    *,
    project_id: int,
    pipeline_run_id: int,
    test_run_id: int,
    triggered_by: int | None,
    p_run: PipelineRun,
    t_run: TestRun,
    final_status: str,
    first_error: str,
    total_duration_ms: int,
    combined_log_id: int,
    collected_ids: list[int],
    step_statuses: dict[str, str],
    step_isolation_summary: dict[str, dict[str, str]],
    allure_art_id: int | None,
    allure_meta: dict[str, Any],
) -> None:
    p_run.allure_artifact_id = allure_art_id
    run_status = "passed" if final_status == "succeeded" else "cancelled" if final_status == "cancelled" else "failed"
    ExecutionService.finalize_run(
        db,
        t_run,
        override_status=run_status,
        override_duration_ms=total_duration_ms,
        summary_extra={
            "pipeline_run_id": pipeline_run_id,
            "log_artifact_id": combined_log_id,
            "collected_artifact_ids": collected_ids,
            "step_statuses": step_statuses,
            "step_isolation": step_isolation_summary,
            **allure_meta,
        },
    )
    report = Report(
        project_id=project_id,
        run_id=test_run_id,
        report_type="pipeline",
        title=f"本地流水线报告：{t_run.name}",
        summary_json=t_run.summary_json,
        allure_artifact_id=allure_art_id,
        created_by=triggered_by,
    )
    db.add(report)
    db.flush()

    p_run.report_id = report.id
    p_run.status = final_status
    p_run.duration_ms = total_duration_ms
    p_run.error_message = first_error
    p_run.finished_at = datetime.now(UTC)


def archive_pipeline_execution(
    *,
    project_id: int,
    pipeline_run_id: int,
    test_run_id: int,
    triggered_by: int | None,
    run_dir: Path,
    final_status: str,
    first_error: str,
    total_duration_ms: int,
    step_statuses: dict[str, str],
    step_isolation_summary: dict[str, dict[str, str]],
    step_log_paths: list[tuple[str, str]],
    parsed_cases: list[ParsedTestCaseResult],
    allure_results_dirs: list[Path],
    artifact_globs: list[str],
) -> int | None:
    """汇总并落库流水线总日志、测试结果、构建产物、Allure 报告与 Report 记录。"""
    with SessionLocal() as db:
        p_run = db.get(PipelineRun, pipeline_run_id)
        t_run = db.get(TestRun, test_run_id)
        assert p_run is not None and t_run is not None

        combined_log_id = _save_combined_log(
            db,
            project_id=project_id,
            test_run_id=test_run_id,
            pipeline_run_id=pipeline_run_id,
            step_log_paths=step_log_paths,
        )
        p_run.log_artifact_id = combined_log_id

        _persist_test_results(db, t_run=t_run, pipeline_run_id=pipeline_run_id, parsed_cases=parsed_cases)
        collected_ids = _archive_workspace_artifacts(
            db,
            project_id=project_id,
            test_run_id=test_run_id,
            run_dir=run_dir,
            artifact_globs=artifact_globs,
        )
        allure_art_id, allure_meta = _archive_allure_report(
            db,
            project_id=project_id,
            test_run_id=test_run_id,
            allure_results_dirs=allure_results_dirs,
        )
        _finalize_and_create_report(
            db,
            project_id=project_id,
            pipeline_run_id=pipeline_run_id,
            test_run_id=test_run_id,
            triggered_by=triggered_by,
            p_run=p_run,
            t_run=t_run,
            final_status=final_status,
            first_error=first_error,
            total_duration_ms=total_duration_ms,
            combined_log_id=combined_log_id,
            collected_ids=collected_ids,
            step_statuses=step_statuses,
            step_isolation_summary=step_isolation_summary,
            allure_art_id=allure_art_id,
            allure_meta=allure_meta,
        )
        db.commit()
        return allure_art_id
