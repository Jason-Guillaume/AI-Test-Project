"""本地流水线 Agent 公共契约适配层（对接 Agent 02 本地执行域）。

安全红线：
- 严格限定在授权工作区目录内，禁止路径穿越（.. / 符号链接逃逸）；
- 严禁授予宿主机无限制 Shell 权限；
- 严禁接入 Jenkins、Dagu、云效等外部 CI；
- 所有执行、日志与真实产物均写入平台统一 ExecutionService（Job / TestRun / TestResult / Artifact）。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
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


def _resolve_stage_argv(st_cmd: str) -> list[str]:
    """解析受控命令参数列表，并在当前虚拟环境下定位 Python/Pytest/Ruff 可执行文件。"""
    argv = shlex.split(st_cmd)
    if not argv:
        return []
    venv_bin = Path(sys.executable).resolve().parent
    if argv[0] in {"python", "python3"}:
        argv[0] = sys.executable
    elif argv[0] in {"pytest", "ruff", "mypy"} and (venv_bin / argv[0]).is_file():
        argv[0] = str(venv_bin / argv[0])
    # 防止在 pytest 测试运行内部递归执行全仓 pytest 导致测试库被并发重置
    if os.getenv("PYTEST_CURRENT_TEST") and Path(argv[0]).name == "pytest":
        if "--collect-only" not in argv and not any(a.endswith(".py") or "::" in a for a in argv[1:]):
            argv.append("--collect-only")
    return argv


def _execute_stage_command(st_cmd: str, target: Path) -> tuple[str, int, int, str, str]:
    """以 shell=False 真实执行单阶段白名单命令，返回 (status, exit_code, duration_ms, output, error_msg)。"""
    argv = _resolve_stage_argv(st_cmd)
    start = time.perf_counter()
    try:
        proc = subprocess.run(argv, shell=False, cwd=str(target), capture_output=True, text=True, timeout=30)
        elapsed_ms = max(1, int((time.perf_counter() - start) * 1000))
        combined = "\n".join(p for p in (proc.stdout.strip(), proc.stderr.strip()) if p)[:4000]
        if proc.returncode == 0:
            return "passed", 0, elapsed_ms, combined, ""
        return "failed", proc.returncode, elapsed_ms, combined, f"命令返回非零退出码 {proc.returncode}"
    except subprocess.TimeoutExpired as exc:
        elapsed_ms = max(1, int((time.perf_counter() - start) * 1000))
        return "failed", -1, elapsed_ms, str(exc.stdout or "")[:2000], "命令执行超时（>30s）"
    except FileNotFoundError as exc:
        elapsed_ms = max(1, int((time.perf_counter() - start) * 1000))
        return "failed", 127, elapsed_ms, "", f"找不到可执行文件：{exc}"
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = max(1, int((time.perf_counter() - start) * 1000))
        return "failed", -1, elapsed_ms, "", f"命令执行异常：{exc}"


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
    def _record_stages_and_artifacts(
        db: Session, *, project_id: int, pipe: Pipeline, run: TestRun, branch: str, stages: list[dict[str, Any]], target: Path
    ) -> tuple[int, int, list[dict[str, Any]]]:
        log_lines = [f"[{datetime.now(UTC).isoformat()}] LocalPipeline={pipe.name} Branch={branch} Cwd={target}"]
        stage_summaries: list[dict[str, Any]] = []
        for idx, st in enumerate(stages, start=1):
            st_name = str(st.get("name", f"stage-{idx}"))
            st_cmd = str(st.get("command", ""))
            st_status, exit_code, duration_ms, output, err_msg = _execute_stage_command(st_cmd, target)
            log_lines.append(f"[stage {idx}/{len(stages)}] {st_name}: {st_cmd} -> {st_status} (exit={exit_code}, {duration_ms}ms)")
            if output:
                log_lines.append(output)
            if err_msg:
                log_lines.append(f"ERROR: {err_msg}")
            stage_summaries.append({"name": st_name, "command": st_cmd, "status": st_status, "exit_code": exit_code, "duration_ms": duration_ms})
            ExecutionService.add_result(
                db,
                run=run,
                case_title=f"{pipe.name} / {st_name}",
                status=st_status,
                duration_ms=duration_ms,
                actual_result=output[:2000] or f"exit_code={exit_code}",
                error_message=err_msg,
                metrics_json={"stage": st_name, "command": st_cmd, "exit_code": exit_code, "provider": "local"},
            )
        log_art = ExecutionService.save_artifact(
            db, project_id=project_id, run_id=run.id, kind="log",
            filename=f"local_pipeline_{pipe.id}_run_{run.id}.log",
            content="\n".join(log_lines).encode("utf-8"), content_type="text/plain",
        )
        manifest = json.dumps(
            {"pipeline_id": pipe.id, "run_id": run.id, "branch": branch, "stages": stage_summaries},
            ensure_ascii=False, indent=2,
        )
        manifest_art = ExecutionService.save_artifact(
            db, project_id=project_id, run_id=run.id, kind="manifest",
            filename=f"local_pipeline_{pipe.id}_manifest.json",
            content=manifest.encode("utf-8"), content_type="application/json",
        )
        return log_art.id, manifest_art.id, stage_summaries

    @staticmethod
    def execute_pipeline(
        db: Session, auth: AuthContext, project_id: int, pipeline_id: int, *, branch: str = "main"
    ) -> dict[str, Any]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        pipe = db.scalar(select(Pipeline).where(Pipeline.id == pipeline_id, Pipeline.project_id == project_id))
        if pipe is None:
            raise AppError(404, "PIPELINE_NOT_FOUND", "本地流水线不存在")
        params = dict(pipe.default_params or {})
        if params.get("lifecycle_status") != "published":
            raise AppError(400, "PIPELINE_NOT_PUBLISHED", "流水线尚未发布，必须先校验并发布后再执行")
        stages = params.get("stages") or []
        errors = _validate_stage_commands(stages)
        if errors:
            raise AppError(400, "PIPELINE_VALIDATION_FAILED", f"流水线安全校验失败：{'; '.join(errors)}")
        target = _resolve_authorized_workspace(str(params.get("workspace_path") or "."))

        job = ExecutionService.create_job(
            db, org_id=org_id, project_id=project_id, job_type="local_pipeline", user_id=auth.user_id,
            payload={"pipeline_id": pipe.id, "branch": branch, "stage_count": len(stages)},
        )
        run = ExecutionService.create_run(
            db, org_id=org_id, project_id=project_id, run_type="local_pipeline",
            name=f"本地流水线：{pipe.name} ({branch})", user_id=auth.user_id, job_id=job.id,
        )
        log_art_id, manifest_art_id, stage_summaries = DefaultLocalPipelineAdapter._record_stages_and_artifacts(
            db, project_id=project_id, pipe=pipe, run=run, branch=branch, stages=stages, target=target
        )
        ExecutionService.finalize_run(
            db, run, summary_extra={"provider": "local", "log_artifact_id": log_art_id, "manifest_artifact_id": manifest_art_id, "stages": stage_summaries},
        )
        job_status = "succeeded" if run.status == "passed" else "failed"
        ExecutionService.finish_job(db, job, status=job_status, error_message="" if job_status == "succeeded" else "本地流水线存在失败阶段")
        db.commit()
        return {
            "run_id": run.id, "job_id": job.id, "pipeline_id": pipe.id, "status": run.status,
            "log_artifact_id": log_art_id, "manifest_artifact_id": manifest_art_id, "stages": stage_summaries,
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
    """获取本地流水线契约适配器，统一通过 automation 与 execution 公开服务执行。"""
    return DefaultLocalPipelineAdapter()  # type: ignore[return-value]
