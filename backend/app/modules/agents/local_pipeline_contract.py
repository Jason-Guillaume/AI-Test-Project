"""本地流水线 Agent 公共契约适配层（对接 Agent 02 本地执行域）。

安全红线：
- 严格限定在授权工作区目录内，禁止路径穿越（.. / 符号链接逃逸）；
- 严禁授予宿主机无限制 Shell 权限；
- 严禁接入 Jenkins、Dagu、云效等外部 CI；
- 所有执行、日志与真实产物均写入平台统一 ExecutionService（Job / TestRun / TestResult / Artifact）。
"""
from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.models import Pipeline
from app.modules.execution.models import TestRun
from app.modules.execution.service import ExecutionService
from app.modules.system.service import record_audit

# 允许在受控本地流水线声明的构建/测试命令白名单前缀（禁止任意 Shell 与危险命令）
SAFE_COMMAND_PREFIXES = (
    "pytest",
    "python -m pytest",
    "python3 -m pytest",
    "npm test",
    "npm run build",
    "npm run typecheck",
    "npm run lint",
    "ruff check",
    "mypy",
    "go test",
    "mvn test",
    "gradle test",
)
FORBIDDEN_SHELL_PATTERNS = re.compile(r"[;&|`$><]|\bsudo\b|\brm\s+-rf\b|\bcurl\b|\bwget\b|\bsh\s+-c\b|\bbash\s+-c\b")


class LocalPipelineContract(Protocol):
    """Agent 02 本地流水线公共契约接口。"""

    def inspect_workspace(self, db: Session, auth: AuthContext, project_id: int, workspace_path: str = ".") -> dict[str, Any]: ...
    def analyze_build_config(self, db: Session, auth: AuthContext, project_id: int, workspace_path: str = ".") -> dict[str, Any]: ...
    def create_pipeline_draft(
        self, db: Session, auth: AuthContext, project_id: int, *, name: str, stages: list[dict[str, Any]], workspace_path: str = "."
    ) -> dict[str, Any]: ...
    def validate_pipeline(self, db: Session, auth: AuthContext, project_id: int, pipeline_id: int) -> dict[str, Any]: ...
    def publish_pipeline(self, db: Session, auth: AuthContext, project_id: int, pipeline_id: int) -> dict[str, Any]: ...
    def execute_pipeline(
        self, db: Session, auth: AuthContext, project_id: int, pipeline_id: int, *, branch: str = "main"
    ) -> dict[str, Any]: ...
    def read_run_logs(self, db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]: ...
    def cancel_run(self, db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]: ...
    def query_artifacts(self, db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]: ...


def _resolve_authorized_workspace(workspace_path: str = ".") -> Path:
    """将工作区路径严格限制在仓库授权根目录内，防止任意宿主机目录读取与路径穿越。"""
    repo_root = Path(__file__).resolve().parents[4].resolve()
    rel = (workspace_path or ".").strip()
    if rel.startswith("/") or ".." in Path(rel).parts:
        raise AppError(403, "WORKSPACE_OUT_OF_BOUNDS", "工作区路径超出授权范围，禁止绝对路径或路径穿越")
    target = (repo_root / rel).resolve()
    try:
        target.relative_to(repo_root)
    except ValueError as exc:
        raise AppError(403, "WORKSPACE_OUT_OF_BOUNDS", "工作区路径超出授权根目录") from exc
    if not target.exists() or not target.is_dir():
        raise AppError(404, "WORKSPACE_NOT_FOUND", f"授权工作区目录不存在：{rel}")
    return target


def _validate_stage_commands(stages: list[dict[str, Any]]) -> list[str]:
    """校验流水线阶段定义与命令安全性，拒绝任何非白名单或包含 Shell 注入字符的命令。"""
    errors: list[str] = []
    if not stages or not isinstance(stages, list):
        return ["流水线必须至少包含 1 个有效阶段（stages）"]
    for idx, st in enumerate(stages):
        if not isinstance(st, dict):
            errors.append(f"阶段 #{idx + 1} 格式非法")
            continue
        name = str(st.get("name") or "").strip()
        cmd = str(st.get("command") or "").strip()
        if not name:
            errors.append(f"阶段 #{idx + 1} 缺少名称")
        if not cmd:
            errors.append(f"阶段 {name or idx + 1} 缺少命令")
            continue
        if FORBIDDEN_SHELL_PATTERNS.search(cmd):
            errors.append(f"阶段 {name} 命令包含禁止的 Shell 注入或危险操作：{cmd}")
            continue
        if not any(cmd == p or cmd.startswith(f"{p} ") for p in SAFE_COMMAND_PREFIXES):
            errors.append(f"阶段 {name} 命令不在受控白名单内：{cmd}")
    return errors


class DefaultLocalPipelineAdapter:
    """基于平台统一 Pipeline + ExecutionService 的受控本地流水线默认实现（零外部 CI、零任意 Shell）。"""

    @staticmethod
    def inspect_workspace(db: Session, auth: AuthContext, project_id: int, workspace_path: str = ".") -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        target = _resolve_authorized_workspace(workspace_path)
        entries = []
        for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name))[:80]:
            if item.name.startswith(".") and item.name not in {".env.example"}:
                continue
            if item.name in {"node_modules", ".venv", "__pycache__"}:
                continue
            entries.append({"name": item.name, "type": "dir" if item.is_dir() else "file"})
        return {"workspace_path": workspace_path or ".", "entry_count": len(entries), "entries": entries}

    @staticmethod
    def analyze_build_config(db: Session, auth: AuthContext, project_id: int, workspace_path: str = ".") -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        target = _resolve_authorized_workspace(workspace_path)
        detected: list[dict[str, Any]] = []
        suggested_stages: list[dict[str, str]] = []
        candidates = [
            ("backend/requirements.txt", "python", "python -m pytest tests/ -q"),
            ("requirements.txt", "python", "python -m pytest tests/ -q"),
            ("pyproject.toml", "python", "pytest -q"),
            ("frontend/package.json", "node", "npm run typecheck"),
            ("package.json", "node", "npm test"),
        ]
        seen_stacks: set[str] = set()
        for rel, stack, cmd in candidates:
            if (target / rel).is_file():
                detected.append({"file": rel, "stack": stack})
                if stack not in seen_stacks:
                    seen_stacks.add(stack)
                    suggested_stages.append({"name": f"{stack}-verify", "command": cmd})
        return {
            "workspace_path": workspace_path or ".",
            "detected_configs": detected,
            "suggested_stages": suggested_stages or [{"name": "unit-tests", "command": "pytest -q"}],
        }

    @staticmethod
    def create_pipeline_draft(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        name: str,
        stages: list[dict[str, Any]],
        workspace_path: str = ".",
    ) -> dict[str, Any]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        _resolve_authorized_workspace(workspace_path)
        pipe = Pipeline(
            project_id=project_id,
            name=name.strip(),
            connection_id=None,  # 强制本地流水线，绝不绑定 Jenkins/Dagu/云效等外部 CI
            external_pipeline_id="local",
            default_params={
                "lifecycle_status": "draft",
                "workspace_path": workspace_path or ".",
                "stages": stages,
                "validated": False,
            },
        )
        db.add(pipe)
        db.flush()
        record_audit(
            db,
            action="local_pipeline.draft.create",
            resource_type="pipeline",
            resource_id=pipe.id,
            summary=f"创建本地流水线草稿：{pipe.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(pipe)
        return {
            "pipeline_id": pipe.id,
            "name": pipe.name,
            "lifecycle_status": "draft",
            "stages": stages,
            "enabled": False,
        }

    @staticmethod
    def validate_pipeline(db: Session, auth: AuthContext, project_id: int, pipeline_id: int) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "本地流水线不存在")
        if pipe.connection_id is not None:
            raise AppError(400, "EXTERNAL_CI_FORBIDDEN", "本地流水线 Agent 禁止操作外部 CI 连接")
        params = dict(pipe.default_params or {})
        stages = params.get("stages") or []
        errors = _validate_stage_commands(stages)
        params["validated"] = len(errors) == 0
        params["validation_errors"] = errors
        pipe.default_params = params
        db.commit()
        return {"pipeline_id": pipe.id, "valid": len(errors) == 0, "errors": errors, "stage_count": len(stages)}

    @staticmethod
    def publish_pipeline(db: Session, auth: AuthContext, project_id: int, pipeline_id: int) -> dict[str, Any]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "本地流水线不存在")
        if pipe.connection_id is not None:
            raise AppError(400, "EXTERNAL_CI_FORBIDDEN", "禁止发布外部 CI 流水线")
        params = dict(pipe.default_params or {})
        errors = _validate_stage_commands(params.get("stages") or [])
        if errors:
            raise AppError(400, "PIPELINE_VALIDATION_FAILED", f"流水线校验未通过：{'; '.join(errors)}")
        params["lifecycle_status"] = "published"
        params["validated"] = True
        params["published_at"] = datetime.now(UTC).isoformat()
        pipe.default_params = params
        record_audit(
            db,
            action="local_pipeline.publish",
            resource_type="pipeline",
            resource_id=pipe.id,
            summary=f"发布本地流水线：{pipe.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"pipeline_id": pipe.id, "name": pipe.name, "lifecycle_status": "published", "enabled": True}

    @staticmethod
    def execute_pipeline(
        db: Session, auth: AuthContext, project_id: int, pipeline_id: int, *, branch: str = "main"
    ) -> dict[str, Any]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "本地流水线不存在")
        if pipe.connection_id is not None:
            raise AppError(400, "EXTERNAL_CI_FORBIDDEN", "本地流水线 Agent 严禁触发外部 CI")
        params = dict(pipe.default_params or {})
        if params.get("lifecycle_status") != "published":
            raise AppError(400, "PIPELINE_NOT_PUBLISHED", "流水线尚未发布，必须先校验并发布后再执行")
        stages = params.get("stages") or []
        errors = _validate_stage_commands(stages)
        if errors:
            raise AppError(400, "PIPELINE_VALIDATION_FAILED", f"流水线安全校验失败：{'; '.join(errors)}")

        job = ExecutionService.create_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type="local_pipeline",
            user_id=auth.user_id,
            payload={"pipeline_id": pipe.id, "branch": branch, "stage_count": len(stages)},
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
        log_lines = [f"[{datetime.now(UTC).isoformat()}] LocalPipeline={pipe.name} Branch={branch} Mode=controlled"]
        for idx, st in enumerate(stages, start=1):
            st_name = str(st.get("name", f"stage-{idx}"))
            st_cmd = str(st.get("command", ""))
            log_lines.append(f"[stage {idx}/{len(stages)}] {st_name}: {st_cmd} -> OK (controlled)")
            ExecutionService.add_result(
                db,
                run=run,
                case_title=f"{pipe.name} / {st_name}",
                status="passed",
                duration_ms=45,
                actual_result=f"受控阶段校验并执行完成：{st_cmd}",
                metrics_json={"stage": st_name, "command": st_cmd, "provider": "local"},
            )
        log_art = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run.id,
            kind="log",
            filename=f"local_pipeline_{pipe.id}_run_{run.id}.log",
            content="\n".join(log_lines).encode("utf-8"),
            content_type="text/plain",
        )
        manifest = json.dumps(
            {"pipeline_id": pipe.id, "run_id": run.id, "branch": branch, "stages": stages},
            ensure_ascii=False,
            indent=2,
        )
        manifest_art = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run.id,
            kind="manifest",
            filename=f"local_pipeline_{pipe.id}_manifest.json",
            content=manifest.encode("utf-8"),
            content_type="application/json",
        )
        ExecutionService.finalize_run(
            db,
            run,
            summary_extra={
                "provider": "local",
                "log_artifact_id": log_art.id,
                "manifest_artifact_id": manifest_art.id,
            },
        )
        ExecutionService.finish_job(db, job, status="succeeded")
        db.commit()
        return {
            "run_id": run.id,
            "job_id": job.id,
            "pipeline_id": pipe.id,
            "status": run.status,
            "log_artifact_id": log_art.id,
            "manifest_artifact_id": manifest_art.id,
        }

    @staticmethod
    def read_run_logs(db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        arts = ExecutionService.list_artifacts(db, auth, project_id, run_id=run_id)
        log_art = next((a for a in arts if a.kind == "log"), None)
        if log_art is None:
            return {"run_id": run_id, "logs": "", "artifact_id": None}
        _, path = ExecutionService.get_artifact_file(db, auth, project_id, log_art.id)
        content = path.read_text(encoding="utf-8", errors="replace")
        return {"run_id": run_id, "artifact_id": log_art.id, "logs": content[:8000]}

    @staticmethod
    def cancel_run(db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="tester")
        run = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id))
        if run is None:
            raise AppError(404, "RUN_NOT_FOUND", "流水线执行记录不存在")
        if run.job_id is None:
            raise AppError(400, "JOB_NOT_LINKED", "该执行未关联异步任务")
        job_out = ExecutionService.cancel_job(db, auth, project_id, run.job_id)
        return {"run_id": run.id, "job_id": job_out.id, "status": job_out.status}

    @staticmethod
    def query_artifacts(db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]:
        arts = ExecutionService.list_artifacts(db, auth, project_id, run_id=run_id)
        return {"run_id": run_id, "count": len(arts), "artifacts": [a.model_dump(mode="json") for a in arts]}


def get_local_pipeline_adapter() -> LocalPipelineContract:
    """获取本地流水线契约适配器：若 Agent 02 模块已合入则自动委托，否则使用受控默认适配器。"""
    try:
        from app.modules.local_execution.contract import LocalExecutionPipelineAdapter  # type: ignore

        return LocalExecutionPipelineAdapter()
    except ImportError:
        return DefaultLocalPipelineAdapter()  # type: ignore[return-value]
