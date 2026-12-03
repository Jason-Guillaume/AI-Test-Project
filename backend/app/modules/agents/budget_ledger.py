"""F4 真实保守预算预留、价目校验与跨项目/组织/供应商分布式并发租约账本。

核心保障：
- 按实际输入估算、输出上限、模型限制与价目表计算保守 Token 与成本预留，并将请求 max_tokens 约束在获批额度内；
- 区分供应商实报（provider）、估算（estimated）与不确定（uncertain）三类用量，三者均计入剩余额度防止绕过；
- 严格成本限额下对未知定价模型（pricing_status == 'unknown'）默认拒绝（fail-closed）；
- 使用独立短事务行锁 + SuperAgentBudgetReservation 租约超时回收 + Redis 分布式并发租约，防止崩溃泄漏与重复扣减。
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.agents.closure_models import SuperAgentBudgetReservation
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.models import ModelConfig
from app.modules.agents.workspace_models import SuperAgentTask

logger = logging.getLogger(__name__)
RESERVATION_LEASE_SECONDS = 300
_LEDGER_KEYS = (
    "reserved_tokens", "charged_tokens", "estimated_charged_tokens", "observed_tokens",
    "uncertain_tokens", "reserved_cost_usd", "charged_cost_usd", "estimated_cost_usd",
)

_ACQUIRE_LEASE_LUA = """
redis.call("ZREMRANGEBYSCORE", KEYS[1], "-inf", tonumber(ARGV[1]))
local current = redis.call("ZCARD", KEYS[1])
if current >= tonumber(ARGV[2]) then
    return 0
end
redis.call("ZADD", KEYS[1], tonumber(ARGV[3]), ARGV[4])
redis.call("EXPIRE", KEYS[1], tonumber(ARGV[5]))
return 1
"""


def merge_budget_ledger(usage: dict[str, Any], ledger: dict[str, Any] | None) -> dict[str, Any]:
    """把预留账本并回任务用量，避免收尾聚合覆盖预留记录。"""
    merged = dict(usage)
    for key in _LEDGER_KEYS:
        if ledger and key in ledger:
            merged[key] = ledger[key]
    return merged


def resolve_pricing_status(model_cfg: ModelConfig | None) -> str:
    if model_cfg is None or model_cfg.provider == "test_double":
        return "free"
    if (model_cfg.input_price_per_1k or 0.0) > 0 or (model_cfg.output_price_per_1k or 0.0) > 0:
        return "known"
    status = str(getattr(model_cfg, "pricing_status", "unknown") or "unknown")
    if status in {"known", "free"}:
        return status
    return "unknown"


def _estimate_conservative_request(
    *,
    prompt_text: str,
    model_cfg: ModelConfig | None,
    message_history: list[Any] | None,
    request_limit: int,
    remaining_tokens: int,
) -> tuple[int, float, int, str]:
    pricing_status = resolve_pricing_status(model_cfg)
    history_chars = sum(len(str(m)) for m in (message_history or []))
    input_est = max(64, estimate_tokens_marked(prompt_text) + (history_chars // 4) + 128)
    model_max_out = int(model_cfg.max_output_tokens) if model_cfg else 1024
    model_ctx = int(model_cfg.context_window) if model_cfg else 32768
    permitted_out = max(64, min(model_max_out, max(64, remaining_tokens - input_est)))
    turns = min(max(int(request_limit or 1), 1), 3)
    raw_total = min(model_ctx, input_est + permitted_out + (turns - 1) * min(512, permitted_out))
    in_price = float(model_cfg.input_price_per_1k or 0.0) if model_cfg else 0.0
    out_price = float(model_cfg.output_price_per_1k or 0.0) if model_cfg else 0.0
    est_cost = round((input_est / 1000.0) * in_price + (permitted_out / 1000.0) * out_price, 6)
    return max(64, raw_total), est_cost, permitted_out, pricing_status


def _remaining_tokens(task: SuperAgentTask, usage: dict[str, Any]) -> int:
    spent = (
        int(usage.get("charged_tokens") or 0)
        + int(usage.get("estimated_charged_tokens") or 0)
        + int(usage.get("reserved_tokens") or 0)
        + int(usage.get("uncertain_tokens") or 0)
    )
    return int(task.token_budget) - spent


def _remaining_cost(task: SuperAgentTask, usage: dict[str, Any]) -> float:
    spent = (
        float(usage.get("charged_cost_usd") or 0.0)
        + float(usage.get("estimated_cost_usd") or 0.0)
        + float(usage.get("reserved_cost_usd") or 0.0)
    )
    return round(float(task.cost_budget_usd) - spent, 6)


def _expire_stale_db_reservations(side: Session, task: SuperAgentTask, usage: dict[str, Any], now: datetime) -> None:
    stale_rows = list(
        side.scalars(
            select(SuperAgentBudgetReservation).where(
                SuperAgentBudgetReservation.task_id == task.id,
                SuperAgentBudgetReservation.status == "reserved",
                SuperAgentBudgetReservation.lease_expires_at <= now,
            )
        ).all()
    )
    for row in stale_rows:
        row.status = "expired"
        row.usage_source = "uncertain"
        row.settled_at = now
        usage["reserved_tokens"] = max(0, int(usage.get("reserved_tokens") or 0) - int(row.reserved_tokens))
        usage["reserved_cost_usd"] = max(0.0, round(float(usage.get("reserved_cost_usd") or 0.0) - float(row.reserved_cost_usd), 6))
        usage["uncertain_tokens"] = int(usage.get("uncertain_tokens") or 0) + int(row.reserved_tokens)


def _acquire_distributed_leases(
    *, org_id: int, project_id: int, provider: str, model_name: str, lease_token: str, ttl_seconds: int = RESERVATION_LEASE_SECONDS
) -> list[str]:
    checks: list[tuple[str, int, str]] = []
    if settings.SUPERAGENT_ORG_INFLIGHT_LIMIT > 0:
        checks.append((f"atp:sa:inflight:org:{org_id}", settings.SUPERAGENT_ORG_INFLIGHT_LIMIT, "组织级并发上限"))
    if settings.SUPERAGENT_PROJECT_INFLIGHT_LIMIT > 0:
        checks.append((f"atp:sa:inflight:project:{project_id}", settings.SUPERAGENT_PROJECT_INFLIGHT_LIMIT, "项目级并发上限"))
    if settings.SUPERAGENT_PROVIDER_INFLIGHT_LIMIT > 0 and provider:
        checks.append((f"atp:sa:inflight:provider:{provider}", settings.SUPERAGENT_PROVIDER_INFLIGHT_LIMIT, f"供应商 {provider} 并发上限"))
    if settings.SUPERAGENT_MODEL_INFLIGHT_LIMIT > 0 and model_name:
        checks.append((f"atp:sa:inflight:model:{provider}:{model_name}", settings.SUPERAGENT_MODEL_INFLIGHT_LIMIT, f"模型 {model_name} 并发上限"))
    if not checks:
        return []

    acquired: list[str] = []
    now_ts = time.time()
    exp_ts = now_ts + ttl_seconds
    try:
        with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=2) as redis:
            for key, limit, label in checks:
                ok = int(redis.eval(_ACQUIRE_LEASE_LUA, 1, key, str(now_ts), str(limit), str(exp_ts), lease_token, str(ttl_seconds + 30)))
                if ok != 1:
                    for held in acquired:
                        redis.zrem(held, lease_token)
                    raise AppError(429, "PROVIDER_CONCURRENCY_EXCEEDED", f"已达到{label}（上限 {limit}），请稍后重试或调整并发配置")
                acquired.append(key)
    except AppError:
        raise
    except Exception as exc:  # noqa: BLE001
        if settings.ENVIRONMENT == "production":
            raise AppError(503, "BUDGET_LEASE_UNAVAILABLE", f"分布式并发限流服务暂不可用：{exc}") from exc
        logger.warning("Redis 分布式限流暂不可用（非生产环境降级放行）：%s", exc)
    return acquired


def _release_distributed_leases(redis_keys: list[str], lease_token: str) -> None:
    if not redis_keys or not lease_token:
        return
    try:
        with Redis.from_url(settings.REDIS_URL, socket_connect_timeout=1, socket_timeout=2) as redis:
            for key in redis_keys:
                redis.zrem(key, lease_token)
    except Exception:  # noqa: BLE001
        logger.warning("释放 Redis 并发租约 %s 失败，将随 TTL 自动过期", lease_token)


def _resolve_requested_budget(
    *,
    tokens: int | None,
    cost: float | None,
    prompt_text: str,
    model_cfg: ModelConfig | None,
    message_history: list[Any] | None,
    request_limit: int,
    rem_tokens: int,
    compress: bool,
) -> tuple[int, float, int, str]:
    if tokens is not None:
        return max(1, int(tokens)), max(0.0, float(cost or 0.0)), min(int(tokens), max(64, rem_tokens)), resolve_pricing_status(model_cfg)
    requested, price, clamped_out, pricing_status = _estimate_conservative_request(
        prompt_text=prompt_text, model_cfg=model_cfg, message_history=message_history,
        request_limit=request_limit, remaining_tokens=max(rem_tokens, 64),
    )
    if compress and rem_tokens > 0 and requested > rem_tokens:
        min_needed = max(64, estimate_tokens_marked(prompt_text) + 64)
        if rem_tokens >= min_needed:
            requested = rem_tokens
            clamped_out = max(64, rem_tokens - estimate_tokens_marked(prompt_text))
    return requested, price, clamped_out, pricing_status


def reserve_task_budget(
    db: Session, task: SuperAgentTask, tokens: int | None = None, cost: float | None = None, *,
    prompt_text: str = "", model_cfg: ModelConfig | None = None, role_name: str = "worker",
    worker_run_id: int | None = None, message_history: list[Any] | None = None, request_limit: int = 1,
) -> dict[str, Any]:
    """原子短事务预留保守 Token/成本预算并获取分布式并发租约（不提交调用方主会话事务）。"""
    provider = model_cfg.provider if model_cfg else "test_double"
    model_name = model_cfg.model_id if model_cfg else "test_double"
    lease_token, now = uuid.uuid4().hex, datetime.now(UTC)
    redis_keys = _acquire_distributed_leases(
        org_id=task.organization_id, project_id=task.project_id, provider=provider, model_name=model_name, lease_token=lease_token
    )
    try:
        with SessionLocal() as side:
            locked = side.scalar(select(SuperAgentTask).where(SuperAgentTask.id == task.id).with_for_update(key_share=True))
            if locked is None:
                rem_local = _remaining_tokens(task, dict(task.usage_json or {}))
                req_tok, req_cost, clamp_out, p_status = _resolve_requested_budget(
                    tokens=tokens, cost=cost, prompt_text=prompt_text, model_cfg=model_cfg,
                    message_history=message_history, request_limit=request_limit, rem_tokens=rem_local, compress=False,
                )
                if bool((task.effective_team_snapshot_json or {}).get("strict_cost_limit")) and p_status == "unknown" and task.cost_budget_usd > 0 and model_cfg is not None and model_cfg.provider != "test_double":
                    raise AppError(402, "PRICING_UNKNOWN_BLOCKED", f"模型 {model_cfg.name} 未配置单价，受成本预算约束的任务已按安全策略拒绝")
                return _reserve_local(task, req_tok, req_cost, redis_keys, lease_token, clamped_max_tokens=clamp_out, pricing_status=p_status)
            usage = dict(locked.usage_json or {})
            _expire_stale_db_reservations(side, locked, usage, now)
            rem_tokens, rem_cost = _remaining_tokens(locked, usage), _remaining_cost(locked, usage)
            requested, price, clamped_out, pricing_status = _resolve_requested_budget(
                tokens=tokens, cost=cost, prompt_text=prompt_text, model_cfg=model_cfg,
                message_history=message_history, request_limit=request_limit, rem_tokens=rem_tokens, compress=True,
            )
            if bool((locked.effective_team_snapshot_json or {}).get("strict_cost_limit")) and pricing_status == "unknown" and locked.cost_budget_usd > 0 and model_cfg is not None and model_cfg.provider != "test_double":
                raise AppError(402, "PRICING_UNKNOWN_BLOCKED", f"模型 {model_cfg.name} 未配置单价，受成本预算约束的任务已按安全策略拒绝")
            if rem_tokens < requested:
                raise AppError(429, "BUDGET_EXCEEDED", f"剩余预算不足（剩余 {max(0, rem_tokens)} tokens，需预留 {requested} tokens），可提高任务预算或精简上下文后重试")
            if locked.cost_budget_usd > 0 and price > 0 and rem_cost < price:
                raise AppError(429, "BUDGET_EXCEEDED", f"剩余成本预算不足（剩余 ${max(0.0, rem_cost):.4f}，需预留 ${price:.4f}），请调高成本上限后重试")
            _hold(usage, requested, price)
            locked.usage_json = usage
            res_row = SuperAgentBudgetReservation(
                organization_id=locked.organization_id, project_id=locked.project_id, task_id=locked.id,
                worker_run_id=worker_run_id, role_name=role_name, provider=provider, model_name=model_name,
                pricing_status=pricing_status, reserved_tokens=requested, reserved_cost_usd=price, status="reserved",
                lease_token=lease_token, lease_expires_at=now + timedelta(seconds=RESERVATION_LEASE_SECONDS),
            )
            side.add(res_row)
            side.commit()
            res_id = res_row.id
        return {
            "scope": "committed", "reservation_id": res_id, "tokens": requested, "cost": price,
            "granted_tokens": requested, "clamped_max_tokens": clamped_out, "pricing_status": pricing_status,
            "redis_keys": redis_keys, "lease_token": lease_token,
        }
    except Exception:
        _release_distributed_leases(redis_keys, lease_token)
        raise


def reconcile_task_budget(
    db: Session,
    task: SuperAgentTask,
    reservation: dict[str, Any] | None,
    actual_tokens: int,
    actual_cost: float,
    *,
    uncertain: bool = False,
    charge_actual: bool = False,
) -> None:
    """按单次状态机核销预算预留并释放分布式并发租约（防重复扣减/重复释放）。"""
    if not reservation:
        return
    try:
        if reservation.get("scope") == "local":
            if reservation.get("_settled"):
                return
            reservation["_settled"] = True
            usage = dict(task.usage_json or {})
            _settle(usage, reservation, actual_tokens, actual_cost, uncertain=uncertain, charge_actual=charge_actual)
            task.usage_json = usage
            return

        task_id = task.id
        res_id = reservation.get("reservation_id")
        now = datetime.now(UTC)
        with SessionLocal() as side:
            locked = side.scalar(
                select(SuperAgentTask).where(SuperAgentTask.id == task_id).with_for_update(key_share=True)
            )
            if locked is None:
                return
            if res_id is not None:
                rec = side.scalar(
                    select(SuperAgentBudgetReservation)
                    .where(SuperAgentBudgetReservation.id == int(res_id))
                    .with_for_update()
                )
                if rec is None or rec.status != "reserved":
                    return
                rec.status = "settled" if not uncertain else "expired"
                rec.actual_tokens = max(0, int(actual_tokens))
                rec.actual_cost_usd = max(0.0, float(actual_cost))
                rec.usage_source = "uncertain" if uncertain else ("provider" if charge_actual else "estimated")
                rec.settled_at = now
            usage = dict(locked.usage_json or {})
            _settle(usage, reservation, actual_tokens, actual_cost, uncertain=uncertain, charge_actual=charge_actual)
            locked.usage_json = usage
            side.commit()
    finally:
        _release_distributed_leases(list(reservation.get("redis_keys") or []), str(reservation.get("lease_token") or ""))


def _reserve_local(
    task: SuperAgentTask,
    tokens: int,
    cost: float,
    redis_keys: list[str],
    lease_token: str,
    *,
    clamped_max_tokens: int | None = None,
    pricing_status: str = "free",
) -> dict[str, Any]:
    usage = dict(task.usage_json or {})
    if _remaining_tokens(task, usage) < tokens:
        raise AppError(429, "BUDGET_EXCEEDED", "剩余预算不足，已拒绝本次模型或工具调用")
    _hold(usage, tokens, cost)
    task.usage_json = usage
    return {
        "scope": "local",
        "tokens": tokens,
        "cost": cost,
        "granted_tokens": max(tokens, int(task.token_budget)),
        "clamped_max_tokens": clamped_max_tokens,
        "pricing_status": pricing_status,
        "redis_keys": redis_keys,
        "lease_token": lease_token,
    }


def _hold(usage: dict[str, Any], tokens: int, cost: float) -> None:
    usage["reserved_tokens"] = int(usage.get("reserved_tokens") or 0) + tokens
    usage["reserved_cost_usd"] = round(float(usage.get("reserved_cost_usd") or 0) + cost, 6)


def _settle(
    usage: dict[str, Any],
    reservation: dict[str, Any],
    actual_tokens: int,
    actual_cost: float,
    *,
    uncertain: bool,
    charge_actual: bool,
) -> None:
    usage["reserved_tokens"] = max(0, int(usage.get("reserved_tokens") or 0) - int(reservation["tokens"]))
    usage["reserved_cost_usd"] = max(0.0, round(float(usage.get("reserved_cost_usd") or 0) - float(reservation["cost"]), 6))
    observed = max(0, int(actual_tokens))
    usage["observed_tokens"] = int(usage.get("observed_tokens") or 0) + observed
    if uncertain:
        usage["uncertain_tokens"] = int(usage.get("uncertain_tokens") or 0) + int(reservation["tokens"])
        return
    if charge_actual:
        usage["charged_tokens"] = int(usage.get("charged_tokens") or 0) + observed
        usage["charged_cost_usd"] = round(float(usage.get("charged_cost_usd") or 0) + float(actual_cost), 6)
    else:
        usage["estimated_charged_tokens"] = int(usage.get("estimated_charged_tokens") or 0) + observed
        usage["estimated_cost_usd"] = round(float(usage.get("estimated_cost_usd") or 0) + float(actual_cost), 6)
