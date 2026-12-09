"""Supervisor 专用只读、四层白名单交集鉴权与项目/RBAC 强隔离的分页发现工具集。

安全红线：
- 发现阶段与每次调用阶段统一执行：Agent/Team allowlist ∩ 用户项目权限 ∩ 项目范围 ∩ 本地只读策略；
- 空交集保持空（零工具暴露）；缺失配置按显式策略处理；严禁写操作、密钥、任意 SQL/文件系统/Shell；
- 全量工具为有界只读查询（page_size <= 50）并受调用次数与时间上限约束，输出强制脱敏。
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable, Iterable
from typing import Any, Literal

from pydantic_ai import RunContext
from pydantic_ai.tools import Tool
from pydantic_ai.toolsets import FunctionToolset
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import PROJECT_ROLE_RANK, AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data
from app.modules.agents.models import AgentConfig
from app.modules.agents.tool_registry import (
    build_tool_event_meta,
    classify_tool_error,
    emit_live_tool_event,
    emit_terminal_tool_event,
    summarize_tool_payload,
)
from app.modules.agents.workspace_models import AgentTeam
from app.modules.api_testing.models import ApiCollection, ApiDefinition
from app.modules.api_testing.service import ApiTestingService
from app.modules.defects.defect_service import DefectService
from app.modules.defects.models import Defect
from app.modules.execution.models import Job
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import Project
from app.modules.projects.service import ProjectService
from app.modules.reports.models import Report
from app.modules.reports.report_service import ReportService
from app.modules.test_management.asset_models import TestCaseExecutionLink
from app.modules.test_management.models import BusinessScenario, TestCase, TestPoint, TestRequirement, TestSuite
from app.modules.test_management.services.case_evidence_service import CaseEvidenceService
from app.modules.test_management.services.case_service import CaseService
from app.modules.test_management.services.point_service import PointService
from app.modules.test_management.services.requirement_coverage_service import RequirementCoverageService
from app.modules.test_management.services.requirement_service import RequirementService
from app.modules.test_management.services.scenario_service import ScenarioService

MAX_PAGE_SIZE = 50
DEFAULT_PAGE_SIZE = 20
DEFAULT_MAX_TOOL_CALLS = 12
DEFAULT_MAX_DURATION_SECONDS = 30.0

SUPERVISOR_READONLY_TOOL_NAMES: tuple[str, ...] = (
    "query_project", "get_project_coverage", "list_api_collections", "query_apis",
    "get_api_definition", "query_test_cases", "get_test_case_detail", "query_requirements",
    "query_test_points", "query_scenarios", "query_defects", "query_reports",
    "list_jobs", "get_run_results",
)
_LOCAL_READONLY_SET = frozenset(SUPERVISOR_READONLY_TOOL_NAMES)


def _normalize_auth(user: AuthContext | Any) -> AuthContext:
    if isinstance(user, AuthContext):
        return user
    uid = getattr(user, "user_id", None) or getattr(user, "id", None)
    if uid is None:
        raise AppError(401, "INVALID_USER_CONTEXT", "缺少有效的用户鉴权上下文")
    return AuthContext(user_id=int(uid), username=str(getattr(user, "username", "") or ""), is_admin=bool(getattr(user, "is_admin", False)))


def _clamp_paging(args: dict[str, Any]) -> tuple[int, int]:
    page = max(1, int(args.get("page") or 1))
    raw_size = args.get("page_size") if args.get("page_size") is not None else args.get("limit", DEFAULT_PAGE_SIZE)
    return page, min(max(1, int(raw_size or DEFAULT_PAGE_SIZE)), MAX_PAGE_SIZE)


def _paged_envelope(items: list[dict[str, Any]], total: int, page: int, page_size: int) -> dict[str, Any]:
    return {"total": int(total), "page": page, "page_size": page_size, "has_more": page * page_size < int(total), "items": items, "untrusted_data": True}


def _apply_policy_dict(allowed: set[str], policy: Any, effective_role: str) -> None:
    """对策略字典中的白名单、黑名单与角色门槛收紧允许集合（只减不增）。"""
    if not isinstance(policy, dict):
        return
    for key in ("allowed_tools", "readonly_tool_allowlist", "supervisor_allowed_tools"):
        if key in policy and policy[key] is not None:
            allowed.intersection_update({str(t) for t in policy[key]})
    if isinstance(policy.get("denied_tools"), list):
        allowed.difference_update({str(t) for t in policy["denied_tools"]})
    if isinstance(policy.get("tool_min_roles"), dict):
        user_rank = PROJECT_ROLE_RANK.get(effective_role, 0)
        for name, required_role in policy["tool_min_roles"].items():
            if user_rank < PROJECT_ROLE_RANK.get(str(required_role), 99):
                allowed.discard(str(name))


def _resolve_live_agent_and_team(
    db: Session, project_id: int, agent_cfg: Any | None, team_snapshot: dict[str, Any] | None
) -> tuple[AgentConfig | None, AgentTeam | None, bool]:
    """实时从数据库复核 AgentConfig 与 AgentTeam 状态，防止缓存或过期快照绕过禁用/收紧。"""
    agent_id = getattr(agent_cfg, "id", None) if agent_cfg is not None else None
    if agent_id is None and isinstance(team_snapshot, dict):
        agent_id = team_snapshot.get("supervisor_agent_id")
    live_agent: AgentConfig | None = None
    if agent_id is not None:
        live_agent = db.scalar(
            select(AgentConfig).where(AgentConfig.id == int(agent_id), AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None)).execution_options(populate_existing=True)
        )
        if live_agent is None or not live_agent.enabled:
            return None, None, False
    elif agent_cfg is not None:
        if getattr(agent_cfg, "project_id", project_id) != project_id or not getattr(agent_cfg, "enabled", True):
            return None, None, False
        live_agent = agent_cfg

    live_team: AgentTeam | None = None
    if isinstance(team_snapshot, dict):
        if team_snapshot.get("enabled") is False:
            return None, None, False
        if (tid := team_snapshot.get("team_id")) is not None:
            live_team = db.scalar(
                select(AgentTeam).where(AgentTeam.id == int(tid), AgentTeam.project_id == project_id, AgentTeam.deleted_at.is_(None)).execution_options(populate_existing=True)
            )
            if live_team is None or not live_team.enabled:
                return None, None, False
    return live_agent, live_team, True


def resolve_effective_supervisor_tools(
    db: Session, user: AuthContext | Any, project_id: int, *,
    agent_cfg: AgentConfig | Any | None = None, team_snapshot: dict[str, Any] | None = None,
    allowed_tools: Iterable[str] | None = None, local_policy_tools: Iterable[str] | None = None,
    missing_config_policy: Literal["readonly_default", "deny_all"] = "readonly_default",
) -> tuple[list[str], str]:
    """沿完整解析链路计算 Agent/Team allowlist ∩ 用户项目权限 ∩ 项目范围 ∩ 本地策略交集。"""
    auth = _normalize_auth(user)
    proj_state = db.execute(select(Project.deleted_at, Project.archived_at).where(Project.id == project_id)).first()
    if proj_state is None or proj_state[0] is not None or (proj_state[1] is not None and not auth.is_admin):
        raise AppError(404, "PROJECT_NOT_FOUND", "项目不存在或已归档")
    ctx = resolve_project_context(db, auth, project_id, min_role="viewer")

    allowed: set[str] = set(_LOCAL_READONLY_SET)
    if local_policy_tools is not None:
        allowed.intersection_update({str(t) for t in local_policy_tools})

    has_config = agent_cfg is not None or team_snapshot is not None
    if not has_config and allowed_tools is None:
        return ([], ctx.effective_role) if missing_config_policy == "deny_all" else ([n for n in SUPERVISOR_READONLY_TOOL_NAMES if n in allowed], ctx.effective_role)

    live_agent, live_team, active = _resolve_live_agent_and_team(db, project_id, agent_cfg, team_snapshot)
    if not active or (has_config and live_agent is None and missing_config_policy == "deny_all"):
        return [], ctx.effective_role
    if live_agent is not None:
        allowed.intersection_update({str(t) for t in (getattr(live_agent, "allowed_tools", None) or [])})
        _apply_policy_dict(allowed, getattr(live_agent, "execution_policy_json", None), ctx.effective_role)

    if isinstance(team_snapshot, dict):
        agents_snap = team_snapshot.get("agents") or {}
        sup_id = getattr(live_agent, "id", None) or team_snapshot.get("supervisor_agent_id")
        if sup_id is not None and str(sup_id) in agents_snap and agents_snap[str(sup_id)].get("allowed_tools") is not None:
            allowed.intersection_update({str(t) for t in agents_snap[str(sup_id)]["allowed_tools"]})
        for pol in (team_snapshot, team_snapshot.get("approval_rules_json"), (team_snapshot.get("role_model_policies_json") or {}).get("supervisor")):
            _apply_policy_dict(allowed, pol, ctx.effective_role)
    if live_team is not None:
        _apply_policy_dict(allowed, live_team.approval_rules_json, ctx.effective_role)
        _apply_policy_dict(allowed, (live_team.role_model_policies_json or {}).get("supervisor"), ctx.effective_role)
    if allowed_tools is not None:
        allowed.intersection_update({str(t) for t in allowed_tools})
    return [n for n in SUPERVISOR_READONLY_TOOL_NAMES if n in allowed], ctx.effective_role


def _count_project_assets(db: Session, project_id: int) -> dict[str, int]:
    soft_models: tuple[tuple[str, Any], ...] = (
        ("api_definitions", ApiDefinition), ("test_cases", TestCase), ("requirements", TestRequirement),
        ("test_points", TestPoint), ("scenarios", BusinessScenario), ("defects", Defect), ("reports", Report),
    )
    counts = {k: int(db.scalar(select(func.count(m.id)).where(m.project_id == project_id, m.deleted_at.is_(None))) or 0) for k, m in soft_models}
    counts["api_collections"] = int(db.scalar(select(func.count(ApiCollection.id)).where(ApiCollection.project_id == project_id)) or 0)
    counts["jobs"] = int(db.scalar(select(func.count(Job.id)).where(Job.project_id == project_id)) or 0)
    return counts


def _compute_api_binding_coverage(db: Session, project_id: int) -> dict[str, Any]:
    """统计当前项目活跃接口的用例关联覆盖率（严格项目隔离，复用权威主关联与执行绑定表）。"""
    total_apis = int(db.scalar(select(func.count(ApiDefinition.id)).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None))) or 0)
    primary_ids = select(TestCase.api_definition_id).where(
        TestCase.project_id == project_id, TestCase.deleted_at.is_(None), TestCase.archived_at.is_(None), TestCase.api_definition_id.is_not(None)
    )
    link_ids = select(TestCaseExecutionLink.asset_id).join(TestCase, TestCase.id == TestCaseExecutionLink.case_id).where(
        TestCaseExecutionLink.project_id == project_id, TestCaseExecutionLink.asset_type == "api_definition",
        TestCaseExecutionLink.status == "active", TestCase.project_id == project_id, TestCase.deleted_at.is_(None), TestCase.archived_at.is_(None),
    )
    covered = int(db.scalar(select(func.count(ApiDefinition.id)).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None), or_(ApiDefinition.id.in_(primary_ids), ApiDefinition.id.in_(link_ids)))) or 0)
    return {"total_apis": total_apis, "covered_apis": covered, "api_case_coverage_rate": round((covered / total_apis) * 100, 2) if total_apis else None}


def _make_api_and_case_handlers(db: Session, auth: AuthContext, project_id: int) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    def query_project(_args: dict[str, Any]) -> dict[str, Any]:
        return {"project": ProjectService.get_project(db, auth, project_id).model_dump(mode="json"), "asset_counts": _count_project_assets(db, project_id), "untrusted_data": True}

    def get_project_coverage(args: dict[str, Any]) -> dict[str, Any]:
        days = max(1, min(int(args.get("days") or 30), 365))
        env_id = int(args["environment_id"]) if args.get("environment_id") is not None else None
        req_cov = RequirementCoverageService.get_coverage(db, auth, project_id, days=days, environment_id=env_id)
        req_dict = req_cov.model_dump(mode="json", exclude={"rows"})
        req_dict.update({"rows_total": len(req_cov.rows), "rows_truncated": len(req_cov.rows) > 20, "rows": [r.model_dump(mode="json") for r in req_cov.rows[:20]]})
        return {
            "window_days": days, "environment_id": env_id, "api_coverage": _compute_api_binding_coverage(db, project_id),
            "requirement_coverage": req_dict,
            "execution_coverage": CaseEvidenceService.execution_coverage(db, auth, project_id, days=days, environment_id=env_id),
            "untrusted_data": True,
        }

    def list_api_collections(_args: dict[str, Any]) -> dict[str, Any]:
        cols = ApiTestingService.list_collections(db, auth, project_id)
        counts = dict(db.execute(select(ApiDefinition.collection_id, func.count(ApiDefinition.id)).where(ApiDefinition.project_id == project_id, ApiDefinition.deleted_at.is_(None)).group_by(ApiDefinition.collection_id)).all())
        items = [{"id": c.id, "parent_id": c.parent_id, "name": c.name, "api_count": int(counts.get(c.id, 0))} for c in cols]
        return {"total": len(items), "uncategorized_api_count": int(counts.get(None, 0)), "items": items, "untrusted_data": True}

    def query_apis(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        col_id = args.get("collection_id")
        if col_id is not None and db.scalar(select(ApiCollection.id).where(ApiCollection.id == int(col_id), ApiCollection.project_id == project_id)) is None:
            raise AppError(404, "COLLECTION_NOT_FOUND", f"当前项目下不存在接口目录 #{col_id}")
        res = ApiTestingService.list_definitions(db, auth, project_id, page=page, page_size=page_size, collection_id=int(col_id) if col_id is not None else None, method=args.get("method"), keyword=args.get("keyword"))
        return _paged_envelope([{"id": a.id, "collection_id": a.collection_id, "method": a.method, "path": a.path, "name": a.name, "version": a.version} for a in res.items], res.total, page, page_size)

    def get_api_definition(args: dict[str, Any]) -> dict[str, Any]:
        return {**ApiTestingService.get_definition(db, auth, project_id, int(args["api_id"])).model_dump(mode="json"), "untrusted_data": True}

    def query_test_cases(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        suite_id = args.get("suite_id")
        if suite_id is not None and db.scalar(select(TestSuite.id).where(TestSuite.id == int(suite_id), TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None))) is None:
            raise AppError(404, "SUITE_NOT_FOUND", f"当前项目下不存在测试套件 #{suite_id}")
        res = CaseService.list_cases(db, auth, project_id, page=page, page_size=page_size, suite_id=int(suite_id) if suite_id is not None else None, keyword=args.get("keyword"), case_type=args.get("case_type"), priority=args.get("priority"), review_status=args.get("review_status"))
        return _paged_envelope([{"id": c.id, "title": c.title, "case_type": c.case_type, "priority": c.priority, "review_status": c.review_status, "suite_id": c.suite_id, "version": c.version} for c in res.items], res.total, page, page_size)

    def get_test_case_detail(args: dict[str, Any]) -> dict[str, Any]:
        row = CaseService.get_case(db, auth, project_id, int(args["case_id"]))
        return {"id": row.id, "title": row.title, "case_type": row.case_type, "priority": row.priority, "review_status": row.review_status, "preconditions": row.preconditions, "steps": row.steps, "expected_result": row.expected_result, "api_definition_id": row.api_definition_id, "requirement_id": row.requirement_id, "version": row.version, "untrusted_data": True}

    return {"query_project": query_project, "get_project_coverage": get_project_coverage, "list_api_collections": list_api_collections, "query_apis": query_apis, "get_api_definition": get_api_definition, "query_test_cases": query_test_cases, "get_test_case_detail": get_test_case_detail}


def _make_requirement_and_exec_handlers(db: Session, auth: AuthContext, project_id: int) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    def query_requirements(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        res = RequirementService.list_requirements(db, auth, project_id, page=page, page_size=page_size, keyword=args.get("keyword"), status=args.get("status"), priority=args.get("priority"))
        return _paged_envelope([{"id": r.id, "code": r.code, "title": r.title, "priority": r.priority, "status": r.status} for r in res.items], res.total, page, page_size)

    def query_test_points(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        req_id = args.get("requirement_id")
        res = PointService.list_points(db, auth, project_id, page=page, page_size=page_size, requirement_id=int(req_id) if req_id is not None else None, keyword=args.get("keyword"))
        return _paged_envelope([{"id": p.id, "requirement_id": p.requirement_id, "title": p.title, "category": p.category, "priority": p.priority, "review_status": p.review_status} for p in res.items], res.total, page, page_size)

    def query_scenarios(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        kw = str(args.get("keyword") or "").strip().lower()
        filtered = [s for s in ScenarioService.list_scenarios(db, auth, project_id) if not kw or kw in s.name.lower() or kw in (s.description or "").lower()]
        start = (page - 1) * page_size
        return _paged_envelope([{"id": s.id, "name": s.name, "version": s.version, "step_count": len(s.steps or [])} for s in filtered[start : start + page_size]], len(filtered), page, page_size)

    def query_defects(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        res = DefectService.list_defects(db, auth, project_id, page=page, page_size=page_size, status_filter=args.get("status"), severity=args.get("severity"), priority=args.get("priority"), keyword=args.get("keyword"))
        return _paged_envelope([{"id": d.id, "defect_key": d.defect_key, "title": d.title, "severity": d.severity, "priority": d.priority, "status": d.status} for d in res.items], res.total, page, page_size)

    def query_reports(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        res = ReportService.list_reports(db, auth, project_id, page=page, page_size=page_size)
        return _paged_envelope([{"id": r.id, "title": r.title, "report_type": r.report_type, "run_id": r.run_id, "summary": r.summary_json} for r in res.items], res.total, page, page_size)

    def list_jobs(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        res = ExecutionService.list_jobs(db, auth, project_id, page=page, page_size=page_size, status=args.get("status"))
        return _paged_envelope([{"id": j.id, "job_type": j.job_type, "status": j.status, "phase": j.phase, "progress": j.progress} for j in res.items], res.total, page, page_size)

    def get_run_results(args: dict[str, Any]) -> dict[str, Any]:
        page, page_size = _clamp_paging(args)
        rows = ExecutionService.list_results(db, auth, project_id, int(args["run_id"]))
        start = (page - 1) * page_size
        return _paged_envelope([r.model_dump(mode="json") for r in rows[start : start + page_size]], len(rows), page, page_size)

    return {
        "query_requirements": query_requirements, "query_test_points": query_test_points, "query_scenarios": query_scenarios,
        "query_defects": query_defects, "query_reports": query_reports, "list_jobs": list_jobs, "get_run_results": get_run_results,
    }


def _paged_schema(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": {**props, "page": {"type": "integer", "default": 1}, "page_size": {"type": "integer", "default": 20}}}
    if required:
        schema["required"] = required
    return schema


_TOOL_SPECS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    ("query_project", "查询当前项目概览与各类业务资产精确统计数量（只读）", {"type": "object", "properties": {}}),
    ("get_project_coverage", "汇总当前项目需求、测试点、接口绑定与用例执行验证覆盖率（只读）", {"type": "object", "properties": {"days": {"type": "integer", "default": 30}, "environment_id": {"type": "integer"}}}),
    ("list_api_collections", "列出当前项目接口目录树及各目录接口数量（只读）", {"type": "object", "properties": {}}),
    ("query_apis", "分页查询当前项目接口定义列表，支持按目录、方法、关键字筛选（只读）", _paged_schema({"collection_id": {"type": "integer"}, "method": {"type": "string"}, "keyword": {"type": "string"}})),
    ("get_api_definition", "获取当前项目指定接口的完整契约定义（只读）", {"type": "object", "properties": {"api_id": {"type": "integer"}}, "required": ["api_id"]}),
    ("query_test_cases", "分页查询当前项目测试用例列表（只读）", _paged_schema({"suite_id": {"type": "integer"}, "keyword": {"type": "string"}, "case_type": {"type": "string"}, "priority": {"type": "string"}, "review_status": {"type": "string"}})),
    ("get_test_case_detail", "获取当前项目指定测试用例的完整详情（只读）", {"type": "object", "properties": {"case_id": {"type": "integer"}}, "required": ["case_id"]}),
    ("query_requirements", "分页查询当前项目测试需求列表（只读）", _paged_schema({"keyword": {"type": "string"}, "status": {"type": "string"}, "priority": {"type": "string"}})),
    ("query_test_points", "分页查询当前项目测试点列表（只读）", _paged_schema({"requirement_id": {"type": "integer"}, "keyword": {"type": "string"}})),
    ("query_scenarios", "分页查询当前项目业务场景列表（只读）", _paged_schema({"keyword": {"type": "string"}})),
    ("query_defects", "分页查询当前项目缺陷列表（只读）", _paged_schema({"status": {"type": "string"}, "severity": {"type": "string"}, "priority": {"type": "string"}, "keyword": {"type": "string"}})),
    ("query_reports", "分页查询当前项目测试报告列表（只读）", _paged_schema({})),
    ("list_jobs", "分页查询当前项目异步执行任务状态列表（只读）", _paged_schema({"status": {"type": "string"}})),
    ("get_run_results", "分页查询当前项目指定 TestRun 的测试结果详情（只读）", _paged_schema({"run_id": {"type": "integer"}}, ["run_id"])),
)


def _wrap_readonly_tool(
    tool_name: str, handler: Callable[[dict[str, Any]], dict[str, Any]], *,
    recheck_authz: Callable[[str], None], on_event: Callable[[str, dict[str, Any]], None] | None,
    state: dict[str, Any], max_tool_calls: int,
):
    def _tool_fn(ctx: RunContext[Any], **kwargs: Any) -> str:
        if state["calls"] >= max_tool_calls:
            return json.dumps({"error": "已达到单轮只读查询工具调用次数上限", "error_code": "READONLY_TOOL_LIMIT"}, ensure_ascii=False)
        call_id = str(getattr(ctx, "tool_call_id", "") or "").strip() or f"sup_{tool_name}_{uuid.uuid4().hex[:8]}"
        meta = build_tool_event_meta(call_id=call_id, tool_name=tool_name, tool_source="platform", approval_state="not_required")
        started = time.perf_counter()
        if time.monotonic() > state["deadline"]:
            emit_terminal_tool_event(on_event, state["emitted_ids"], call_id, "tool.timeout", {**meta, "status": "timeout", "duration_ms": 0, "error_code": "READONLY_TOOL_TIMEOUT", "error_message": "已超过单轮只读工具时间上限"})
            return json.dumps({"error": "已超过单轮只读工具时间上限", "error_code": "READONLY_TOOL_TIMEOUT"}, ensure_ascii=False)
        state["calls"] += 1
        emit_live_tool_event(on_event, "tool.started", {**meta, "args_summary": summarize_tool_payload(kwargs)})
        try:
            recheck_authz(tool_name)
            safe_res = redact_sensitive_data(handler(kwargs), max_depth=12)
            duration_ms = max(0, round((time.perf_counter() - started) * 1000))
            emit_terminal_tool_event(on_event, state["emitted_ids"], call_id, "tool.completed", {**meta, "status": "succeeded", "duration_ms": duration_ms, "result_summary": summarize_tool_payload(safe_res)})
            return json.dumps(safe_res, ensure_ascii=False)[:6000]
        except Exception as exc:  # noqa: BLE001
            duration_ms = max(0, round((time.perf_counter() - started) * 1000))
            ev_type, err_code, err_msg = classify_tool_error(exc)
            emit_terminal_tool_event(on_event, state["emitted_ids"], call_id, ev_type, {**meta, "status": "timeout" if ev_type == "tool.timeout" else "failed", "duration_ms": duration_ms, "error_code": err_code, "error_message": err_msg})
            return json.dumps({"error": err_msg, "error_code": err_code}, ensure_ascii=False)

    _tool_fn.__name__ = tool_name
    return _tool_fn


def build_supervisor_readonly_toolset(
    db: Session, project_id: int, user: AuthContext | Any,
    on_event: Callable[[str, dict[str, Any]], None] | None = None, *,
    max_tool_calls: int | None = None, max_duration_seconds: float | None = None,
    agent_cfg: AgentConfig | Any | None = None, team_snapshot: dict[str, Any] | None = None,
    allowed_tools: Iterable[str] | None = None, local_policy_tools: Iterable[str] | None = None,
    missing_config_policy: Literal["readonly_default", "deny_all"] = "readonly_default",
) -> FunctionToolset[Any]:
    """构建按四层交集鉴权且每次调用实时复核的 Supervisor 只读工具集（空交集返回零工具）。"""
    auth = _normalize_auth(user)
    effective_names, _ = resolve_effective_supervisor_tools(
        db, auth, project_id, agent_cfg=agent_cfg, team_snapshot=team_snapshot,
        allowed_tools=allowed_tools, local_policy_tools=local_policy_tools, missing_config_policy=missing_config_policy,
    )
    toolset: FunctionToolset[Any] = FunctionToolset()
    toolset._emits_live_tool_events = on_event is not None  # type: ignore[attr-defined]
    if not effective_names:
        return toolset

    def _recheck_authz(tool_name: str) -> None:
        latest, _ = resolve_effective_supervisor_tools(
            db, auth, project_id, agent_cfg=agent_cfg, team_snapshot=team_snapshot,
            allowed_tools=allowed_tools, local_policy_tools=local_policy_tools, missing_config_policy=missing_config_policy,
        )
        if tool_name not in latest:
            raise AppError(403, "TOOL_NOT_ALLOWED", f"当前权限或工具白名单策略不允许调用只读工具 {tool_name}")

    handlers = {**_make_api_and_case_handlers(db, auth, project_id), **_make_requirement_and_exec_handlers(db, auth, project_id)}
    cfg_calls = int(getattr(agent_cfg, "max_tool_calls", DEFAULT_MAX_TOOL_CALLS) or DEFAULT_MAX_TOOL_CALLS)
    call_cap = max(1, int(max_tool_calls if max_tool_calls is not None else min(DEFAULT_MAX_TOOL_CALLS, cfg_calls)))
    cfg_dur = float(getattr(agent_cfg, "timeout_seconds", DEFAULT_MAX_DURATION_SECONDS) or DEFAULT_MAX_DURATION_SECONDS)
    dur_cap = max(1.0, float(max_duration_seconds if max_duration_seconds is not None else min(DEFAULT_MAX_DURATION_SECONDS, cfg_dur)))
    state: dict[str, Any] = {"calls": 0, "emitted_ids": set(), "deadline": time.monotonic() + dur_cap}
    allowed_set = set(effective_names)
    for name, desc, schema in _TOOL_SPECS:
        if name in allowed_set:
            fn = _wrap_readonly_tool(name, handlers[name], recheck_authz=_recheck_authz, on_event=on_event, state=state, max_tool_calls=call_cap)
            toolset.add_tool(Tool.from_schema(function=fn, name=name, description=desc, json_schema=schema, takes_ctx=True, sequential=True))
    return toolset
