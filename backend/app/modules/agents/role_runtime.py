"""使用已有模型中心和 Pydantic AI 为协作角色运行受限的结构化模型调用。"""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel
from pydantic_ai import Agent, DeferredToolRequests, UsageLimits
from pydantic_ai.exceptions import UnexpectedModelBehavior
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data, redact_sensitive_text
from app.modules.agents.budget_ledger import reconcile_task_budget, reserve_task_budget
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.model_center import ModelCenterService, classify_model_error
from app.modules.agents.models import AgentConfig, ModelConfig
from app.modules.agents.run_persistence import build_model_settings, build_pydantic_ai_model, extract_usage
from app.modules.agents.workspace_models import SuperAgentTask

Output = TypeVar("Output", bound=BaseModel)


@dataclass
class RoleResult:
    """角色调用的模型路由与用量证据。"""

    model: ModelConfig | None
    input_tokens: int
    output_tokens: int
    usage_source: str
    duration_ms: int
    estimated_cost: float
    fallback_used: bool
    first_token_ms: int | None = None
    all_messages: list[Any] = field(default_factory=list)
    actual_billed_cost: float | None = None

    def metadata(self) -> dict[str, Any]:
        return {
            "model_config_id": self.model.id if self.model else None,
            "model_id": self.model.model_id if self.model else "test_double",
            "provider": self.model.provider if self.model else "test_double",
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "usage_source": self.usage_source,
            "duration_ms": self.duration_ms,
            "fallback_used": self.fallback_used,
            "first_token_ms": self.first_token_ms,
        }


def resolve_role_agent(db: Session, task: SuperAgentTask, role: str) -> AgentConfig:
    snapshot = task.effective_team_snapshot_json or {}
    agent_id = snapshot.get(f"{role}_agent_id")
    if role == "planner" and agent_id is None:
        agent_id = snapshot.get("supervisor_agent_id")
    agent = db.scalar(select(AgentConfig).where(
        AgentConfig.id == agent_id, AgentConfig.project_id == task.project_id,
        AgentConfig.enabled.is_(True), AgentConfig.deleted_at.is_(None),
    ))
    if agent is None:
        raise AppError(409, "ROLE_AGENT_UNAVAILABLE", f"请在当前团队配置启用的 {role} Agent")
    return agent


def render_context(data: dict[str, Any], budget: int) -> dict[str, Any]:
    """逐条保留数据的边界，以便模型接收可解析且经过脱敏的上下文。"""
    included: dict[str, Any] = {}
    remaining = budget
    for key, raw in data.items():
        values = raw if isinstance(raw, list) else [raw]
        kept = []
        for value in values:
            safe = redact_sensitive_data(value, max_depth=20)
            cost = estimate_tokens_marked(json.dumps(safe, ensure_ascii=False, default=str))
            if cost <= remaining:
                kept.append(safe)
                remaining -= cost
        if isinstance(raw, list):
            included[key] = kept
        elif kept:
            included[key] = kept[0]
    return included


def validate_role_model_overrides(
    db: Session, auth: AuthContext, project_id: int, overrides: dict[str, int],
) -> dict[str, int]:
    if not overrides:
        return {}
    ctx = resolve_project_context(db, auth, project_id, min_role="tester")
    choices = db.scalars(select(ModelConfig).where(
        ModelConfig.organization_id == ctx.organization_id, ModelConfig.id.in_(overrides.values()),
        ModelConfig.model_kind == "chat", ModelConfig.is_active.is_(True), ModelConfig.supports_structured_output.is_(True),
    )).all()
    eligible = {row.id for row in choices if row.provider != "test_double" or settings.ENVIRONMENT == "test"}
    if not set(overrides.values()) <= eligible:
        raise AppError(422, "ROLE_MODEL_INVALID", "所选模型未启用、超出组织范围或不支持结构化输出")
    return overrides


def role_model_candidates(
    db: Session, task: SuperAgentTask, role: str, agent_cfg: AgentConfig, *,
    explicit_model_id: int | None = None, routing_tag: str | None = None,
) -> list[ModelConfig | None]:
    overrides = (task.effective_team_snapshot_json or {}).get("requested_role_model_ids") or {}
    model_id = overrides.get(role if role in {"supervisor", "planner", "reviewer"} else "worker")
    if model_id is not None:
        availability = db.scalar(select(ModelConfig.id).where(
            ModelConfig.id == model_id, ModelConfig.organization_id == task.organization_id,
            ModelConfig.model_kind == "chat", ModelConfig.is_active.is_(True),
        ))
        if availability is None:
            raise AppError(409, "ROLE_MODEL_UNAVAILABLE", f"指定的 {role} 模型已不可用，请更新任务配置")
    chain = ModelCenterService.resolve_role_model_chain(
        db, task.organization_id, role=role, team_snapshot=task.effective_team_snapshot_json,
        agent_default_model_id=agent_cfg.default_model_id, explicit_model_id=model_id or explicit_model_id, routing_tag=routing_tag,
    )
    if agent_cfg.fallback_model_id and agent_cfg.fallback_model_id not in {cfg.id for cfg in chain}:
        fallback = ModelCenterService.resolve_model_chain(
            db, task.organization_id, explicit_model_id=agent_cfg.fallback_model_id,
        )
        chain.extend(cfg for cfg in fallback if cfg.id not in {item.id for item in chain})
    candidates: list[ModelConfig | None] = [cfg for cfg in chain if cfg.model_kind == "chat"]
    if settings.ENVIRONMENT == "test" and not chain:
        candidates = [None]
    if settings.ENVIRONMENT != "test":
        candidates = [cfg for cfg in candidates if cfg is not None and cfg.provider != "test_double"]
    if not candidates:
        raise AppError(409, "ROLE_MODEL_REQUIRED", f"请在模型中心为当前团队的 {role} 角色配置可用的对话模型")

    return candidates


@dataclass
class RoleStream:
    on_reply: Callable[[str], None]
    cancelled: Callable[[], bool]
    first_token_ms: int | None = None


async def _read_role_model(
    agent: Agent, prompt: str | None, options: dict[str, Any], stream: RoleStream | None, started: float,
) -> tuple[Any, Any, list[Any]]:
    model_obj = options.get("model")
    if stream is None or getattr(model_obj, "stream_function", True) is None:
        result = await agent.run(prompt, **options)
        if stream is not None:
            reply = redact_sensitive_text(getattr(result.output, "reply", ""))
            if reply:
                if stream.first_token_ms is None:
                    stream.first_token_ms = round((time.monotonic() - started) * 1000)
                stream.on_reply(reply)
        return result.output, result.usage, list(result.all_messages())

    async def consume() -> tuple[Any, Any, list[Any]]:
        last = ""
        async with agent.run_stream(prompt, **options) as response:
            async for draft in response.stream_output(debounce_by=None):
                reply = redact_sensitive_text(getattr(draft, "reply", ""))
                if reply and reply != last:
                    if stream.first_token_ms is None:
                        stream.first_token_ms = round((time.monotonic() - started) * 1000)
                    stream.on_reply(reply)
                    last = reply
            return await response.get_output(), response.usage, list(response.all_messages())

    running = asyncio.create_task(consume())
    try:
        while not running.done():
            if stream.cancelled():
                raise AppError(409, "SESSION_CANCELLED", "已取消本次 Supervisor 对话")
            await asyncio.wait({running}, timeout=0.2)
        return running.result()
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)


async def _invoke_bounded(
    agent: Agent, prompt: str | None, options: dict[str, Any], stream: RoleStream | None, started: float, timeout_seconds: float, model: Any
) -> tuple[Any, Any, list[Any]]:
    try:
        safe_prompt = redact_sensitive_text(prompt) if prompt is not None else None
        return await asyncio.wait_for(
            _read_role_model(agent, safe_prompt, options, stream, started), timeout=timeout_seconds,
        )
    finally:
        client = getattr(model, "client", None)
        if client is not None and hasattr(client, "close"):
            await client.close()


def _role_success(
    db: Session, task: SuperAgentTask, cfg: ModelConfig | None, usage: Any, prompt: str, output: Any,
    started: float, index: int, stream: RoleStream | None, hold: dict[str, Any], all_messages: list[Any],
) -> RoleResult:
    rendered = output.model_dump_json() if hasattr(output, "model_dump_json") else ""
    input_tokens, output_tokens, source = extract_usage(usage, prompt, rendered)
    if cfg is None or cfg.provider == "test_double":
        source = "estimated"
    cost = ModelCenterService.record_model_usage(cfg, input_tokens=input_tokens, output_tokens=output_tokens, usage_source=source)
    reconcile_task_budget(db, task, hold, input_tokens + output_tokens, cost, charge_actual=source == "provider")
    return RoleResult(
        cfg, input_tokens, output_tokens, source, round((time.monotonic() - started) * 1000),
        cost, index > 0, stream.first_token_ms if stream else None, all_messages=all_messages,
    )


def run_role(
    db: Session, task: SuperAgentTask, role: str, agent_cfg: AgentConfig, agent: Agent, prompt: str | None, output_type: type[Output], *,
    deps: Any = None, request_limit: int | None = None, explicit_model_id: int | None = None, routing_tag: str | None = None,
    timeout_seconds: int | None = None, token_budget: int | None = None, stream: RoleStream | None = None, allow_deferred: bool = False,
    message_history: list[Any] | None = None, deferred_tool_results: Any | None = None, worker_run_id: int | None = None,
) -> tuple[Any, RoleResult]:
    """对安全的角色调用进行有限重试。每次尝试先占用预算，结束时释放未使用部分。"""
    candidates = role_model_candidates(db, task, role, agent_cfg, explicit_model_id=explicit_model_id, routing_tag=routing_tag)
    started = time.monotonic()
    limit = request_limit or agent_cfg.max_model_calls
    timeout = min(task.timeout_seconds, agent_cfg.timeout_seconds, timeout_seconds or task.timeout_seconds)
    effective_budget = min(agent_cfg.token_budget, task.token_budget, token_budget or task.token_budget)
    last_category = "unknown_error"
    for index, cfg in enumerate(candidates[:4]):
        outcome = _try_role_candidate(
            db, task, role, agent, prompt, output_type, cfg, index, deps, limit, timeout, effective_budget,
            started, stream, allow_deferred, message_history, deferred_tool_results, worker_run_id,
        )
        if outcome is not None:
            return outcome
        last_category = "fallback"
    raise AppError(502, "ROLE_MODEL_FAILED", f"{role} 模型与降级链调用失败（{last_category}）")


def _try_role_candidate(
    db: Session, task: SuperAgentTask, role: str, agent: Agent, prompt: str | None, output_type: type[Output], cfg: ModelConfig | None,
    index: int, deps: Any, limit: int, timeout: float, effective_budget: int, started: float, stream: RoleStream | None,
    allow_deferred: bool, message_history: list[Any] | None, deferred_tool_results: Any | None, worker_run_id: int | None,
) -> tuple[Any, RoleResult] | None:
    tries = min((cfg.max_retries if cfg else 0) + 1, 3) if (deps is None and deferred_tool_results is None) else 1
    for attempt in range(tries):
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            raise AppError(504, "ROLE_MODEL_TIMEOUT", f"{role} 模型调用超时")
        try:
            return _read_one_role(
                db, task, role, agent, prompt, output_type, cfg, index, deps, limit, effective_budget,
                remaining, started, stream, allow_deferred, message_history, deferred_tool_results, worker_run_id,
            )
        except AppError as exc:
            if exc.code in {"SESSION_CANCELLED", "BUDGET_EXCEEDED", "PRICING_UNKNOWN_BLOCKED", "PROVIDER_CONCURRENCY_EXCEEDED", "TOOL_DEFERRED_UNEXPECTED"}:
                raise
            return None
        except UnexpectedModelBehavior as exc:
            raise AppError(422, "ROLE_OUTPUT_INVALID", f"{role} 模型在修复后仍未返回有效结构化结果") from exc
        except Exception as exc:
            from app.modules.agents.approval_execution import UncertainToolOutcomeError

            if isinstance(exc, UncertainToolOutcomeError):
                raise
            if not _role_exception_continues(exc, deps, attempt, tries):
                return None
            time.sleep(0.15 * (attempt + 1))
    return None


def _read_one_role(
    db: Session, task: SuperAgentTask, role: str, agent: Agent, prompt: str | None, output_type: type[Output], cfg: ModelConfig | None,
    index: int, deps: Any, limit: int, effective_budget: int, remaining: float, started: float, stream: RoleStream | None,
    allow_deferred: bool, message_history: list[Any] | None, deferred_tool_results: Any | None, worker_run_id: int | None,
) -> tuple[Any, RoleResult]:
    hold: dict[str, Any] | None = None
    settled = False
    try:
        prompt_text = prompt or ""
        hold = reserve_task_budget(
            db, task,
            prompt_text=prompt_text,
            model_cfg=cfg,
            role_name=role,
            worker_run_id=worker_run_id,
            message_history=message_history,
            request_limit=limit,
        )
        if cfg is not None:
            ModelCenterService.validate_model_capabilities(cfg, require_structured_output=True, require_tool_calling=bool(deps))
        model = build_pydantic_ai_model(db, cfg)
        granted_tokens = min(effective_budget, int(hold.get("granted_tokens") or effective_budget))
        model_settings = build_model_settings(cfg)
        if hold.get("clamped_max_tokens"):
            model_settings = {**(model_settings or {}), "max_tokens": int(hold["clamped_max_tokens"])}
        options: dict[str, Any] = {
            "deps": deps,
            "model": model,
            "model_settings": model_settings,
            "usage_limits": UsageLimits(request_limit=limit, total_tokens_limit=max(128, granted_tokens)),
        }
        if message_history is not None:
            options["message_history"] = message_history
        if deferred_tool_results is not None:
            options["deferred_tool_results"] = deferred_tool_results
        active_stream = stream if cfg is None or cfg.supports_streaming else None
        raw_output, usage, all_messages = asyncio.run(
            _invoke_bounded(agent, prompt, options, active_stream, started, remaining, model)
        )
        if isinstance(raw_output, DeferredToolRequests):
            if not allow_deferred:
                raise AppError(409, "TOOL_DEFERRED_UNEXPECTED", f"{role} 返回了未允许的待审批工具调用")
            result = _role_success(db, task, cfg, usage, prompt_text, raw_output, started, index, stream, hold, all_messages)
            settled = True
            return raw_output, result
        output = output_type.model_validate(raw_output)
        result = _role_success(db, task, cfg, usage, prompt_text, output, started, index, stream, hold, all_messages)
        settled = True
        return output, result
    finally:
        if hold is not None and not settled:
            reconcile_task_budget(db, task, hold, 0, 0, uncertain=True)


def _role_exception_continues(exc: Exception, deps: Any, attempt: int, tries: int) -> bool:
    error = classify_model_error(exc)
    category = "timeout" if isinstance(exc, TimeoutError) else error.category
    if deps is not None and deps.tool_call_count:
        raise AppError(502, "ROLE_MODEL_FAILED", f"工具调用后模型失败（{category}）") from exc
    if not error.fallback_eligible:
        raise AppError(502, "ROLE_MODEL_FAILED", f"模型调用失败（{category}）") from exc
    return bool(error.retryable and attempt + 1 < tries)
