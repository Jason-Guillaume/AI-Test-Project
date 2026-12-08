"""Supervisor 专用只读、项目与 RBAC 强隔离的分页发现与详情工具集。

安全红线：
- 严格校验 resolve_project_context(min_role='viewer') 与 project_id 归属，跨项目或已删除 ID 一律拒绝；
- 全量工具为有界只读查询（page_size <= 50），禁止任何 SQL 直连、Shell/命令执行或写状态变更；
- 每次调用均发射实时 tool.started / tool.completed / tool.failed / tool.timeout 事件并脱敏摘要（<= 2 KB）。
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.tools import Tool
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data
from app.modules.agents.tool_registry import (
    build_tool_event_meta,
    classify_tool_error,
    emit_live_tool_event,
    emit_terminal_tool_event,
    summarize_tool_payload,
)
from app.modules.api_testing.models import ApiCollection, ApiDefinition
from app.modules.api_testing.service import ApiTestingService
from app.modules.defects.defect_service import DefectService
from app.modules.defects.models import Defect
from app.modules.execution.models import Job
from app.modules.execution.service import ExecutionService
from app.modules.projects.service import ProjectService
from app.modules.reports.models import Report
from app.modules.reports.report_service import ReportService
from app.modules.test_management.models import BusinessScenario, TestCase, TestPoint, TestRequirement, TestSuite
from app.modules.test_management.services.case_service import CaseService
from app.modules.test_management.services.point_service import PointService
from app.modules.test_management.services.requirement_service import RequirementService
from app.modules.test_management.services.scenario_service import ScenarioService

MAX_PAGE_SIZE = 50
DEFAULT_PAGE_SIZE = 20

SUPERVISOR_READONLY_TOOL_NAMES: tuple[str, ...] = (
    "query_project",
    "list_api_collections",
    "query_apis",
    "get_api_definition",
    "query_test_cases",
    "get_test_case_detail",
    "query_requirements",
    "query_test_points",
    "query_scenarios",
    "query_defects",
    "query_reports",
    "list_jobs",
    "get_run_results",
)


def _normalize_auth(user: AuthContext | Any) -> AuthContext:
    """兼容 AuthContext 与 ORM User 对象，统一转换为 AuthContext。"""
    if isinstance(user, AuthContext):
        return user
    uid = getattr(user, "user_id", None) or getattr(user, "id", None)
    username = str(getattr(user, "username", "") or "")
    if uid is None:
        raise AppError(401, "INVALID_USER_CONTEXT", "缺少有效的用户鉴权上下文")
    return AuthContext(user_id=int(uid), username=username, is_admin=bool(getattr(user, "is_admin", False)))


def _clamp_paging(args: dict[str, Any]) -> tuple[int, int]:
    page = max(1, int(args.get("page") or 1))
    raw_size = args.get("page_size") if args.get("page_size") is not None else args.get("limit", DEFAULT_PAGE_SIZE)
    page_size = min(max(1, int(raw_size or DEFAULT_PAGE_SIZE)), MAX_PAGE_SIZE)
    return page, page_size


def _paged_envelope(items: list[dict[str, Any]], total: int, page: int, page_size: int) -> dict[str, Any]:
    return {
        "total": int(total),
        "page": page,
        "page_size": page_size,
        "has_more": page * page_size < int(total),
        "items": items,
        "untrusted_data": True,
    }


def _count_project_assets(db: Session, project_id: int) -> dict[str, int]:
    """统计当前项目各类活跃业务资产精确数量（严格按 project_id 与 deleted_at IS NULL 隔离）。"""
    return {
        "api_collections": int(db.scalar(select(func.count(ApiCollection.id)).where(ApiCollection.project_id == project_id)) or 0),
        "api_definitions": int(db.scalar(select(func.count(ApiDefinition.id)).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))) or 0),
        "test_cases": int(db.scalar(select(func.count(TestCase.id)).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))) or 0),
        "requirements": int(db.scalar(select(func.count(TestRequirement.id)).where(TestRequirement.project_id == project_id, TestRequirement.deleted_at.is_(None))) or 0),
        "test_points": int(db.scalar(select(func.count(TestPoint.id)).where(TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None))) or 0),
        "scenarios": int(db.scalar(select(func.count(BusinessScenario.id)).where(BusinessScenario.project_id == project_id, BusinessScenario.deleted_at.is_(None))) or 0),
        "defects": int(db.scalar(select(func.count(Defect.id)).where(Defect.project_id == project_id, Defect.deleted_at.is_(None))) or 0),
        "reports": int(db.scalar(select(func.count(Report.id)).where(Report.project_id == project_id, Report.deleted_at.is_(None))) or 0),
        "jobs": int(db.scalar(select(func.count(Job.id)).where(Job.project_id == project_id)) or 0),
    }


def _make_api_and_case_handlers(db: Session, auth: AuthContext, project_id: int) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    """构造项目概览、接口目录/定义与测试用例只读处理器。"""

    def query_project(_args: dict[str, Any]) -> dict[str, Any]:
        proj = ProjectService.get_project(db, auth, project_id).model_dump(mode="json")
        return {"project": proj, "asset_counts": _count_project_assets(db, project_id), "untrusted_data": True}

    def list_api_collections(_args: dict[str, Any]) -> dict[str, Any]:
        cols = ApiTestingService.list_collections(db, auth, project_id)
        counts = dict(
            db.execute(
                select(ApiDefinition.collection_id, func.count(ApiDefinition.id))
                .where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))
                .group_by(ApiDefinition.collection_id)
            ).all()
        )
        items = [{"id": c.id, "parent_id": c.parent_id, "name": c.name, "api_count": int(counts.get(c.id, 0))} for c in cols]
        return {"total": len(items), "uncategorized_api_count": int(counts.get(None, 0)), "items": items, "untrusted_data": True}

    def query_apis(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        col_id = args.get("collection_id")
        if col_id is not None and db.scalar(select(ApiCollection.id).where(ApiCollection.id == int(col_id), ApiCollection.project_id == project_id)) is None:
            raise AppError(404, "COLLECTION_NOT_FOUND", f"当前项目下不存在接口目录 #{col_id}")
        res = ApiTestingService.list_definitions(
            db, auth, project_id, page=page, page_size=page_size,
            collection_id=int(col_id) if col_id is not None else None,
            method=args.get("method"), keyword=args.get("keyword"),
        )
        items = [{"id": a.id, "collection_id": a.collection_id, "method": a.method, "path": a.path, "name": a.name, "version": a.version} for a in res.items]
        return _paged_envelope(items, res.total, page, page_size)

    def get_api_definition(args: dict[str, Any]) -> dict[str, Any]:
        api = ApiTestingService.get_definition(db, auth, project_id, int(args["api_id"]))
        return {**api.model_dump(mode="json"), "untrusted_data": True}

    def query_test_cases(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        suite_id = args.get("suite_id")
        if suite_id is not None and db.scalar(select(TestSuite.id).where(TestSuite.id == int(suite_id), TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None))) is None:
            raise AppError(404, "SUITE_NOT_FOUND", f"当前项目下不存在测试套件 #{suite_id}")
        res = CaseService.list_cases(
            db, auth, project_id, page=page, page_size=page_size,
            suite_id=int(suite_id) if suite_id is not None else None,
            keyword=args.get("keyword"), case_type=args.get("case_type"),
            priority=args.get("priority"), review_status=args.get("review_status"),
        )
        items = [{"id": c.id, "title": c.title, "case_type": c.case_type, "priority": c.priority, "review_status": c.review_status, "suite_id": c.suite_id, "version": c.version} for c in res.items]
        return _paged_envelope(items, res.total, page, page_size)

    def get_test_case_detail(args: dict[str, Any]) -> dict[str, Any]:
        case_id = int(args["case_id"])
        row = db.scalar(select(TestCase).where(TestCase.id == case_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)))
        if row is None:
            raise AppError(404, "TEST_CASE_NOT_FOUND", f"当前项目下不存在测试用例 #{case_id}")
        return {
            "id": row.id, "title": row.title, "case_type": row.case_type, "priority": row.priority,
            "review_status": row.review_status, "preconditions": row.preconditions, "steps": row.steps,
            "expected_result": row.expected_result, "api_definition_id": row.api_definition_id,
            "requirement_id": row.requirement_id, "version": row.version, "untrusted_data": True,
        }

    return {
        "query_project": query_project, "list_api_collections": list_api_collections,
        "query_apis": query_apis, "get_api_definition": get_api_definition,
        "query_test_cases": query_test_cases, "get_test_case_detail": get_test_case_detail,
    }


def _make_requirement_and_exec_handlers(db: Session, auth: AuthContext, project_id: int) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    """构造需求、测试点、业务场景、缺陷、报告与异步任务只读处理器。"""

    def query_requirements(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        res = RequirementService.list_requirements(
            db, auth, project_id, page=page, page_size=page_size,
            keyword=args.get("keyword"), status=args.get("status"), priority=args.get("priority"),
        )
        items = [{"id": r.id, "code": r.code, "title": r.title, "priority": r.priority, "status": r.status} for r in res.items]
        return _paged_envelope(items, res.total, page, page_size)

    def query_test_points(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        req_id = args.get("requirement_id")
        res = PointService.list_points(
            db, auth, project_id, page=page, page_size=page_size,
            requirement_id=int(req_id) if req_id is not None else None, keyword=args.get("keyword"),
        )
        items = [{"id": p.id, "requirement_id": p.requirement_id, "title": p.title, "category": p.category, "priority": p.priority, "review_status": p.review_status} for p in res.items]
        return _paged_envelope(items, res.total, page, page_size)

    def query_scenarios(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        rows = ScenarioService.list_scenarios(db, auth, project_id)
        kw = str(args.get("keyword") or "").strip().lower()
        filtered = [s for s in rows if not kw or kw in s.name.lower() or kw in (s.description or "").lower()]
        start = (page - 1) * page_size
        sliced = [{"id": s.id, "name": s.name, "version": s.version, "step_count": len(s.steps or [])} for s in filtered[start : start + page_size]]
        return _paged_envelope(sliced, len(filtered), page, page_size)

    def query_defects(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        res = DefectService.list_defects(
            db, auth, project_id, page=page, page_size=page_size,
            status_filter=args.get("status"), severity=args.get("severity"),
            priority=args.get("priority"), keyword=args.get("keyword"),
        )
        items = [{"id": d.id, "defect_key": d.defect_key, "title": d.title, "severity": d.severity, "priority": d.priority, "status": d.status} for d in res.items]
        return _paged_envelope(items, res.total, page, page_size)

    def query_reports(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        res = ReportService.list_reports(db, auth, project_id, page=page, page_size=page_size)
        items = [{"id": r.id, "title": r.title, "report_type": r.report_type, "run_id": r.run_id, "summary": r.summary_json} for r in res.items]
        return _paged_envelope(items, res.total, page, page_size)

    def list_jobs(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        res = ExecutionService.list_jobs(db, auth, project_id, page=page, page_size=page_size, status=args.get("status"))
        items = [{"id": j.id, "job_type": j.job_type, "status": j.status, "phase": j.phase, "progress": j.progress} for j in res.items]
        return _paged_envelope(items, res.total, page, page_size)

    def get_run_results(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        rows = ExecutionService.list_results(db, auth, project_id, int(args["run_id"]))
        start = (page - 1) * page_size
        sliced = [r.model_dump(mode="json") for r in rows[start : start + page_size]]
        return _paged_envelope(sliced, len(rows), page, page_size)

    return {
        "query_requirements": query_requirements, "query_test_points": query_test_points,
        "query_scenarios": query_scenarios, "query_defects": query_defects,
        "query_reports": query_reports, "list_jobs": list_jobs, "get_run_results": get_run_results,
    }


def _make_readonly_handlers(db: Session, auth: AuthContext, project_id: int) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    return {
        **_make_api_and_case_handlers(db, auth, project_id),
        **_make_requirement_and_exec_handlers(db, auth, project_id),
    }


_TOOL_SPECS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("query_project", "查询当前项目概览与各类业务资产精确统计数量（只读）", {"type": "object", "properties": {}}),
    ("list_api_collections", "列出当前项目接口目录树及各目录接口数量（只读）", {"type": "object", "properties": {}}),
    ("query_apis", "分页查询当前项目接口定义列表，支持按目录、方法、关键字筛选（只读）", {"type": "object", "properties": {"collection_id": {"type": "integer"}, "method": {"type": "string"}, "keyword": {"type": "string"}, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}}),
    ("get_api_definition", "获取当前项目指定接口的完整契约定义（只读）", {"type": "object", "properties": {"api_id": {"type": "integer"}}, "required": ["api_id"]}),
    ("query_test_cases", "分页查询当前项目测试用例列表（只读）", {"type": "object", "properties": {"suite_id": {"type": "integer"}, "keyword": {"type": "string"}, "case_type": {"type": "string"}, "priority": {"type": "string"}, "review_status": {"type": "string"}, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}}),
    ("get_test_case_detail", "获取当前项目指定测试用例的完整详情（只读）", {"type": "object", "properties": {"case_id": {"type": "integer"}}, "required": ["case_id"]}),
    ("query_requirements", "分页查询当前项目测试需求列表（只读）", {"type": "object", "properties": {"keyword": {"type": "string"}, "status": {"type": "string"}, "priority": {"type": "string"}, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}}),
    ("query_test_points", "分页查询当前项目测试点列表（只读）", {"type": "object", "properties": {"requirement_id": {"type": "integer"}, "keyword": {"type": "string"}, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}}),
    ("query_scenarios", "分页查询当前项目业务场景列表（只读）", {"type": "object", "properties": {"keyword": {"type": "string"}, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}}),
    ("query_defects", "分页查询当前项目缺陷列表（只读）", {"type": "object", "properties": {"status": {"type": "string"}, "severity": {"type": "string"}, "priority": {"type": "string"}, "keyword": {"type": "string"}, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}}),
    ("query_reports", "分页查询当前项目测试报告列表（只读）", {"type": "object", "properties": {"page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}}),
    ("list_jobs", "分页查询当前项目异步执行任务状态列表（只读）", {"type": "object", "properties": {"status": {"type": "string"}, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}}),
    ("get_run_results", "分页查询当前项目指定 TestRun 的测试结果详情（只读）", {"type": "object", "properties": {"run_id": {"type": "integer"}, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}, "required": ["run_id"]}),
)


def _wrap_readonly_tool(
    tool_name: str,
    handler: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    on_event: Callable[[str, dict[str, Any]], None] | None,
    state: dict[str, Any],
    max_tool_calls: int,
):
    def _tool_fn(ctx: RunContext[Any], **kwargs: Any) -> str:
        if state["calls"] >= max_tool_calls:
            return json.dumps({"error": "已达到单轮只读查询工具调用次数上限", "error_code": "READONLY_TOOL_LIMIT"}, ensure_ascii=False)
        state["calls"] += 1
        call_id = str(getattr(ctx, "tool_call_id", "") or "").strip() or f"sup_{tool_name}_{uuid.uuid4().hex[:8]}"
        args_summary = summarize_tool_payload(kwargs)
        meta = build_tool_event_meta(call_id=call_id, tool_name=tool_name, tool_source="platform", approval_state="not_required")
        started = time.perf_counter()
        emit_live_tool_event(on_event, "tool.started", {**meta, "args_summary": args_summary})
        try:
            raw_res = handler(kwargs)
            safe_res = redact_sensitive_data(raw_res, max_depth=12)
            duration_ms = max(0, round((time.perf_counter() - started) * 1000))
            emit_terminal_tool_event(on_event, state["emitted_ids"], call_id, "tool.completed", {
                **meta, "status": "succeeded", "duration_ms": duration_ms, "result_summary": summarize_tool_payload(safe_res),
            })
            return json.dumps(safe_res, ensure_ascii=False)[:6000]
        except Exception as exc:  # noqa: BLE001
            duration_ms = max(0, round((time.perf_counter() - started) * 1000))
            ev_type, err_code, err_msg = classify_tool_error(exc)
            emit_terminal_tool_event(on_event, state["emitted_ids"], call_id, ev_type, {
                **meta, "status": "timeout" if ev_type == "tool.timeout" else "failed",
                "duration_ms": duration_ms, "error_code": err_code, "error_message": err_msg,
            })
            return json.dumps({"error": err_msg, "error_code": err_code}, ensure_ascii=False)

    _tool_fn.__name__ = tool_name
    return _tool_fn


def build_supervisor_readonly_toolset(
    db: Session,
    project_id: int,
    user: AuthContext | Any,
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    *,
    max_tool_calls: int = 12,
) -> FunctionToolset[Any]:
    """构建严格按项目与 RBAC 鉴权的 Supervisor 只读分页发现与详情工具集。"""
    auth = _normalize_auth(user)
    resolve_project_context(db, auth, project_id, min_role="viewer")
    handlers = _make_readonly_handlers(db, auth, project_id)
    state: dict[str, Any] = {"calls": 0, "emitted_ids": set()}
    toolset: FunctionToolset[Any] = FunctionToolset()
    toolset._emits_live_tool_events = on_event is not None  # type: ignore[attr-defined]
    for name, desc, schema in _TOOL_SPECS:
        toolset.add_tool(
            Tool.from_schema(
                function=_wrap_readonly_tool(name, handlers[name], on_event=on_event, state=state, max_tool_calls=max(1, int(max_tool_calls))),
                name=name,
                description=desc,
                json_schema=schema,
                takes_ctx=True,
                sequential=True,
            )
        )
    return toolset
