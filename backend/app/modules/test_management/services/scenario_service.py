"""可编排业务场景管理与流程执行服务。

职责边界：
- 负责业务流程编排（多接口串联、步骤依赖校验、环境与参数引用、上下文变量提取与传递、
  前置条件、条件分支、数据准备、数据清理、全局业务断言、失败停止策略、版本快照）；
- 复用 api_testing 唯一受控 HTTP 执行内核与 ExecutionService 统一任务协议，
  不重复开发 HTTP 请求执行器、浏览器执行器或任务调度器。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.models import TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.recycle_bin.recycle_service import RecycleBinService as UnifiedRecycleBinService
from app.modules.system.service import record_audit
from app.modules.test_management.models import BusinessScenario, BusinessScenarioRevision
from app.modules.test_management.schemas.scenarios import (
    BusinessScenarioCreate,
    BusinessScenarioOut,
    BusinessScenarioRevisionOut,
    BusinessScenarioUpdate,
)
from app.modules.test_management.schemas.suites_plans import ExecuteRequest
from app.modules.test_management.services.common import build_scenario_snapshot
from app.modules.test_management.services.scenario_runner import ScenarioRunner


class ScenarioService:
    """业务场景 CRUD、版本快照与流程执行编排服务。"""

    @staticmethod
    def list_scenarios(db: Session, auth: AuthContext, project_id: int) -> list[BusinessScenarioOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(BusinessScenario)
            .where(BusinessScenario.project_id == project_id, BusinessScenario.deleted_at.is_(None))
            .order_by(BusinessScenario.id.desc())
        ).all()
        return [BusinessScenarioOut.model_validate(s) for s in rows]

    @staticmethod
    def get_scenario(db: Session, auth: AuthContext, project_id: int, scenario_id: int) -> BusinessScenarioOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        sc = db.scalar(
            select(BusinessScenario).where(
                BusinessScenario.id == scenario_id,
                BusinessScenario.project_id == project_id,
                BusinessScenario.deleted_at.is_(None),
            )
        )
        if sc is None:
            raise AppError(404, "SCENARIO_NOT_FOUND", "业务场景不存在")
        return BusinessScenarioOut.model_validate(sc)

    @staticmethod
    def create_scenario(
        db: Session, auth: AuthContext, project_id: int, body: BusinessScenarioCreate
    ) -> BusinessScenarioOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        sc = BusinessScenario(project_id=project_id, created_by=auth.user_id, **body.model_dump())
        sc.name = sc.name.strip()
        db.add(sc)
        db.flush()
        db.add(
            BusinessScenarioRevision(
                scenario_id=sc.id,
                version=1,
                snapshot=build_scenario_snapshot(sc),
                changed_by=auth.user_id,
                change_note="初始创建",
            )
        )
        record_audit(
            db,
            action="scenario.create",
            resource_type="business_scenario",
            resource_id=sc.id,
            summary=f"创建业务场景：{sc.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(sc)
        return BusinessScenarioOut.model_validate(sc)

    @staticmethod
    def update_scenario(
        db: Session, auth: AuthContext, project_id: int, scenario_id: int, body: BusinessScenarioUpdate
    ) -> BusinessScenarioOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        sc = db.scalar(
            select(BusinessScenario).where(
                BusinessScenario.id == scenario_id,
                BusinessScenario.project_id == project_id,
                BusinessScenario.deleted_at.is_(None),
            )
        )
        if sc is None:
            raise AppError(404, "SCENARIO_NOT_FOUND", "业务场景不存在")
        if body.expected_version is not None and sc.version != body.expected_version:
            raise AppError(
                409,
                "SCENARIO_VERSION_CONFLICT",
                f"业务场景版本冲突：当前最新版本为 v{sc.version}，请刷新核对后再保存",
            )
        data = body.model_dump(exclude_unset=True)
        data.pop("expected_version", None)
        change_note = data.pop("change_note", "")
        for k, v in data.items():
            setattr(sc, k, v.strip() if k == "name" and isinstance(v, str) else v)
        sc.version += 1
        db.add(
            BusinessScenarioRevision(
                scenario_id=sc.id,
                version=sc.version,
                snapshot=build_scenario_snapshot(sc),
                changed_by=auth.user_id,
                change_note=change_note or "更新业务场景",
            )
        )
        record_audit(
            db,
            action="scenario.update",
            resource_type="business_scenario",
            resource_id=sc.id,
            summary=f"更新业务场景：{sc.name} (v{sc.version})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(sc)
        return BusinessScenarioOut.model_validate(sc)

    @staticmethod
    def delete_scenario(db: Session, auth: AuthContext, project_id: int, scenario_id: int) -> dict[str, int]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        sc = db.scalar(
            select(BusinessScenario).where(
                BusinessScenario.id == scenario_id,
                BusinessScenario.project_id == project_id,
                BusinessScenario.deleted_at.is_(None),
            )
        )
        if sc is None:
            raise AppError(404, "SCENARIO_NOT_FOUND", "业务场景不存在")
        sc.deleted_at = datetime.now(UTC)
        UnifiedRecycleBinService.record_soft_delete(
            db,
            organization_id=org_id,
            project_id=project_id,
            resource_type="business_scenario",
            resource_id=sc.id,
            resource_key=f"SC-{sc.id}",
            resource_name=sc.name,
            deleted_by=auth.user_id,
            deleted_by_name=auth.username,
            delete_source="business_scenario_delete",
            snapshot_json={"version": sc.version, "step_count": len(sc.steps or [])},
        )
        record_audit(
            db,
            action="scenario.delete",
            resource_type="business_scenario",
            resource_id=sc.id,
            summary=f"软删除业务场景：{sc.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"deleted": 1}

    @staticmethod
    def list_revisions(
        db: Session, auth: AuthContext, project_id: int, scenario_id: int
    ) -> list[BusinessScenarioRevisionOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        sc = db.scalar(
            select(BusinessScenario).where(BusinessScenario.id == scenario_id, BusinessScenario.project_id == project_id)
        )
        if sc is None:
            raise AppError(404, "SCENARIO_NOT_FOUND", "业务场景不存在")
        rows = db.scalars(
            select(BusinessScenarioRevision)
            .where(BusinessScenarioRevision.scenario_id == scenario_id)
            .order_by(BusinessScenarioRevision.version.desc())
        ).all()
        return [BusinessScenarioRevisionOut.model_validate(r) for r in rows]

    @staticmethod
    def _run_step_list(
        db: Session,
        *,
        project_id: int,
        phase: str,
        steps: list[dict[str, Any]],
        base_url: str,
        env_headers: dict[str, str],
        ctx_vars: dict[str, Any],
        step_status_map: dict[str, str],
        stop_on_failure: bool,
        timeout_seconds: float,
        max_retries: int,
    ) -> tuple[bool, int, list[dict[str, Any]], str]:
        return ScenarioRunner.run_step_list(
            db,
            project_id=project_id,
            phase=phase,
            steps=steps,
            base_url=base_url,
            env_headers=env_headers,
            ctx_vars=ctx_vars,
            step_status_map=step_status_map,
            stop_on_failure=stop_on_failure,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
        )

    @staticmethod
    def run_scenario_into_run(
        db: Session,
        *,
        project_id: int,
        sc: BusinessScenario,
        run: TestRun,
        base_url: str,
        env_headers: dict[str, str],
        initial_vars: dict[str, Any],
        timeout_seconds: float = 15.0,
        max_retries: int = 0,
        case_id: int | None = None,
        case_title: str | None = None,
        metrics_extra: dict[str, Any] | None = None,
        api_snapshots: dict[int, Any] | None = None,
        step_fence_fn: Any = None,
        strict_snapshots: bool = False,
    ) -> tuple[bool, int, str]:
        return ScenarioRunner.run_scenario_into_run(
            db,
            project_id=project_id,
            sc=sc,
            run=run,
            base_url=base_url,
            env_headers=env_headers,
            initial_vars=initial_vars,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            case_id=case_id,
            case_title=case_title,
            metrics_extra=metrics_extra,
            api_snapshots=api_snapshots,
            step_fence_fn=step_fence_fn,
            strict_snapshots=strict_snapshots,
        )

    @staticmethod
    def execute_scenario(
        db: Session, auth: AuthContext, project_id: int, scenario_id: int, body: ExecuteRequest
    ) -> TestRunOut:
        return ScenarioRunner.execute_scenario(db, auth, project_id, scenario_id, body)


__all__ = ["ScenarioRunner", "ScenarioService"]
