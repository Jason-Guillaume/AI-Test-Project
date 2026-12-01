"""全平台真实业务 Tool 注册表（14 个平台原生 Tool，全部复用 P1-P3 真实业务服务）。

每个 Tool 明确声明：名称、描述、JSON Schema、权限、风险等级、是否产生副作用、是否需要人工审批、超时。
严禁 Tool 绕过业务权限直接访问其他项目的数据。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.modules.api_testing.models import ApiDefinition
from app.modules.api_testing.service import ApiTestingService
from app.modules.automation.service import AutomationService
from app.modules.data_factory.service import DataFactoryService
from app.modules.defects.schemas import DefectCreate
from app.modules.defects.defect_service import DefectService
from app.modules.execution.service import ExecutionService
from app.modules.knowledge.service import KnowledgeService
from app.modules.projects.service import ProjectService
from app.modules.reports.report_service import ReportService
from app.modules.test_management.schemas import ExecuteRequest, TestCaseCreate
from app.modules.test_management.service import TestManagementService


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    json_schema: dict[str, Any]
    permission: str  # viewer / tester / owner
    risk_level: str  # low / medium / high
    has_side_effects: bool
    requires_approval: bool
    timeout_seconds: int
    handler: Callable[[Session, AuthContext, int, dict[str, Any]], dict[str, Any]]


def compute_args_hash(tool_name: str, args: dict[str, Any]) -> str:
    canonical = json.dumps({"tool": tool_name, "args": args}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _h_get_project(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    return ProjectService.get_project(db, auth, pid).model_dump(mode="json")


def _h_list_apis(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    res = ApiTestingService.list_definitions(db, auth, pid, page=1, page_size=int(args.get("limit", 10)), keyword=args.get("keyword"))
    return {"total": res.total, "items": [{"id": a.id, "method": a.method, "path": a.path, "name": a.name} for a in res.items]}


def _h_get_api_definition(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    api_id = int(args["api_id"])
    api = db.scalar(select(ApiDefinition).where(ApiDefinition.id == api_id, ApiDefinition.project_id == pid, ApiDefinition.deleted_at.is_(None)))
    if api is None:
        return {"error": f"当前项目下未找到接口 #{api_id}"}
    return {"id": api.id, "name": api.name, "method": api.method, "path": api.path, "headers": api.headers, "query_params": api.query_params, "body_type": api.body_type, "body_content": api.body_content}


def _h_list_test_cases(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    res = TestManagementService.list_cases(db, auth, pid, page=1, page_size=int(args.get("limit", 10)), keyword=args.get("keyword"))
    return {"total": res.total, "items": [{"id": c.id, "title": c.title, "case_type": c.case_type, "priority": c.priority, "review_status": c.review_status} for c in res.items]}


def _h_create_case_draft(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    created = TestManagementService.create_case(
        db,
        auth,
        pid,
        TestCaseCreate(
            title=str(args["title"]),
            case_type=args.get("case_type", "api"),
            priority=args.get("priority", "P2"),
            suite_id=args.get("suite_id"),
            api_definition_id=args.get("api_definition_id"),
            preconditions=str(args.get("preconditions", "")),
            expected_result=str(args.get("expected_result", "")),
            assertions=args.get("assertions") or [],
        ),
    )
    return {"case_id": created.id, "title": created.title, "review_status": created.review_status}


def _h_execute_suite(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    run = TestManagementService.execute_suite(db, auth, pid, int(args["suite_id"]), ExecuteRequest(environment_id=args.get("environment_id")))
    return run.model_dump(mode="json")


def _h_execute_plan(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    run = TestManagementService.execute_plan(db, auth, pid, int(args["plan_id"]), ExecuteRequest(environment_id=args.get("environment_id")))
    return run.model_dump(mode="json")


def _h_get_run_results(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    rows = ExecutionService.list_results(db, auth, pid, int(args["run_id"]))
    return {"count": len(rows), "results": [r.model_dump(mode="json") for r in rows[:20]]}


def _h_list_reports(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    res = ReportService.list_reports(db, auth, pid, page=1, page_size=int(args.get("limit", 10)))
    return {"total": res.total, "items": [r.model_dump(mode="json") for r in res.items]}


def _h_create_defect_draft(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    bug = DefectService.create_defect(
        db,
        auth,
        pid,
        DefectCreate(
            title=str(args["title"]),
            severity=args.get("severity", "medium"),
            priority=args.get("priority", "P2"),
            reproduction_steps=str(args.get("reproduction_steps", "")),
            linked_run_id=args.get("linked_run_id"),
        ),
    )
    return {"defect_id": bug.id, "defect_key": bug.defect_key, "status": bug.status}


def _h_generate_test_data(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    return DataFactoryService.invoke_tool(str(args.get("tool_name", "faker_batch")), args.get("payload") or {"count": 2})


def _h_trigger_pipeline(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    run = AutomationService.trigger_pipeline(db, auth, pid, int(args["pipeline_id"]), branch=str(args.get("branch", "main")))
    return run.model_dump(mode="json")


def _h_search_knowledge(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    from app.modules.knowledge.schemas import KnowledgeSearchRequest

    req = KnowledgeSearchRequest(
        query=str(args["query"]),
        top_k=min(max(int(args.get("top_k", 5)), 1), 10),
        knowledge_base_id=args.get("knowledge_base_id"),
        categories=args.get("categories"),
        source_types=args.get("source_types"),
        rerank=args.get("rerank"),
    )
    resp = KnowledgeService.agent_search(db, auth, pid, req)
    return resp.model_dump(mode="json")


def _h_list_jobs(db: Session, auth: AuthContext, pid: int, args: dict[str, Any]) -> dict[str, Any]:
    res = ExecutionService.list_jobs(db, auth, pid, page=1, page_size=int(args.get("limit", 10)))
    return {"total": res.total, "items": [j.model_dump(mode="json") for j in res.items]}


PLATFORM_TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in [
        ToolSpec("query_project", "查询当前项目基础信息", {"type": "object", "properties": {}}, "viewer", "low", False, False, 10, _h_get_project),
        ToolSpec("query_apis", "按关键字查询当前项目接口列表", {"type": "object", "properties": {"keyword": {"type": "string"}, "limit": {"type": "integer"}}}, "viewer", "low", False, False, 10, _h_list_apis),
        ToolSpec("get_api_definition", "获取指定接口的完整契约定义", {"type": "object", "properties": {"api_id": {"type": "integer"}}, "required": ["api_id"]}, "viewer", "low", False, False, 10, _h_get_api_definition),
        ToolSpec("query_test_cases", "查询当前项目测试用例列表", {"type": "object", "properties": {"keyword": {"type": "string"}, "limit": {"type": "integer"}}}, "viewer", "low", False, False, 10, _h_list_test_cases),
        ToolSpec("create_test_case_draft", "创建待审核的测试用例草稿（不直接通过评审）", {"type": "object", "properties": {"title": {"type": "string"}, "case_type": {"type": "string"}, "priority": {"type": "string"}}, "required": ["title"]}, "tester", "medium", True, True, 15, _h_create_case_draft),
        ToolSpec("execute_test_suite", "触发执行指定测试套件（走统一执行体系）", {"type": "object", "properties": {"suite_id": {"type": "integer"}, "environment_id": {"type": "integer"}}, "required": ["suite_id"]}, "tester", "high", True, True, 120, _h_execute_suite),
        ToolSpec("execute_test_plan", "触发执行指定测试计划并生成报告", {"type": "object", "properties": {"plan_id": {"type": "integer"}, "environment_id": {"type": "integer"}}, "required": ["plan_id"]}, "tester", "high", True, True, 120, _h_execute_plan),
        ToolSpec("get_run_results", "获取指定 TestRun 的详细测试结果", {"type": "object", "properties": {"run_id": {"type": "integer"}}, "required": ["run_id"]}, "viewer", "low", False, False, 10, _h_get_run_results),
        ToolSpec("query_reports", "查询当前项目测试报告列表", {"type": "object", "properties": {"limit": {"type": "integer"}}}, "viewer", "low", False, False, 10, _h_list_reports),
        ToolSpec("create_defect_draft", "创建缺陷草稿（需审批确认）", {"type": "object", "properties": {"title": {"type": "string"}, "severity": {"type": "string"}}, "required": ["title"]}, "tester", "medium", True, True, 15, _h_create_defect_draft),
        ToolSpec("generate_test_data", "调用数据工厂白名单工具生成测试数据", {"type": "object", "properties": {"tool_name": {"type": "string"}, "payload": {"type": "object"}}}, "viewer", "low", False, False, 10, _h_generate_test_data),
        ToolSpec("trigger_ci_pipeline", "触发 CI 自动化流水线（高风险有副作用，强制人工审批）", {"type": "object", "properties": {"pipeline_id": {"type": "integer"}, "branch": {"type": "string"}}, "required": ["pipeline_id"]}, "tester", "high", True, True, 120, _h_trigger_pipeline),
        ToolSpec(
            "search_knowledge",
            "按需混合检索当前项目知识库（支持按知识库、文档分类与文档类型过滤，返回带引用和权限范围的不可信数据片段）",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 10},
                    "knowledge_base_id": {"type": "integer"},
                    "categories": {"type": "array", "items": {"type": "string"}},
                    "source_types": {"type": "array", "items": {"type": "string"}},
                    "rerank": {"type": "boolean"},
                },
                "required": ["query"],
            },
            "viewer",
            "low",
            False,
            False,
            15,
            _h_search_knowledge,
        ),
        ToolSpec("list_jobs", "查询当前项目统一异步任务状态", {"type": "object", "properties": {"limit": {"type": "integer"}}}, "viewer", "low", False, False, 10, _h_list_jobs),
    ]
}
