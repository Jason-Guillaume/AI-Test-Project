"""SuperAgent 结构化产物按类型分发至真实业务 Service 的幂等入库执行器。

硬性红线：
- 绝不绕过业务模块直写跨模块 ORM 表；
- 更新既有资产前严格校验 target_expected_versions，版本不匹配返回 409 TARGET_RESOURCE_CONFLICT；
- 全部脚本入库先经 Python AST 语法检查，再委托 automation.script_workspace_service.save_file 原子落盘。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.generated_artifact import validate_script_body
from app.modules.api_testing.schemas import ApiDefinitionCreate, ApiDefinitionUpdate
from app.modules.api_testing.service import ApiTestingService
from app.modules.automation.local_project_service import LocalProjectService
from app.modules.automation.pipeline_def_service import PipelineDefinitionService
from app.modules.automation.schemas import PipelineCreate
from app.modules.automation.script_workspace_service import save_file as save_script_file
from app.modules.data_factory.service import DataFactoryService
from app.modules.defects.defect_service import DefectService
from app.modules.defects.schemas import DefectCreate
from app.modules.mocking.service import MockingService
from app.modules.reports.report_service import ReportService
from app.modules.reports.schemas import ReportCreateFromRunRequest
from app.modules.test_management.schemas.cases import TestCaseCreate, TestCaseUpdate
from app.modules.test_management.schemas.points import TestPointCreate, TestPointUpdate
from app.modules.test_management.schemas.requirements import TestRequirementCreate, TestRequirementUpdate
from app.modules.test_management.schemas.scenarios import BusinessScenarioCreate, BusinessScenarioUpdate
from app.modules.test_management.service import TestManagementService
from app.modules.test_management.services.case_service import CaseService
from app.modules.test_management.services.point_service import PointService
from app.modules.test_management.services.requirement_service import RequirementService
from app.modules.test_management.services.scenario_service import ScenarioService


def _pick_defined(item: dict[str, Any], *fields: str) -> dict[str, Any]:
    """仅保留草稿条目中非空字段，防止 Pydantic exclude_unset 把 None 写入非空列。"""
    return {field: item[field] for field in fields if item.get(field) is not None}


def _resolve_expected_version(
    item: dict[str, Any], target_id: int | str, target_expected_versions: dict[str, Any]
) -> Any:
    for key in (str(target_id), f"test_case:{target_id}", f"api_definition:{target_id}", f"scenario:{target_id}"):
        if key in target_expected_versions:
            return target_expected_versions[key]
    return item.get("expected_version")


def _commit_test_case(
    db: Session,
    auth: AuthContext,
    project_id: int,
    item: dict[str, Any],
    *,
    target_expected_versions: dict[str, Any],
    extra_options: dict[str, Any],
    default_case_type: str = "api",
) -> dict[str, Any]:
    target_id = item.get("target_case_id") or item.get("target_id")
    if isinstance(target_id, int):
        existing = CaseService.get_case(db, auth, project_id, target_id)
        expected = _resolve_expected_version(item, target_id, target_expected_versions)
        if expected is not None and int(expected) != existing.version:
            raise AppError(
                409,
                "TARGET_RESOURCE_CONFLICT",
                f"目标测试用例 #{target_id} 版本冲突：期望 v{expected}，当前最新为 v{existing.version}，请基于最新版重新确认",
            )
        updated = TestManagementService.update_case(
            db,
            auth,
            project_id,
            target_id,
            TestCaseUpdate(
                **_pick_defined(
                    item, "title", "priority", "preconditions", "steps", "expected_result", "assertions", "tags"
                ),
                expected_version=int(expected) if expected is not None else None,
                change_note=str(item.get("change_note") or "SuperAgent 审核入库更新"),
            ),
        )
        return {"resource_type": "test_case", "id": updated.id, "action": "updated", "version": updated.version, "title": updated.title}

    created = TestManagementService.create_case(
        db,
        auth,
        project_id,
        TestCaseCreate(
            suite_id=item.get("suite_id") or extra_options.get("suite_id"),
            requirement_id=item.get("requirement_id"),
            test_point_id=item.get("test_point_id"),
            api_definition_id=item.get("api_definition_id"),
            title=str(item.get("title") or "AI 生成测试用例")[:255],
            category=str(item.get("category") or "functional")[:64],
            case_type=item.get("case_type") or default_case_type,
            priority=item.get("priority") or "P1",
            preconditions=str(item.get("preconditions") or ""),
            steps=list(item.get("steps") or []),
            test_data=dict(item.get("test_data") or {}),
            expected_result=str(item.get("expected_result") or ""),
            assertions=list(item.get("assertions") or []),
            tags=list(item.get("tags") or ["superagent"]),
            knowledge_refs=list(item.get("knowledge_refs") or []),
        ),
    )
    return {"resource_type": "test_case", "id": created.id, "action": "created", "version": created.version, "title": created.title}


def _commit_requirement(
    db: Session, auth: AuthContext, project_id: int, item: dict[str, Any], *, artifact_id: int, idx: int
) -> dict[str, Any]:
    target_id = item.get("target_id")
    if isinstance(target_id, int):
        res = RequirementService.update_requirement(
            db, auth, project_id, target_id,
            TestRequirementUpdate(**_pick_defined(item, "title", "description", "priority", "tags")),
        )
        return {"resource_type": "requirement", "id": res.id, "action": "updated", "code": res.code}
    code = str(item.get("code") or f"REQ-SA-{artifact_id}-{idx}")[:80]
    res = RequirementService.create_requirement(
        db, auth, project_id,
        TestRequirementCreate(
            code=code, title=str(item.get("title") or f"需求草稿 {idx}")[:255],
            description=str(item.get("description") or ""), source_type="agent",
            source_ref=f"artifact:{artifact_id}", priority=item.get("priority") or "P1",
            tags=list(item.get("tags") or ["superagent"]), knowledge_refs=list(item.get("knowledge_refs") or []),
        ),
    )
    return {"resource_type": "requirement", "id": res.id, "action": "created", "code": res.code}


def _commit_test_point(db: Session, auth: AuthContext, project_id: int, item: dict[str, Any]) -> dict[str, Any]:
    target_id = item.get("target_id")
    if isinstance(target_id, int):
        res = PointService.update_point(
            db, auth, project_id, target_id,
            TestPointUpdate(**_pick_defined(item, "title", "description", "priority")),
        )
        return {"resource_type": "test_point", "id": res.id, "action": "updated", "title": res.title}
    res = PointService.create_point(
        db, auth, project_id,
        TestPointCreate(
            requirement_id=item.get("requirement_id"),
            title=str(item.get("title") or item.get("point") or "AI 生成测试点")[:255],
            description=str(item.get("description") or item.get("dimension") or ""),
            category=str(item.get("category") or "functional")[:48],
            priority=item.get("priority") or "P1",
            review_status="approved",
            tags=list(item.get("tags") or ["superagent"]),
            knowledge_refs=list(item.get("knowledge_refs") or []),
        ),
    )
    return {"resource_type": "test_point", "id": res.id, "action": "created", "title": res.title}


def _commit_api_definition(
    db: Session, auth: AuthContext, project_id: int, item: dict[str, Any], *, target_expected_versions: dict[str, Any]
) -> dict[str, Any]:
    target_id = item.get("target_id") or item.get("api_definition_id")
    if isinstance(target_id, int):
        existing = ApiTestingService.get_definition(db, auth, project_id, target_id)
        expected = _resolve_expected_version(item, target_id, target_expected_versions)
        if expected is not None and int(expected) != existing.version:
            raise AppError(409, "TARGET_RESOURCE_CONFLICT", f"目标接口 #{target_id} 版本冲突：期望 v{expected}，当前 v{existing.version}")
        res = ApiTestingService.update_definition(
            db, auth, project_id, target_id,
            ApiDefinitionUpdate(
                **_pick_defined(
                    item, "name", "method", "path", "description", "headers", "query_params", "body_type", "body_content"
                )
            ),
        )
        return {"resource_type": "api_definition", "id": res.id, "action": "updated", "version": res.version}
    res = ApiTestingService.create_definition(
        db, auth, project_id,
        ApiDefinitionCreate(
            name=str(item.get("name") or item.get("title") or "AI 接口定义")[:200],
            method=str(item.get("method") or "GET").upper(),  # type: ignore[arg-type]
            path=str(item.get("path") or "/api/v1/generated"),
            description=str(item.get("description") or ""),
            headers=dict(item.get("headers") or {}),
            query_params=dict(item.get("query_params") or {}),
            body_type=item.get("body_type") or "json",
            body_content=item.get("body_content"),
            tags=list(item.get("tags") or ["superagent"]),
        ),
    )
    return {"resource_type": "api_definition", "id": res.id, "action": "created", "version": res.version}


def _commit_scenario(
    db: Session, auth: AuthContext, project_id: int, item: dict[str, Any], *, target_expected_versions: dict[str, Any]
) -> dict[str, Any]:
    target_id = item.get("target_id")
    if isinstance(target_id, int):
        existing = ScenarioService.get_scenario(db, auth, project_id, target_id)
        expected = _resolve_expected_version(item, target_id, target_expected_versions)
        if expected is not None and int(expected) != existing.version:
            raise AppError(409, "TARGET_RESOURCE_CONFLICT", f"目标业务场景 #{target_id} 版本冲突：期望 v{expected}，当前 v{existing.version}")
        res = ScenarioService.update_scenario(
            db, auth, project_id, target_id,
            BusinessScenarioUpdate(
                **_pick_defined(item, "name", "description", "steps", "input_params"),
                change_note="SuperAgent 审核入库更新",
            ),
        )
        return {"resource_type": "scenario_flow", "id": res.id, "action": "updated", "version": res.version}
    res = TestManagementService.create_scenario(
        db, auth, project_id,
        BusinessScenarioCreate(
            name=str(item.get("name") or item.get("title") or "AI 编排业务场景")[:200],
            description=str(item.get("description") or ""),
            steps=list(item.get("steps") or []),
            input_params=dict(item.get("input_params") or {}),
            tags=list(item.get("tags") or ["superagent"]),
        ),
    )
    return {"resource_type": "scenario_flow", "id": res.id, "action": "created", "version": res.version}


def _commit_script(
    db: Session, auth: AuthContext, project_id: int, item: dict[str, Any], *, target_expected_versions: dict[str, Any], extra_options: dict[str, Any]
) -> dict[str, Any]:
    rel_path = str(item.get("rel_path") or item.get("path") or "tests/test_superagent_generated.py")
    code = str(item.get("code") or item.get("content") or "")
    try:
        validate_script_body(code, rel_path)
    except ValueError as exc:
        raise AppError(422, "SCRIPT_INCOMPLETE", str(exc)) from exc
    lp_id = item.get("local_project_id") or extra_options.get("local_project_id")
    if lp_id is None:
        lps = LocalProjectService.list_local_projects(db, auth, project_id)
        if len(lps) != 1:
            raise AppError(422, "SCRIPT_WORKSPACE_REQUIRED", "请选择一个当前项目的脚本工作区")
        lp_id = lps[0].id
    exp_sha = target_expected_versions.get(rel_path) or item.get("expected_sha256")
    try:
        saved = save_script_file(
            db, auth, project_id, int(lp_id), rel_path=rel_path, content=code,
            expected_sha256=str(exp_sha) if exp_sha else None,
            change_note=str(item.get("change_note") or "SuperAgent 审核入库脚本"),
        )
    except AppError as exc:
        if exc.code == "FILE_VERSION_CONFLICT":
            raise AppError(409, "TARGET_RESOURCE_CONFLICT", exc.message) from exc
        raise
    return {"resource_type": "script", "local_project_id": int(lp_id), "rel_path": saved.rel_path, "sha256": saved.sha256, "revision_no": saved.revision_no, "action": "created" if saved.created else "updated"}



def _commit_report(db: Session, auth: AuthContext, project_id: int, org_id: int, item: dict[str, Any]) -> dict[str, Any]:
    run_id = item.get("run_id")
    if not isinstance(run_id, int) or isinstance(run_id, bool) or run_id <= 0:
        raise AppError(422, "REPORT_RUN_REQUIRED", "报告必须关联当前项目真实执行记录")
    rep = ReportService.create_report_from_run(
        db, auth, project_id,
        ReportCreateFromRunRequest(run_id=run_id, title=str(item.get("title") or "SuperAgent 测试报告")[:255]),
    )
    return {"resource_type": "report", "id": rep.id, "run_id": rep.run_id, "action": "created"}


def _commit_extended_domain(
    db: Session, auth: AuthContext, project_id: int, org_id: int, artifact_type: str, item: dict[str, Any], idx: int
) -> dict[str, Any]:
    target_id = item.get("target_id")
    if artifact_type == "mock_rule":
        payload = {
            "name": str(item.get("name") or f"AI Mock 规则 {idx}")[:160],
            "method": str(item.get("method") or "GET").upper(),
            "path_pattern": str(item.get("path_pattern") or "/mock/generated"),
            "response_status": int(item.get("response_status") or 200),
            "response_body": item.get("response_body") if "response_body" in item else {"ok": True},
        }
        rule = MockingService.update_rule(db, auth, project_id, target_id, payload) if isinstance(target_id, int) else MockingService.create_rule(db, auth, project_id, payload)
        return {"resource_type": "mock_rule", "id": rule.id, "action": "updated" if isinstance(target_id, int) else "created"}
    if artifact_type == "data_template":
        kwargs = dict(
            name=str(item.get("name") or f"AI 数据模板 {idx}")[:160],
            description=str(item.get("description") or ""),
            schema_spec=dict(item.get("schema_spec") or {}),
            cleanup_config=dict(item.get("cleanup_config") or {}),
        )
        tpl = DataFactoryService.update_template(db, auth, project_id, target_id, **kwargs) if isinstance(target_id, int) else DataFactoryService.create_template(db, auth, project_id, **kwargs)
        return {"resource_type": "data_template", "id": tpl.id, "action": "updated" if isinstance(target_id, int) else "created"}
    if artifact_type == "defect":
        from app.modules.defects.schemas import DefectUpdate

        if isinstance(target_id, int):
            bug = DefectService.update_defect(
                db, auth, project_id, target_id,
                DefectUpdate(**_pick_defined(item, "title", "severity", "priority", "reproduction_steps", "actual_result", "expected_result")),
            )
            return {"resource_type": "defect", "id": bug.id, "defect_key": bug.defect_key, "action": "updated"}
        bug = DefectService.create_defect(db, auth, project_id, DefectCreate(
            title=str(item.get("title") or "AI 发现缺陷")[:255],
            severity=item.get("severity") or "medium", priority=item.get("priority") or "P2",
            reproduction_steps=str(item.get("reproduction_steps") or ""),
            actual_result=str(item.get("actual_result") or ""), expected_result=str(item.get("expected_result") or ""),
            linked_run_id=item.get("linked_run_id"),
        ))
        return {"resource_type": "defect", "id": bug.id, "defect_key": bug.defect_key, "action": "created"}
    if artifact_type == "report":
        return _commit_report(db, auth, project_id, org_id, item)
    if artifact_type == "pipeline":
        from app.modules.automation.schemas import PipelineUpdate

        if isinstance(target_id, int):
            pipe = PipelineDefinitionService.update_pipeline(
                db, auth, project_id, target_id,
                PipelineUpdate(**_pick_defined(item, "name", "definition_format", "definition_yaml", "definition_json", "description")),
            )
            return {"resource_type": "pipeline", "id": pipe.id, "action": "updated"}
        pipe = PipelineDefinitionService.create_pipeline(db, auth, project_id, PipelineCreate(
            name=str(item.get("name") or f"AI 流水线 {idx}")[:200],
            definition_format=item.get("definition_format") or "json",
            definition_yaml=str(item.get("definition_yaml") or ""),
            definition_json=dict(item.get("definition_json") or {}),
            description=str(item.get("description") or ""),
            require_approval=True,
        ))
        return {"resource_type": "pipeline", "id": pipe.id, "action": "created"}
    raise AppError(422, "ARTIFACT_ANALYSIS_ONLY", "此产物仅供分析，无法提交为正式业务资源")


def commit_artifact_item(
    db: Session,
    auth: AuthContext,
    project_id: int,
    org_id: int,
    *,
    artifact_id: int,
    artifact_type: str,
    item: dict[str, Any],
    idx: int,
    target_expected_versions: dict[str, Any],
    extra_options: dict[str, Any],
) -> dict[str, Any]:
    """按 artifact_type 委托对应真实业务 Service 完成入库，严禁跨模块直写 ORM。"""
    if artifact_type in {"test_case", "web_step"}:
        default_ct = "web" if artifact_type == "web_step" else "api"
        return _commit_test_case(db, auth, project_id, item, target_expected_versions=target_expected_versions, extra_options=extra_options, default_case_type=default_ct)
    if artifact_type == "requirement":
        return _commit_requirement(db, auth, project_id, item, artifact_id=artifact_id, idx=idx)
    if artifact_type == "test_point":
        return _commit_test_point(db, auth, project_id, item)
    if artifact_type in {"api_definition", "api_request"}:
        return _commit_api_definition(db, auth, project_id, item, target_expected_versions=target_expected_versions)
    if artifact_type == "scenario_flow":
        return _commit_scenario(db, auth, project_id, item, target_expected_versions=target_expected_versions)
    if artifact_type == "script":
        return _commit_script(db, auth, project_id, item, target_expected_versions=target_expected_versions, extra_options=extra_options)
    return _commit_extended_domain(db, auth, project_id, org_id, artifact_type, item, idx)
