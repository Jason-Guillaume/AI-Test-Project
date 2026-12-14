"""统一平台原生工具注册及治理体系。

所有平台原生工具均具备：
- 稳定工具名称、业务描述、参数 JSON Schema、返回契约、权限要求、副作用声明、超时、审批规则与执行审计日志；
- 100% 调用现有业务模块公开服务，绝不另建接口执行器、测试执行器或报告引擎。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jsonschema
from sqlalchemy.orm import Session

from app.core.deps import PROJECT_ROLE_RANK, AuthContext, require_project_role
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data, redact_sensitive_text
from app.modules.agents.models import ToolExecutionLog
from app.modules.agents.platform_tool_handlers import (
    handle_analyze_project_build,
    handle_cancel_local_pipeline,
    handle_create_business_scenario,
    handle_create_case_draft,
    handle_create_defect_draft,
    handle_create_local_pipeline_draft,
    handle_debug_api,
    handle_execute_business_scenario,
    handle_execute_local_pipeline,
    handle_execute_suite,
    handle_generate_test_data,
    handle_generate_test_points,
    handle_get_api_definition,
    handle_get_project,
    handle_get_run_results,
    handle_inspect_workspace,
    handle_list_apis,
    handle_list_jobs,
    handle_list_reports,
    handle_list_test_cases,
    handle_load_skill_content,
    handle_publish_local_pipeline,
    handle_query_pipeline_artifacts,
    handle_read_pipeline_logs,
    handle_search_knowledge,
    handle_validate_local_pipeline,
)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    category: str
    description: str
    json_schema: dict[str, Any]
    return_contract: dict[str, Any]
    permission: str  # viewer / tester / owner
    risk_level: str  # low / medium / high
    has_side_effects: bool
    requires_approval: bool
    timeout_seconds: int
    handler: Callable[[Session, AuthContext, int, dict[str, Any]], dict[str, Any]]


# 实时工具事件摘要体积上限（契约要求 args_summary / result_summary 脱敏且 <= 2 KB）
MAX_TOOL_SUMMARY_BYTES = 2048


def summarize_tool_payload(value: Any, *, max_bytes: int = MAX_TOOL_SUMMARY_BYTES) -> dict[str, Any]:
    """将工具入参或返回结果脱敏并裁剪至字节上限内的字典摘要，避免事件载荷过大或泄露凭据。"""
    safe = redact_sensitive_data(value, max_depth=12)
    payload: dict[str, Any] = safe if isinstance(safe, dict) else {"value": safe}
    encoded = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    if len(encoded) <= max_bytes:
        return payload

    # 超出体积上限时返回结构化截断摘要，严格保证序列化后 UTF-8 字节数 <= max_bytes
    raw_text = encoded.decode("utf-8", errors="ignore")
    envelope_overhead = 128
    budget_bytes = max(64, max_bytes - envelope_overhead)
    preview = raw_text[:budget_bytes]
    while len(preview.encode("utf-8")) > budget_bytes and preview:
        preview = preview[: max(1, len(preview) * 3 // 4)]
    result = {
        "_truncated": True,
        "_original_bytes": len(encoded),
        "preview": preview,
    }
    while len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > max_bytes and len(result["preview"]) > 16:
        result["preview"] = result["preview"][: len(result["preview"]) // 2]
    return result


def classify_tool_error(exc: Exception) -> tuple[str, str, str]:
    """区分工具超时与普通失败，返回 (event_type, error_code, redacted_message)。"""
    raw_msg = exc.message if isinstance(exc, AppError) else str(exc)
    safe_msg = redact_sensitive_text(raw_msg or type(exc).__name__)[:1000]
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "tool.timeout", "TOOL_TIMEOUT", safe_msg or "工具执行超时"
    if isinstance(exc, AppError):
        if exc.status_code == 504 or "TIMEOUT" in (exc.code or "").upper():
            return "tool.timeout", exc.code or "TOOL_TIMEOUT", safe_msg
        return "tool.failed", exc.code or "TOOL_EXECUTION_FAILED", safe_msg
    if isinstance(exc, jsonschema.ValidationError):
        return "tool.failed", "TOOL_ARGS_INVALID", safe_msg
    return "tool.failed", type(exc).__name__.upper(), safe_msg


def emit_live_tool_event(
    on_event: Callable[[str, dict[str, Any]], None] | None,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    """触发实时事件回调（无回调时静默跳过）。"""
    if on_event is not None:
        on_event(event_type, payload)


def build_tool_event_meta(
    *,
    call_id: str,
    tool_name: str,
    tool_source: str,
    approval_state: str,
    operation_id: str = "",
    mcp_server_id: int | None = None,
    attempt_id: str | None = None,
) -> dict[str, Any]:
    """构建统一工具事件公共元数据字段。"""
    base: dict[str, Any] = {
        "call_id": call_id,
        "tool_name": tool_name,
        "tool_source": tool_source,
        "approval_state": approval_state,
        "operation_id": operation_id,
    }
    if mcp_server_id is not None:
        base["mcp_server_id"] = mcp_server_id
    if attempt_id:
        base["attempt_id"] = attempt_id
    return base


def emit_terminal_tool_event(
    on_event: Callable[[str, dict[str, Any]], None] | None,
    emitted_ids: set[str],
    call_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> bool:
    """每个 call_id 仅发射一次终态工具事件（completed / failed / timeout），杜绝重复事件。"""
    if call_id in emitted_ids:
        return False
    emitted_ids.add(call_id)
    emit_live_tool_event(on_event, event_type, payload)
    return on_event is not None


def compute_args_hash(tool_name: str, args: dict[str, Any]) -> str:
    canonical = json.dumps({"tool": tool_name, "args": args}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def record_tool_execution_log(
    db: Session,
    *,
    project_id: int,
    user_id: int | None,
    tool_name: str,
    args: dict[str, Any],
    status: str,
    duration_ms: int = 0,
    error_message: str = "",
    session_id: int | None = None,
    tool_source: str = "platform",
    mcp_server_id: int | None = None,
    approval_id: int | None = None,
    operation_id: str = "",
    trace_id: str = "",
) -> ToolExecutionLog:
    """持久化工具执行审计日志（对嵌套敏感字段做完整脱敏）。"""
    safe_args = summarize_tool_payload(args or {}, max_bytes=MAX_TOOL_SUMMARY_BYTES)
    log = ToolExecutionLog(
        project_id=project_id,
        session_id=session_id,
        user_id=user_id,
        tool_source=tool_source,
        mcp_server_id=mcp_server_id,
        tool_name=tool_name,
        args_summary=safe_args,
        status=status,
        duration_ms=duration_ms,
        error_message=redact_sensitive_text(error_message)[:1000],
        approval_id=approval_id,
        operation_id=operation_id[:64],
        trace_id=trace_id,
    )
    db.add(log)
    db.flush()
    return log


def execute_platform_tool(
    db: Session,
    auth: AuthContext,
    project_id: int,
    tool_name: str,
    args: dict[str, Any],
    *,
    session_id: int | None = None,
    approval_id: int | None = None,
    operation_id: str = "",
    trace_id: str = "",
) -> dict[str, Any]:
    """受控执行平台工具：强制校验后端 RBAC 权限、记录执行耗时与审计日志。"""
    spec = PLATFORM_TOOLS.get(tool_name)
    if spec is None:
        raise AppError(404, "TOOL_NOT_FOUND", f"平台工具 {tool_name} 不存在")
    _, role = require_project_role(db, auth, project_id, min_role=spec.permission)
    if PROJECT_ROLE_RANK.get(role, 0) < PROJECT_ROLE_RANK.get(spec.permission, 99):
        raise AppError(403, "TOOL_PERMISSION_DENIED", f"当前角色 ({role}) 无权执行工具 {tool_name}")

    start = time.perf_counter()
    try:
        result = spec.handler(db, auth, project_id, args)
        elapsed_ms = max(0, round((time.perf_counter() - start) * 1000))
        record_tool_execution_log(
            db,
            project_id=project_id,
            user_id=auth.user_id,
            tool_name=tool_name,
            args=args,
            status="succeeded",
            duration_ms=elapsed_ms,
            session_id=session_id,
            approval_id=approval_id,
            operation_id=operation_id,
            trace_id=trace_id,
        )
        return result
    except Exception as exc:  # noqa: BLE001
        elapsed_ms = max(0, round((time.perf_counter() - start) * 1000))
        ev_type, _, safe_err = classify_tool_error(exc)
        record_tool_execution_log(
            db,
            project_id=project_id,
            user_id=auth.user_id,
            tool_name=tool_name,
            args=args,
            status="timeout" if ev_type == "tool.timeout" else "failed",
            duration_ms=elapsed_ms,
            error_message=safe_err,
            session_id=session_id,
            approval_id=approval_id,
            operation_id=operation_id,
            trace_id=trace_id,
        )
        raise


PLATFORM_TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in [
        ToolSpec("query_project", "project", "查询当前项目基础信息", {"type": "object", "properties": {}}, {"type": "object", "properties": {"id": {"type": "integer"}, "name": {"type": "string"}}}, "viewer", "low", False, False, 10, handle_get_project),
        ToolSpec("query_apis", "api_testing", "按关键字查询当前项目接口列表", {"type": "object", "properties": {"keyword": {"type": "string"}, "limit": {"type": "integer", "default": 10}}}, {"type": "object", "properties": {"total": {"type": "integer"}, "items": {"type": "array"}}}, "viewer", "low", False, False, 10, handle_list_apis),
        ToolSpec("get_api_definition", "api_testing", "获取指定接口的完整契约定义", {"type": "object", "properties": {"api_id": {"type": "integer"}}, "required": ["api_id"]}, {"type": "object"}, "viewer", "low", False, False, 10, handle_get_api_definition),
        ToolSpec("debug_api", "api_testing", "调用平台唯一受控接口调试服务执行单接口调试", {"type": "object", "properties": {"api_id": {"type": "integer"}, "environment_id": {"type": "integer"}, "headers_override": {"type": "object"}, "query_override": {"type": "object"}, "body_override": {}}, "required": ["api_id"]}, {"type": "object", "properties": {"response_status": {"type": "integer"}}}, "tester", "medium", True, True, 30, handle_debug_api),
        ToolSpec("generate_test_points", "test_management", "根据需求文本生成结构化多维度测试点（不直接落库）", {"type": "object", "properties": {"requirement_text": {"type": "string"}}, "required": ["requirement_text"]}, {"type": "object", "properties": {"test_points": {"type": "array"}, "persisted": {"type": "boolean"}}}, "viewer", "low", False, False, 15, handle_generate_test_points),
        ToolSpec("query_test_cases", "test_management", "查询当前项目测试用例列表", {"type": "object", "properties": {"keyword": {"type": "string"}, "limit": {"type": "integer", "default": 10}}}, {"type": "object"}, "viewer", "low", False, False, 10, handle_list_test_cases),
        ToolSpec("create_test_case_draft", "test_management", "创建待审核的测试用例草稿（不直接通过评审）", {"type": "object", "properties": {"title": {"type": "string"}, "case_type": {"type": "string", "default": "api"}, "priority": {"type": "string", "default": "P2"}, "suite_id": {"type": "integer"}, "api_definition_id": {"type": "integer"}, "preconditions": {"type": "string"}, "expected_result": {"type": "string"}}, "required": ["title"]}, {"type": "object", "properties": {"case_id": {"type": "integer"}, "review_status": {"type": "string"}}}, "tester", "medium", True, True, 15, handle_create_case_draft),
        ToolSpec("create_business_scenario", "test_management", "编排并创建多步骤业务场景草稿", {"type": "object", "properties": {"name": {"type": "string"}, "description": {"type": "string"}, "steps": {"type": "array"}, "input_params": {"type": "object"}}, "required": ["name"]}, {"type": "object"}, "tester", "medium", True, True, 20, handle_create_business_scenario),
        ToolSpec("execute_business_scenario", "test_management", "触发执行指定业务场景（走统一执行体系）", {"type": "object", "properties": {"scenario_id": {"type": "integer"}, "environment_id": {"type": "integer"}}, "required": ["scenario_id"]}, {"type": "object"}, "tester", "high", True, True, 120, handle_execute_business_scenario),
        ToolSpec("execute_test_suite", "test_management", "触发执行指定测试套件（走统一执行体系）", {"type": "object", "properties": {"suite_id": {"type": "integer"}, "environment_id": {"type": "integer"}}, "required": ["suite_id"]}, {"type": "object"}, "tester", "high", True, True, 120, handle_execute_suite),
        ToolSpec("get_run_results", "execution", "获取指定 TestRun 的详细测试结果", {"type": "object", "properties": {"run_id": {"type": "integer"}}, "required": ["run_id"]}, {"type": "object"}, "viewer", "low", False, False, 10, handle_get_run_results),
        ToolSpec("query_reports", "reports", "查询当前项目测试报告列表", {"type": "object", "properties": {"limit": {"type": "integer", "default": 10}}}, {"type": "object"}, "viewer", "low", False, False, 10, handle_list_reports),
        ToolSpec("create_defect_draft", "defects", "创建缺陷草稿（需人工审批确认）", {"type": "object", "properties": {"title": {"type": "string"}, "severity": {"type": "string", "default": "medium"}, "priority": {"type": "string", "default": "P2"}, "reproduction_steps": {"type": "string"}, "linked_run_id": {"type": "integer"}}, "required": ["title"]}, {"type": "object", "properties": {"defect_id": {"type": "integer"}, "defect_key": {"type": "string"}}}, "tester", "medium", True, True, 15, handle_create_defect_draft),
        ToolSpec("generate_test_data", "data_factory", "调用数据工厂白名单工具生成测试数据", {"type": "object", "properties": {"tool_name": {"type": "string", "default": "faker_batch"}, "payload": {"type": "object"}}}, {"type": "object"}, "viewer", "low", False, False, 10, handle_generate_test_data),
        ToolSpec("search_knowledge", "knowledge", "检索当前项目知识库并返回引用来源（标记为不可信数据）", {"type": "object", "properties": {"query": {"type": "string"}, "top_k": {"type": "integer", "default": 3}, "use_summary_routing": {"type": "boolean"}, "summary_trust_policy": {"type": "string", "enum": ["approved_only", "verified_or_approved"]}}, "required": ["query"]}, {"type": "object", "properties": {"hits": {"type": "array"}, "citations": {"type": "array"}, "summary_routing_trace": {"type": "object"}}}, "viewer", "low", False, False, 10, handle_search_knowledge),
        ToolSpec("list_jobs", "execution", "查询当前项目统一异步任务状态", {"type": "object", "properties": {"limit": {"type": "integer", "default": 10}}}, {"type": "object"}, "viewer", "low", False, False, 10, handle_list_jobs),
        ToolSpec("load_skill_content", "skills", "按需加载指定 Skill 正文或参考文档（受 Token 预算约束且不执行附带脚本）", {"type": "object", "properties": {"slug": {"type": "string"}, "resource_path": {"type": "string"}, "max_tokens": {"type": "integer", "minimum": 128, "maximum": 16000}}, "required": ["slug"]}, {"type": "object"}, "viewer", "low", False, False, 10, handle_load_skill_content),
        ToolSpec("inspect_workspace", "local_pipeline", "检查授权工作区目录结构（只读，防路径穿越）", {"type": "object", "properties": {"workspace_path": {"type": "string", "default": "."}}}, {"type": "object"}, "viewer", "low", False, False, 10, handle_inspect_workspace),
        ToolSpec("analyze_project_build", "local_pipeline", "分析授权工作区构建配置并推荐受控阶段（只读）", {"type": "object", "properties": {"workspace_path": {"type": "string", "default": "."}}}, {"type": "object"}, "viewer", "low", False, False, 15, handle_analyze_project_build),
        ToolSpec("create_local_pipeline_draft", "local_pipeline", "生成本地流水线草稿（严禁绑定外部 CI）", {"type": "object", "properties": {"name": {"type": "string"}, "stages": {"type": "array"}, "workspace_path": {"type": "string", "default": "."}}, "required": ["name", "stages"]}, {"type": "object"}, "tester", "medium", True, True, 15, handle_create_local_pipeline_draft),
        ToolSpec("validate_local_pipeline", "local_pipeline", "校验本地流水线阶段与命令白名单安全性", {"type": "object", "properties": {"pipeline_id": {"type": "integer"}}, "required": ["pipeline_id"]}, {"type": "object"}, "viewer", "low", False, False, 15, handle_validate_local_pipeline),
        ToolSpec("publish_local_pipeline", "local_pipeline", "发布已校验的本地流水线（需人工审批）", {"type": "object", "properties": {"pipeline_id": {"type": "integer"}}, "required": ["pipeline_id"]}, {"type": "object"}, "tester", "high", True, True, 15, handle_publish_local_pipeline),
        ToolSpec("execute_local_pipeline", "local_pipeline", "执行已发布的本地受控流水线并生成真实产物（需人工审批）", {"type": "object", "properties": {"pipeline_id": {"type": "integer"}, "branch": {"type": "string", "default": "main"}}, "required": ["pipeline_id"]}, {"type": "object"}, "tester", "high", True, True, 120, handle_execute_local_pipeline),
        ToolSpec("read_pipeline_logs", "local_pipeline", "读取本地流水线执行的真实日志产物", {"type": "object", "properties": {"run_id": {"type": "integer"}}, "required": ["run_id"]}, {"type": "object"}, "viewer", "low", False, False, 10, handle_read_pipeline_logs),
        ToolSpec("cancel_local_pipeline", "local_pipeline", "取消运行中的本地流水线任务（需人工审批）", {"type": "object", "properties": {"run_id": {"type": "integer"}}, "required": ["run_id"]}, {"type": "object"}, "tester", "medium", True, True, 15, handle_cancel_local_pipeline),
        ToolSpec("query_pipeline_artifacts", "local_pipeline", "查询本地流水线生成的真实产物列表", {"type": "object", "properties": {"run_id": {"type": "integer"}}, "required": ["run_id"]}, {"type": "object"}, "viewer", "low", False, False, 10, handle_query_pipeline_artifacts),
    ]
}
