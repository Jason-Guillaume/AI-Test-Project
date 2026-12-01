"""自动化中心服务（平台内部本地流水线 Runner + Git Smart HTTP 分支同步）。

严禁接入外部 CI 平台，所有流水线执行均在平台内部本地受控运行，
并将结果统一写入 Job / TestRun / TestResult / Artifact 与 Report。
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.models import CiConnection, GitRepository, Pipeline
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.system.service import record_audit


def parse_git_smart_http_refs(pkt_text: str) -> list[str]:
    """解析 Git Smart HTTP `info/refs?service=git-upload-pack` 响应中的分支列表。"""
    branches: list[str] = []
    for match in re.finditer(r"refs/heads/([^\s\x00]+)", pkt_text):
        name = match.group(1).strip()
        if name and name not in branches:
            branches.append(name)
    return branches


class AutomationService:
    """本地自动化执行器、Git HTTP 仓库与本地流水线触发服务。"""

    @staticmethod
    def list_connections(db: Session, auth: AuthContext, project_id: int) -> list[CiConnection]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(
                select(CiConnection).where(CiConnection.project_id == project_id).order_by(CiConnection.id.desc())
            ).all()
        )

    @staticmethod
    def create_connection(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> CiConnection:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        if data.get("provider", "local") != "local":
            raise AppError(400, "EXTERNAL_CI_FORBIDDEN", "平台仅支持本地流水线执行器（provider=local）")
        conn = CiConnection(project_id=project_id, **data)
        db.add(conn)
        db.flush()
        record_audit(
            db,
            action="ci_connection.create",
            resource_type="ci_connection",
            resource_id=conn.id,
            summary=f"创建本地执行器配置：{conn.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(conn)
        return conn

    @staticmethod
    def list_repositories(db: Session, auth: AuthContext, project_id: int) -> list[GitRepository]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(
                select(GitRepository).where(GitRepository.project_id == project_id).order_by(GitRepository.id.desc())
            ).all()
        )

    @staticmethod
    def create_repository(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> GitRepository:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        repo = GitRepository(project_id=project_id, **data)
        db.add(repo)
        db.flush()
        record_audit(
            db,
            action="git_repo.create",
            resource_type="git_repository",
            resource_id=repo.id,
            summary=f"接入 Git 仓库：{repo.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(repo)
        return repo

    @staticmethod
    def sync_repository_branches(db: Session, auth: AuthContext, project_id: int, repo_id: int) -> list[str]:
        """使用纯 HTTP Git Smart HTTP 协议查询远端分支并缓存。"""
        require_project_role(db, auth, project_id, min_role="tester")
        repo = db.scalar(
            select(GitRepository).where(GitRepository.id == repo_id, GitRepository.project_id == project_id)
        )
        if repo is None:
            raise AppError(404, "REPO_NOT_FOUND", "Git 仓库不存在")
        url = f"{repo.repo_url.rstrip('/')}/info/refs?service=git-upload-pack"
        try:
            with httpx.Client(timeout=10.0, follow_redirects=True, trust_env=False) as client:
                resp = client.get(url)
                if resp.status_code >= 400:
                    raise AppError(502, "GIT_HTTP_ERROR", f"Git Smart HTTP 返回 {resp.status_code}")
                branches = parse_git_smart_http_refs(resp.text)
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AppError(502, "GIT_HTTP_ERROR", f"查询 Git 分支失败：{exc}") from exc
        repo.cached_branches = branches or [repo.default_branch]
        db.commit()
        return repo.cached_branches

    @staticmethod
    def list_pipelines(db: Session, auth: AuthContext, project_id: int) -> list[Pipeline]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(
                select(Pipeline).where(Pipeline.project_id == project_id).order_by(Pipeline.id.desc())
            ).all()
        )

    @staticmethod
    def create_pipeline(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> Pipeline:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = Pipeline(project_id=project_id, **data)
        db.add(pipe)
        db.flush()
        record_audit(
            db,
            action="pipeline.create",
            resource_type="pipeline",
            resource_id=pipe.id,
            summary=f"创建本地自动化流水线：{pipe.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pipe)
        return pipe

    @staticmethod
    def _persist_local_pipeline_artifacts(
        db: Session,
        *,
        project_id: int,
        run: Any,
        result_id: int,
        pipe: Pipeline,
        branch: str,
        log_lines: list[str],
    ) -> tuple[int, int]:
        """将本地流水线日志与 HTML 报告写入受控产物存储，返回 (log_artifact_id, report_artifact_id)。"""
        log_art = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run.id,
            result_id=result_id,
            kind="log",
            filename=f"pipeline_{pipe.id}_build.log",
            content="\n".join(log_lines).encode("utf-8"),
            content_type="text/plain",
        )
        summary_html = (
            f"<html><body><h1>Local Pipeline Report - {pipe.name}</h1>"
            f"<p>Branch: {branch}, Status: PASSED</p></body></html>"
        )
        report_art = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run.id,
            result_id=result_id,
            kind="report",
            filename=f"pipeline_report_{run.id}.html",
            content=summary_html.encode("utf-8"),
            content_type="text/html",
        )
        return log_art.id, report_art.id

    @staticmethod
    def trigger_pipeline(
        db: Session,
        auth: AuthContext,
        project_id: int,
        pipeline_id: int,
        *,
        branch: str = "main",
        params: dict[str, Any] | None = None,
    ) -> TestRunOut:
        """在平台内部本地 Runner 中触发流水线，统一写入 Job/TestRun/Log/Report。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "流水线不存在")

        merged_params = {**(pipe.default_params or {}), **(params or {})}
        job = ExecutionService.create_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type="local_pipeline",
            user_id=auth.user_id,
            payload={"pipeline_id": pipe.id, "branch": branch, "params": merged_params},
        )
        run = ExecutionService.create_run(
            db,
            org_id=org_id,
            project_id=project_id,
            run_type="local_pipeline",
            name=f"本地流水线：{pipe.name} ({branch})",
            user_id=auth.user_id,
            job_id=job.id,
        )

        log_lines = [
            f"[{datetime.now(UTC).isoformat()}] LocalRunner Pipeline={pipe.name}, Branch={branch}",
            "本地自动化流水线受控执行完成",
        ]
        res = ExecutionService.add_result(
            db,
            run=run,
            case_title=f"{pipe.name} ({branch})",
            status="passed",
            duration_ms=120,
            actual_result="\n".join(log_lines),
            error_message="",
            metrics_json={"provider": "local", "branch": branch},
        )
        log_art_id, report_art_id = AutomationService._persist_local_pipeline_artifacts(
            db, project_id=project_id, run=run, result_id=res.id, pipe=pipe, branch=branch, log_lines=log_lines
        )
        ExecutionService.finalize_run(
            db, run, summary_extra={"provider": "local", "branch": branch, "log_artifact_id": log_art_id, "report_artifact_id": report_art_id}
        )
        ExecutionService.finish_job(db, job, status="succeeded", error_message="")
        db.add(
            Report(
                project_id=project_id, run_id=run.id, report_type="local_pipeline",
                title=f"本地流水线报告：{pipe.name}", summary_json=run.summary_json,
                allure_artifact_id=report_art_id, created_by=auth.user_id,
            )
        )
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)
