"""流水线执行结果、日志、构建产物、真实 Allure 2 报告版本发布与飞书卡片通知归档模块。"""
from __future__ import annotations

import logging
import mimetypes
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.storage import resolve_allure_bundle_dir
from app.modules.automation.allure_publisher import (
    PublishedAllurePackage,
    build_canonical_summary,
    generate_and_package_allure,
)
from app.modules.automation.executor_snapshot import check_claim
from app.modules.automation.models import Pipeline, PipelineRun, PipelineStepRun
from app.modules.automation.pipeline_delivery import (
    deliver_pipeline_run_notification,
    ensure_run_public_share,
    find_prior_allure_history_dir,
)
from app.modules.automation.reporters import ParsedTestCaseResult, write_combined_log_file
from app.modules.automation.runner import collect_workspace_artifacts
from app.modules.automation.schedule_dispatcher import resolve_test_run_override_status
from app.modules.execution.engine_context import ExecutionContext
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import TestRun
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import AllureReportVersion, Report
from app.modules.test_management.services.automation_ingest_service import record_attempts
from app.modules.test_management.services.automation_result_parser import (
    ParsedAttempt,
    attempt_from_allure,
    attempt_from_junit,
)
from app.modules.test_management.services.result_reconciler import reconcile_attempts

logger = logging.getLogger(__name__)


def _save_combined_log(
    db: Session, *, project_id: int, test_run_id: int, pipeline_run_id: int, step_log_paths: list[tuple[str, str]]
) -> int:
    rel_path, size_bytes, digest = write_combined_log_file(project_id, pipeline_run_id, step_log_paths)
    art = ExecutionService.register_existing_artifact(
        db, project_id=project_id, run_id=test_run_id, kind="log", name=f"pipeline_run_{pipeline_run_id}.log",
        storage_path=rel_path, size_bytes=size_bytes, sha256=digest, content_type="text/plain; charset=utf-8",
    )
    return art.id


def _to_attempt(tc: ParsedTestCaseResult, index: int) -> ParsedAttempt | None:
    metrics = tc.metrics_json or {}
    step_key = str(metrics.get("step_key") or "")
    shard_id = str(metrics.get("shard_id") or "")
    source_file = str(metrics.get("source_file") or "")
    if isinstance(metrics.get("allure_identity"), dict):
        return attempt_from_allure(
            metrics["allure_identity"], f"allure#{index}",
            step_key=step_key, shard_id=shard_id, source_file=source_file,
        )
    ident = metrics.get("junit_identity")
    if isinstance(ident, dict):
        return attempt_from_junit(
            classname=str(ident.get("classname") or ""),
            name=str(ident.get("name") or tc.case_title),
            status=tc.status,
            duration_ms=tc.duration_ms,
            message=tc.error_message,
            file=str(ident.get("file") or ""),
            order=int(ident.get("order") or index),
            case_keys=[k for k in ident.get("case_keys") or [] if k],
            step_key=str(ident.get("step_key") or step_key),
            shard_id=str(ident.get("shard_id") or shard_id),
            source_file=str(ident.get("source_file") or source_file),
            properties=ident.get("properties") if isinstance(ident.get("properties"), dict) else None,
        )
    return None


def _resolve_pipeline_source_identity(pipe: Pipeline | None, pipeline_id: int | None) -> tuple[str, int | None, int | None]:
    """C5 稳定来源身份：优先使用仓库 ID，其次本地项目 ID，避免同仓多流水线资产分裂，绝不拼接明文凭据或原始 URL。"""
    if pipe is not None:
        if pipe.repository_id is not None:
            return f"repo:{pipe.repository_id}", pipe.repository_id, pipe.local_project_id
        if pipe.local_project_id is not None:
            return f"local_project:{pipe.local_project_id}", None, pipe.local_project_id
        return f"pipeline:{pipe.id}", None, None
    return f"pipeline:{pipeline_id or 0}", None, None


def _persist_test_results(
    db: Session,
    *,
    t_run: TestRun,
    pipeline_run_id: int,
    parsed_cases: list[ParsedTestCaseResult],
    pipe: Pipeline | None = None,
    pipeline_id: int | None = None,
    git_sha: str = "",
    branch: str = "",
) -> dict[str, Any]:
    attempts = [_to_attempt(tc, i) for i, tc in enumerate(parsed_cases)]
    if parsed_cases and all(a is not None for a in attempts):
        reconciled = reconcile_attempts([a for a in attempts if a is not None])
        source_key, repo_id, lp_id = _resolve_pipeline_source_identity(pipe, pipeline_id)
        record_attempts(
            db, run=t_run, project_id=t_run.project_id, source_key=source_key,
            attempts=reconciled.attempts, git_sha=git_sha, branch=branch,
            source_repo_id=repo_id, source_local_project_id=lp_id,
        )
        return reconciled.to_summary()
    if parsed_cases:
        for tc in parsed_cases:
            ExecutionService.add_result(
                db, run=t_run, case_title=tc.case_title, status=tc.status, duration_ms=tc.duration_ms,
                actual_result=tc.actual_result, error_message=tc.error_message, metrics_json=tc.metrics_json or {},
            )
        return {"logical_count": len(parsed_cases), "attempt_count": len(parsed_cases)}
    step_rows = db.scalars(
        select(PipelineStepRun).where(PipelineStepRun.pipeline_run_id == pipeline_run_id).order_by(PipelineStepRun.id.asc())
    ).all()
    for srow in step_rows:
        mapped = "passed" if srow.status == "succeeded" else "skipped" if srow.status == "skipped" else "failed"
        env = build_evidence_envelope(
            project_id=t_run.project_id, run_id=t_run.id, asset_type="pipeline", asset_id=pipeline_id,
            coverage_role="partial", environment_id=t_run.environment_id,
            test_identity=f"pipeline:{pipeline_id or 0}:step:{srow.step_key}",
            provenance="pipeline", evidence_scope="infrastructure_pipeline",
        )
        ExecutionService.add_result(
            db, run=t_run, case_title=f"步骤: {srow.name} ({srow.step_key})", status=mapped,
            duration_ms=srow.duration_ms, error_message=srow.error_message,
            metrics_json=attach_evidence_envelope({"exit_code": srow.exit_code, "step_status": srow.status}, env),
        )
    return {"logical_count": 0, "attempt_count": 0, "infrastructure_steps": len(step_rows)}


def _archive_workspace_artifacts(
    db: Session, *, project_id: int, test_run_id: int, run_dir: Path, artifact_globs: list[str]
) -> list[int]:
    ids: list[int] = []
    for fpath in collect_workspace_artifacts(run_dir, artifact_globs):
        ctype = mimetypes.guess_type(fpath.name)[0] or "application/octet-stream"
        art = ExecutionService.save_artifact(
            db, project_id=project_id, run_id=test_run_id, kind="attachment",
            filename=fpath.name, content=fpath.read_bytes(), content_type=ctype,
        )
        ids.append(art.id)
    return ids


def _generate_allure_package(
    db: Session, *, p_run: PipelineRun, project_id: int, test_run_id: int, allure_results_dirs: list[Path]
) -> tuple[PublishedAllurePackage | None, str, str]:
    """尝试聚合全部结果目录并调用真实 Allure 2 CLI，失败时如实记录错误不阻断归档。"""
    non_empty = [d for d in allure_results_dirs if d.exists() and list(d.glob("*-result.json"))]
    if not non_empty:
        return None, "skipped", ""
    prior_rel = find_prior_allure_history_dir(
        db, project_id=project_id, pipeline_id=p_run.pipeline_id, environment_id=p_run.environment_id
    )
    prior_history_dir: Path | None = None
    if prior_rel:
        try:
            prior_base, _ = resolve_allure_bundle_dir(prior_rel)
            if (prior_base / "history").is_dir():
                prior_history_dir = prior_base / "history"
        except ValueError:
            prior_history_dir = None
    try:
        pkg = generate_and_package_allure(
            results_dirs=non_empty, project_id=project_id, run_id=test_run_id, prior_history_dir=prior_history_dir
        )
        return pkg, "published", ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("流水线运行 #%s 生成 Allure 报告失败：%s", p_run.id, type(exc).__name__)
        return None, "failed", f"报告生成失败：{type(exc).__name__}"


def _register_allure_version(
    db: Session, *, pkg: PublishedAllurePackage, p_run: PipelineRun, report: Report,
    project_id: int, test_run_id: int, triggered_by: int | None, canonical_summary: dict[str, Any],
) -> tuple[int, int]:
    """注册原始 Results ZIP、完整静态报告 ZIP 与不可变 AllureReportVersion。"""
    results_art = ExecutionService.save_artifact(
        db, project_id=project_id, run_id=test_run_id, kind="allure_results",
        filename=f"allure_results_run_{test_run_id}.zip", content=pkg.results_zip_bytes, content_type="application/zip",
    )
    bundle_art = ExecutionService.save_artifact(
        db, project_id=project_id, run_id=test_run_id, kind="allure",
        filename=f"allure_report_run_{test_run_id}.zip", content=pkg.bundle_zip_bytes, content_type="application/zip",
    )
    current_max = db.scalar(select(func.max(AllureReportVersion.version_no)).where(AllureReportVersion.project_id == project_id)) or 0
    version = AllureReportVersion(
        project_id=project_id, report_id=report.id, run_id=test_run_id, pipeline_id=p_run.pipeline_id,
        environment_id=p_run.environment_id, version_no=int(current_max) + 1, source_type="allure_static_bundle",
        results_artifact_id=results_art.id, bundle_artifact_id=bundle_art.id, extracted_rel_dir=pkg.report_dir_rel_path,
        entry_file="index.html",
        summary_json={**pkg.widgets_summary, "file_count": pkg.file_count, "allure_cli_version": pkg.allure_version},
        canonical_summary_json=canonical_summary, size_bytes=bundle_art.size_bytes, created_by=triggered_by,
    )
    db.add(version)
    db.flush()
    report.allure_artifact_id = bundle_art.id
    return bundle_art.id, version.id


def _finalize_run_and_publish_report(
    db: Session,
    *,
    project_id: int,
    pipeline_run_id: int,
    test_run_id: int,
    triggered_by: int | None,
    pipe: Pipeline | None,
    p_run: PipelineRun,
    t_run: TestRun,
    pkg: PublishedAllurePackage | None,
    allure_status: str,
    allure_error: str,
    canonical_summary: dict[str, Any],
    final_status: str,
    first_error: str,
    total_duration_ms: int,
    combined_log_id: int,
    collected_ids: list[int],
    step_statuses: dict[str, str],
    step_isolation_summary: dict[str, dict[str, str]],
) -> int | None:
    allure_meta: dict[str, Any] = {
        "allure_report_status": allure_status,
        "allure_report_error": allure_error,
        "canonical_summary": canonical_summary,
        "resolved_commit_sha": p_run.resolved_commit_sha,
        "branch": p_run.branch,
    }
    if pkg is not None:
        allure_meta.update(
            {
                "allure_report_dir": pkg.report_dir_rel_path,
                "allure_file_count": pkg.file_count,
                "allure_cli_version": pkg.allure_version,
            }
        )
    run_status = resolve_test_run_override_status(final_status)
    ExecutionService.finalize_run(
        db, t_run, override_status=run_status, override_duration_ms=total_duration_ms,
        summary_extra={
            "pipeline_run_id": pipeline_run_id, "log_artifact_id": combined_log_id,
            "collected_artifact_ids": collected_ids, "step_statuses": step_statuses,
            "step_isolation": step_isolation_summary, **allure_meta,
        },
    )
    report = Report(
        project_id=project_id, run_id=test_run_id, report_type="pipeline",
        title=f"本地流水线报告：{t_run.name}", summary_json=t_run.summary_json, created_by=triggered_by,
    )
    db.add(report)
    db.flush()

    allure_art_id: int | None = None
    allure_version_id: int | None = None
    if pkg is not None:
        allure_art_id, allure_version_id = _register_allure_version(
            db, pkg=pkg, p_run=p_run, report=report, project_id=project_id,
            test_run_id=test_run_id, triggered_by=triggered_by, canonical_summary=canonical_summary,
        )
        if pipe is not None:
            ensure_run_public_share(db, pipe=pipe, p_run=p_run, report=report)

    p_run.allure_artifact_id = allure_art_id
    p_run.allure_version_id = allure_version_id
    p_run.allure_report_status = allure_status
    p_run.allure_report_error = allure_error
    p_run.canonical_summary_json = canonical_summary
    p_run.report_id = report.id
    p_run.status = final_status
    p_run.duration_ms = total_duration_ms
    p_run.error_message = first_error
    p_run.finished_at = datetime.now(UTC)
    if allure_art_id is not None:
        t_run.summary_json = {**(t_run.summary_json or {}), "allure_artifact_id": allure_art_id, "allure_version_id": allure_version_id}
        report.summary_json = t_run.summary_json
    return allure_art_id


def _lock_settlement(db: Session, ctx: ExecutionContext, p_run: PipelineRun, t_run: TestRun) -> None:
    check_claim(db, ctx)
    db.refresh(p_run, with_for_update=True)
    db.refresh(t_run, with_for_update=True)
    if p_run.status != "running" or t_run.finished_at or p_run.report_id:
        raise RuntimeError("流水线已结算")


def archive_pipeline_execution(
    *,
    ctx: ExecutionContext,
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
    """汇总并落库流水线总日志、测试结果、构建产物、Allure 报告版本与飞书卡片投递。"""
    with SessionLocal() as db:
        check_claim(db, ctx)
        p_run = db.get(PipelineRun, pipeline_run_id)
        t_run = db.get(TestRun, test_run_id)
        if (not p_run or not t_run or p_run.test_run_id != test_run_id or p_run.job_id != ctx.job_id
                or t_run.job_id != ctx.job_id or p_run.project_id != project_id or t_run.project_id != project_id
                or t_run.finished_at or p_run.status != "running" or p_run.report_id):
            raise RuntimeError("流水线结算记录已变更")
        pipe = db.get(Pipeline, p_run.pipeline_id)

        combined_log_id = _save_combined_log(
            db, project_id=project_id, test_run_id=test_run_id,
            pipeline_run_id=pipeline_run_id, step_log_paths=step_log_paths,
        )
        reconciliation_summary: dict[str, Any] = {}
        asset_sync_error = ""
        try:
            with db.begin_nested():
                reconciliation_summary = _persist_test_results(
                    db, t_run=t_run, pipeline_run_id=pipeline_run_id, parsed_cases=parsed_cases,
                    pipe=pipe, pipeline_id=p_run.pipeline_id,
                    git_sha=p_run.resolved_commit_sha or p_run.requested_commit_sha, branch=p_run.branch,
                )
        except Exception as exc:  # noqa: BLE001
            # 资产同步失败不得阻断 Allure 报告发布与飞书通知，错误独立持久化便于重试
            asset_sync_error = type(exc).__name__
            logger.warning("流水线运行 #%s 自动化资产同步异常（已隔离）：%s", p_run.id, type(exc).__name__)
        collected_ids = _archive_workspace_artifacts(
            db, project_id=project_id, test_run_id=test_run_id, run_dir=run_dir, artifact_globs=artifact_globs
        )
        pkg, allure_status, allure_error = _generate_allure_package(
            db, p_run=p_run, project_id=project_id, test_run_id=test_run_id, allure_results_dirs=allure_results_dirs
        )
        canonical_summary = build_canonical_summary(
            widgets_summary=pkg.widgets_summary if pkg else None,
            parsed_cases=parsed_cases,
            raw_attempt_count=reconciliation_summary.get("attempt_count") or (pkg.raw_result_file_count if pkg else len(parsed_cases)),
            pipeline_status=final_status,
        )
        canonical_summary["reconciliation"] = reconciliation_summary
        if asset_sync_error:
            canonical_summary["asset_sync_error"] = asset_sync_error
        _lock_settlement(db, ctx, p_run, t_run)
        p_run.log_artifact_id = combined_log_id
        allure_art_id = _finalize_run_and_publish_report(
            db, project_id=project_id, pipeline_run_id=pipeline_run_id, test_run_id=test_run_id,
            triggered_by=triggered_by, pipe=pipe, p_run=p_run, t_run=t_run, pkg=pkg,
            allure_status=allure_status, allure_error=allure_error, canonical_summary=canonical_summary,
            final_status=final_status, first_error=first_error, total_duration_ms=total_duration_ms,
            combined_log_id=combined_log_id, collected_ids=collected_ids,
            step_statuses=step_statuses, step_isolation_summary=step_isolation_summary,
        )
        db.commit()

        if pipe is not None:
            try:
                deliver_pipeline_run_notification(db, pipe=pipe, p_run=p_run)
            except Exception as exc:  # noqa: BLE001
                logger.warning("流水线 #%s 通知投递异常（已隔离）：%s", p_run.id, type(exc).__name__)
        return allure_art_id
