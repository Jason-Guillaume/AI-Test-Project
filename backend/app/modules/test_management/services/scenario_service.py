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
from app.modules.api_testing.models import ApiDefinition
from app.modules.api_testing.service import render_template
from app.modules.execution.models import TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.system.service import record_audit
from app.modules.test_management.models import BusinessScenario, BusinessScenarioRevision
from app.modules.test_management.schemas.scenarios import (
    BusinessScenarioCreate,
    BusinessScenarioOut,
    BusinessScenarioRevisionOut,
    BusinessScenarioUpdate,
)
from app.modules.test_management.schemas.suites_plans import ExecuteRequest
from app.modules.test_management.services.common import (
    build_scenario_snapshot,
    evaluate_condition,
    execute_api_step,
    resolve_env_context,
)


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
        data = body.model_dump(exclude_unset=True)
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
        """按阶段执行步骤列表（支持步骤依赖、条件分支、变量设置/提取、接口调用与业务断言）。"""
        logs: list[dict[str, Any]] = []
        phase_ms = 0
        phase_ok = True
        first_err = ""

        for idx, step in enumerate(steps or [], start=1):
            step_id = str(step.get("step_id") or f"{phase}_{idx}")
            step_name = str(step.get("name") or f"{phase} 步骤 {idx}")
            step_type = str(step.get("type") or "api").lower()

            # 1. 步骤依赖检查（任意前置依赖未通过则跳过当前步骤）
            depends_on = step.get("depends_on") or []
            if isinstance(depends_on, str):
                depends_on = [depends_on]
            unmet_deps = [dep for dep in depends_on if step_status_map.get(str(dep)) != "passed"]
            if unmet_deps:
                step_status_map[step_id] = "skipped"
                logs.append(
                    {
                        "phase": phase,
                        "step_id": step_id,
                        "step": step_name,
                        "type": step_type,
                        "status": "skipped",
                        "reason": f"依赖步骤未通过：{', '.join(map(str, unmet_deps))}",
                    }
                )
                continue

            # 2. 条件分支求值
            condition = step.get("condition")
            if condition:
                matched, cond_detail = evaluate_condition(condition, ctx_vars)
                if not matched:
                    step_status_map[step_id] = "skipped"
                    logs.append(
                        {
                            "phase": phase,
                            "step_id": step_id,
                            "step": step_name,
                            "type": step_type,
                            "status": "skipped",
                            "condition": cond_detail,
                        }
                    )
                    continue

            # 3. 按步骤类型执行
            if step_type == "api":
                api_id = step.get("api_definition_id")
                api = db.scalar(
                    select(ApiDefinition).where(
                        ApiDefinition.id == api_id,
                        ApiDefinition.project_id == project_id,
                        ApiDefinition.deleted_at.is_(None),
                    )
                )
                if api is None:
                    ok, elapsed, err = False, 0, f"接口 #{api_id} 不存在"
                    log: dict[str, Any] = {"phase": phase, "step_id": step_id, "step": step_name, "type": "api", "status": "failed", "error": err}
                else:
                    ok, elapsed, log, err = execute_api_step(
                        db,
                        project_id=project_id,
                        api=api,
                        base_url=base_url,
                        env_headers=env_headers,
                        context_vars=ctx_vars,
                        assertions=step.get("assertions") or [],
                        extract_rules=step.get("extract") or [],
                        body_override=step.get("body_override"),
                        headers_override=step.get("headers_override"),
                        params_override=step.get("params_override"),
                        timeout_seconds=timeout_seconds,
                        is_idempotent=bool(step.get("is_idempotent", True)),
                        max_retries=max_retries,
                    )
                    log.update({"phase": phase, "step_id": step_id, "step": step_name, "type": "api", "status": "passed" if ok else "failed"})
                phase_ms += elapsed
                step_status_map[step_id] = "passed" if ok else "failed"
                logs.append(log)
                if not ok:
                    phase_ok = False
                    if not first_err:
                        first_err = err
                    if stop_on_failure:
                        break
            elif step_type == "assert":
                ok, detail = evaluate_condition(step.get("assertion") or step.get("rule"), ctx_vars)
                step_status_map[step_id] = "passed" if ok else "failed"
                logs.append(
                    {
                        "phase": phase,
                        "step_id": step_id,
                        "step": step_name,
                        "type": "assert",
                        "status": "passed" if ok else "failed",
                        "detail": detail,
                    }
                )
                if not ok:
                    phase_ok = False
                    if not first_err:
                        first_err = f"业务断言失败：{detail}"
                    if stop_on_failure:
                        break
            else:
                # set_vars / data_prepare / cleanup / manual
                if isinstance(step.get("set_vars"), dict):
                    rendered = render_template(step["set_vars"], ctx_vars)
                    ctx_vars.update(rendered)
                step_status_map[step_id] = "passed"
                logs.append({"phase": phase, "step_id": step_id, "step": step_name, "type": step_type, "status": "passed"})

        return phase_ok, phase_ms, logs, first_err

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
    ) -> tuple[bool, int, str]:
        """在指定 TestRun 中执行业务场景（供独立场景执行与测试计划复用）。"""
        # 若调用方传入了覆盖变量，则以 initial_vars 优先级更高
        ctx_vars = {**(sc.input_params or {}), **initial_vars}
        step_status_map: dict[str, str] = {}
        all_logs: list[dict[str, Any]] = []
        total_ms = 0
        all_ok = True
        first_err = ""

        # 阶段 1：数据准备 setup_steps
        if sc.setup_steps:
            ok, ms, logs, err = ScenarioService._run_step_list(
                db,
                project_id=project_id,
                phase="setup",
                steps=sc.setup_steps,
                base_url=base_url,
                env_headers=env_headers,
                ctx_vars=ctx_vars,
                step_status_map=step_status_map,
                stop_on_failure=True,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
            )
            total_ms += ms
            all_logs.extend(logs)
            if not ok:
                all_ok = False
                first_err = err

        # 阶段 2：主流程步骤 steps（仅当 setup 成功时执行）
        if all_ok:
            ok, ms, logs, err = ScenarioService._run_step_list(
                db,
                project_id=project_id,
                phase="main",
                steps=sc.steps or [],
                base_url=base_url,
                env_headers=env_headers,
                ctx_vars=ctx_vars,
                step_status_map=step_status_map,
                stop_on_failure=sc.stop_on_failure,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
            )
            total_ms += ms
            all_logs.extend(logs)
            if not ok:
                all_ok = False
                if not first_err:
                    first_err = err

        # 阶段 3：全局业务断言（仅当主流程通过时评估）
        if all_ok and sc.assertions:
            for idx, rule in enumerate(sc.assertions, start=1):
                ok, detail = evaluate_condition(rule, ctx_vars)
                all_logs.append(
                    {
                        "phase": "assertion",
                        "step_id": f"assert_{idx}",
                        "step": str(rule.get("name") or f"全局业务断言 {idx}"),
                        "type": "assert",
                        "status": "passed" if ok else "failed",
                        "detail": detail,
                    }
                )
                if not ok:
                    all_ok = False
                    if not first_err:
                        first_err = f"全局业务断言失败：{detail}"
                    if sc.stop_on_failure:
                        break

        # 阶段 4：数据清理 teardown_steps（无论主流程成功或失败均保障执行）
        if sc.teardown_steps:
            t_ok, t_ms, t_logs, t_err = ScenarioService._run_step_list(
                db,
                project_id=project_id,
                phase="teardown",
                steps=sc.teardown_steps,
                base_url=base_url,
                env_headers=env_headers,
                ctx_vars=ctx_vars,
                step_status_map=step_status_map,
                stop_on_failure=False,
                timeout_seconds=timeout_seconds,
                max_retries=0,
            )
            total_ms += t_ms
            all_logs.extend(t_logs)
            if not t_ok and not first_err:
                first_err = f"数据清理警告：{t_err}"

        ExecutionService.add_result(
            db,
            run=run,
            case_title=sc.name,
            status="passed" if all_ok else "failed",
            duration_ms=total_ms,
            actual_result=f"共记录 {len(all_logs)} 步（含准备/主流程/断言/清理）",
            error_message=first_err,
            step_logs=all_logs,
            metrics_json={
                "scenario_id": sc.id,
                "scenario_version": sc.version,
                "output_vars": {k: str(v) for k, v in ctx_vars.items()},
            },
        )
        return all_ok, total_ms, first_err

    @staticmethod
    def execute_scenario(
        db: Session, auth: AuthContext, project_id: int, scenario_id: int, body: ExecuteRequest
    ) -> TestRunOut:
        """独立执行可编排业务场景，接入统一 ExecutionService 并记录版本快照。"""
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

        # 幂等键命中已有已完成运行的直接返回该次运行，防重复提交
        if body.idempotency_key:
            existing_job = ExecutionService.create_job(
                db,
                org_id=org_id,
                project_id=project_id,
                job_type="scenario",
                user_id=auth.user_id,
                payload={"scenario_id": scenario_id, "scenario_version": sc.version},
                idempotency_key=body.idempotency_key,
                max_retries=body.max_retries,
            )
            existing_run = db.scalar(select(TestRun).where(TestRun.job_id == existing_job.id))
            if existing_run is not None:
                return TestRunOut.model_validate(existing_run)
            job = existing_job
        else:
            job = ExecutionService.create_job(
                db,
                org_id=org_id,
                project_id=project_id,
                job_type="scenario",
                user_id=auth.user_id,
                payload={"scenario_id": scenario_id, "scenario_version": sc.version},
                max_retries=body.max_retries,
            )

        run = ExecutionService.create_run(
            db,
            org_id=org_id,
            project_id=project_id,
            run_type="scenario",
            name=f"场景执行：{sc.name} (v{sc.version})",
            user_id=auth.user_id,
            job_id=job.id,
            environment_id=body.environment_id,
        )
        base_url, env_headers, ctx_vars = resolve_env_context(db, project_id, body.environment_id, body.variables)
        all_ok, _, first_err = ScenarioService.run_scenario_into_run(
            db,
            project_id=project_id,
            sc=sc,
            run=run,
            base_url=base_url,
            env_headers=env_headers,
            initial_vars=ctx_vars,
            timeout_seconds=body.timeout_seconds,
            max_retries=body.max_retries,
        )
        ExecutionService.finalize_run(
            db,
            run,
            summary_extra={
                "scenario_id": sc.id,
                "scenario_version": sc.version,
                "scenario_snapshot": build_scenario_snapshot(sc),
            },
        )
        ExecutionService.finish_job(db, job, status="succeeded" if all_ok else "failed", error_message=first_err)
        if body.generate_report:
            db.add(
                Report(
                    project_id=project_id,
                    run_id=run.id,
                    report_type="api",
                    title=run.name,
                    summary_json=run.summary_json,
                    created_by=auth.user_id,
                )
            )
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)
