"""使用已有模型中心和 Pydantic AI 为协作角色运行受限的结构化模型调用。"""
from __future__ import annotations

import asyncio
import json
import time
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
from app.modules.agents.budget_wrapper import BudgetEnforcingModel
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.model_center import ModelCenterService, classify_model_error
from app.modules.agents.models import AgentConfig, ModelConfig
from app.modules.agents.role_stream_runner import RoleStream, read_role_model_stream
from app.modules.agents.run_persistence import build_model_settings, build_pydantic_ai_model
from app.modules.agents.workspace_models import SuperAgentTask

Output = TypeVar("Output", bound=BaseModel)


@dataclass
class RoleResult:
    """角色调用的模型路由、尝试标识与用量证据。"""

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
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    request_count: int = 1
    pricing_status: str = "free"
    pricing_version: str = ""
    currency: str = "USD"
    attempt_id: str | None = None
    attempt_no: int = 1

    def metadata(self) -> dict[str, Any]:
        return {
            "model_config_id": self.model.id if self.model else None,
            "model_id": self.model.model_id if self.model else "test_double",
            "provider": self.model.provider if self.model else "test_double",
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_tokens": self.cached_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "usage_source": self.usage_source,
            "estimated_cost_usd": self.estimated_cost,
            "actual_billed_cost_usd": self.actual_billed_cost,
            "pricing_status": self.pricing_status,
            "pricing_version": self.pricing_version,
            "currency": self.currency,
            "request_count": self.request_count,
            "duration_ms": self.duration_ms,
            "fallback_used": self.fallback_used,
            "first_token_ms": self.first_token_ms,
            "attempt_id": self.attempt_id,
            "attempt_no": self.attempt_no,
        }


@dataclass
class _FallbackState:
    """跨候选模型与重试尝试的降级追踪器。"""

    prefix: str
    attempt_no: int = 0
    last_attempt_id: str | None = None
    last_model_id: str | None = None
    last_reason_code: str = "unknown_error"
    last_reason_message: str = ""

    def next_attempt_id(self) -> tuple[int, str]:
        self.attempt_no += 1
        return self.attempt_no, f"{self.prefix}-att-{self.attempt_no}"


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


def _resolve_attempt_prefix(role: str, worker_run_id: int | None, stream: RoleStream | None) -> str:
    if stream is not None and stream.attempt_prefix:
        return stream.attempt_prefix
    if stream is not None and stream.turn_id is not None:
        return f"turn-{stream.turn_id}"
    if worker_run_id is not None:
        return f"worker-{worker_run_id}"
    return f"role-{role}"


async def _invoke_bounded(
    agent: Agent, prompt: str | None, options: dict[str, Any], *,
    stream: RoleStream | None, cfg: ModelConfig | None, role: str,
    attempt_id: str, attempt_no: int, started: float, timeout_seconds: float, model: Any,
) -> tuple[Any, Any, list[Any]]:
    try:
        safe_prompt = redact_sensitive_text(prompt) if prompt is not None else None
        return await asyncio.wait_for(
            read_role_model_stream(
                agent, safe_prompt, options, stream=stream, cfg=cfg, role=role,
                attempt_id=attempt_id, attempt_no=attempt_no, started=started,
            ),
            timeout=timeout_seconds,
        )
    finally:
        client = getattr(model, "client", None)
        if client is not None and hasattr(client, "close"):
            await client.close()


def _role_success(
    cfg: ModelConfig | None, budget_model: BudgetEnforcingModel, started: float, index: int,
    stream: RoleStream | None, all_messages: list[Any], *, attempt_id: str, attempt_no: int,
) -> RoleResult:
    tr = budget_model.tracker
    return RoleResult(
        cfg, tr.input_tokens, tr.output_tokens, tr.usage_source, round((time.monotonic() - started) * 1000),
        float(tr.estimated_cost_usd), index > 0, stream.first_token_ms if stream else None,
        all_messages=all_messages,
        actual_billed_cost=float(tr.actual_billed_cost_usd) if tr.actual_billed_cost_usd is not None else None,
        cached_tokens=tr.cached_tokens, reasoning_tokens=tr.reasoning_tokens, request_count=max(1, tr.request_count),
        pricing_status=tr.pricing_status, pricing_version=tr.pricing_version, currency=tr.currency,
        attempt_id=attempt_id, attempt_no=attempt_no,
    )


def run_role(
    db: Session, task: SuperAgentTask, role: str, agent_cfg: AgentConfig, agent: Agent, prompt: str | None, output_type: type[Output], *,
    deps: Any = None, request_limit: int | None = None, explicit_model_id: int | None = None, routing_tag: str | None = None,
    timeout_seconds: int | None = None, token_budget: int | None = None, stream: RoleStream | None = None, allow_deferred: bool = False,
    message_history: list[Any] | None = None, deferred_tool_results: Any | None = None, worker_run_id: int | None = None,
) -> tuple[Any, RoleResult]:
    """对安全的角色调用进行有限重试与降级，按尝试分配独立 `attempt_id` 并在切换候选前重置草稿。"""
    candidates = role_model_candidates(db, task, role, agent_cfg, explicit_model_id=explicit_model_id, routing_tag=routing_tag)
    started = time.monotonic()
    limit = request_limit or agent_cfg.max_model_calls
    timeout = min(task.timeout_seconds, agent_cfg.timeout_seconds, timeout_seconds or task.timeout_seconds)
    effective_budget = min(agent_cfg.token_budget, task.token_budget, token_budget or task.token_budget)
    fb_state = _FallbackState(prefix=_resolve_attempt_prefix(role, worker_run_id, stream))
    for index, cfg in enumerate(candidates[:4]):
        outcome = _try_role_candidate(
            db, task, role, agent, prompt, output_type, cfg, index, deps, limit, timeout, effective_budget,
            started, stream, allow_deferred, message_history, deferred_tool_results, worker_run_id, fb_state,
        )
        if outcome is not None:
            return outcome
    raise AppError(502, "ROLE_MODEL_FAILED", f"{role} 模型与降级链调用失败（{fb_state.last_reason_code}）")


def _emit_fallback_reset(stream: RoleStream | None, fb_state: _FallbackState, cfg: ModelConfig | None, attempt_no: int, attempt_id: str) -> None:
    if stream is None or fb_state.last_attempt_id is None:
        return
    stream.first_token_ms = None
    stream.emit(
        "model.fallback.triggered",
        {
            "previous_attempt_id": fb_state.last_attempt_id,
            "new_attempt_id": attempt_id,
            "attempt_no": attempt_no,
            "from_model_id": fb_state.last_model_id or "test_double",
            "to_model_id": cfg.model_id if cfg else "test_double",
            "reason_code": fb_state.last_reason_code,
            "reason_message": redact_sensitive_text(fb_state.last_reason_message)[:300],
            "reset_partial_output": True,
        },
    )


def _try_role_candidate(
    db: Session, task: SuperAgentTask, role: str, agent: Agent, prompt: str | None, output_type: type[Output], cfg: ModelConfig | None,
    index: int, deps: Any, limit: int, timeout: float, effective_budget: int, started: float, stream: RoleStream | None,
    allow_deferred: bool, message_history: list[Any] | None, deferred_tool_results: Any | None, worker_run_id: int | None,
    fb_state: _FallbackState,
) -> tuple[Any, RoleResult] | None:
    tries = min((cfg.max_retries if cfg else 0) + 1, 3) if (deps is None and deferred_tool_results is None) else 1
    model_id = cfg.model_id if cfg else "test_double"
    for attempt in range(tries):
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            raise AppError(504, "ROLE_MODEL_TIMEOUT", f"{role} 模型调用超时")
        attempt_no, attempt_id = fb_state.next_attempt_id()
        _emit_fallback_reset(stream, fb_state, cfg, attempt_no, attempt_id)
        try:
            return _read_one_role(
                db, task, role, agent, prompt, output_type, cfg, index, deps, limit, effective_budget,
                remaining, started, stream, allow_deferred, message_history, deferred_tool_results, worker_run_id,
                attempt_id=attempt_id, attempt_no=attempt_no,
            )
        except AppError as exc:
            if exc.code in {"SESSION_CANCELLED", "BUDGET_EXCEEDED", "PROVIDER_CONCURRENCY_EXCEEDED", "TOOL_DEFERRED_UNEXPECTED"}:
                raise
            fb_state.last_attempt_id, fb_state.last_model_id = attempt_id, model_id
            fb_state.last_reason_code, fb_state.last_reason_message = exc.code, exc.message
            return None
        except UnexpectedModelBehavior as exc:
            raise AppError(422, "ROLE_OUTPUT_INVALID", f"{role} 模型在修复后仍未返回有效结构化结果") from exc
        except Exception as exc:
            from app.modules.agents.approval_execution import UncertainToolOutcomeError

            if isinstance(exc, UncertainToolOutcomeError):
                raise
            error = classify_model_error(exc)
            fb_state.last_attempt_id, fb_state.last_model_id = attempt_id, model_id
            fb_state.last_reason_code = "timeout" if isinstance(exc, TimeoutError) else error.category
            fb_state.last_reason_message = error.message or str(exc)
            if not _role_exception_continues(exc, deps, attempt, tries):
                return None
            time.sleep(0.15 * (attempt + 1))
    return None


def _read_one_role(
    db: Session, task: SuperAgentTask, role: str, agent: Agent, prompt: str | None, output_type: type[Output], cfg: ModelConfig | None,
    index: int, deps: Any, limit: int, effective_budget: int, remaining: float, started: float, stream: RoleStream | None,
    allow_deferred: bool, message_history: list[Any] | None, deferred_tool_results: Any | None, worker_run_id: int | None,
    *, attempt_id: str, attempt_no: int,
) -> tuple[Any, RoleResult]:
    if cfg is not None:
        ModelCenterService.validate_model_capabilities(cfg, require_structured_output=True, require_tool_calling=bool(deps))
    raw_model = build_pydantic_ai_model(db, cfg)
    budget_model = BudgetEnforcingModel(
        raw_model, db=db, task=task, model_cfg=cfg, role_name=role, worker_run_id=worker_run_id
    )
    model_settings = build_model_settings(cfg)
    options: dict[str, Any] = {
        "deps": deps,
        "model": budget_model,
        "model_settings": model_settings,
        "usage_limits": UsageLimits(request_limit=limit, total_tokens_limit=max(128, effective_budget)),
    }
    if message_history is not None:
        options["message_history"] = message_history
    if deferred_tool_results is not None:
        options["deferred_tool_results"] = deferred_tool_results
    raw_output, _usage, all_messages = asyncio.run(
        _invoke_bounded(
            agent,
            prompt,
            options,
            stream=stream,
            cfg=cfg,
            role=role,
            attempt_id=attempt_id,
            attempt_no=attempt_no,
            started=started,
            timeout_seconds=remaining,
            model=budget_model,
        )
    )
    if isinstance(raw_output, DeferredToolRequests):
        if not allow_deferred:
            raise AppError(409, "TOOL_DEFERRED_UNEXPECTED", f"{role} 返回了未允许的待审批工具调用")
        return raw_output, _role_success(cfg, budget_model, started, index, stream, all_messages, attempt_id=attempt_id, attempt_no=attempt_no)
    output = output_type.model_validate(raw_output)
    return output, _role_success(cfg, budget_model, started, index, stream, all_messages, attempt_id=attempt_id, attempt_no=attempt_no)


def _role_exception_continues(exc: Exception, deps: Any, attempt: int, tries: int) -> bool:
    error = classify_model_error(exc)
    category = "timeout" if isinstance(exc, TimeoutError) else error.category
    if deps is not None and deps.tool_call_count:
        raise AppError(502, "ROLE_MODEL_FAILED", f"工具调用后模型失败（{category}）") from exc
    if not error.fallback_eligible:
        raise AppError(502, "ROLE_MODEL_FAILED", f"模型调用失败（{category}）") from exc
    return bool(error.retryable and attempt + 1 < tries)


__all__ = [
    "RoleResult",
    "RoleStream",
    "render_context",
    "resolve_role_agent",
    "role_model_candidates",
    "run_role",
    "validate_role_model_overrides",
]
