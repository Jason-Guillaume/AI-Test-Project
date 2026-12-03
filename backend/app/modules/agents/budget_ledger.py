"""V3 逐请求保守预算预留、Decimal 精确成本账本与分布式并发租约服务。

核心保障：
- 对 SuperAgentTask 与纯会话 AgentSession 均使用 PostgreSQL 排他行锁（FOR UPDATE）原子预留，彻底消除并发超卖与伪任务绕过；
- 全链路使用 Decimal（量化至 1e-6 USD）记账，明确区分供应商实报 Token（provider）、本地估算（estimated）、
  价目估算成本（estimated_cost_usd）、权威账单成本（actual_billed_cost_usd，无权威账单时为 None）与预留/不确定额度；
- 严格成本限额下未知单价模型（pricing_status == 'unknown'）默认 fail-closed（402），显式免费模型（free）合法放行；
- 过期或异常预留同时保留 uncertain_tokens 与 uncertain_cost_usd，支持租约续期与 lease_token 围栏防延迟重复核销。
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.agents.budget_pricing import (
    QUANT_USD,
    RESERVATION_LEASE_SECONDS,
    ZERO_USD,
    acquire_distributed_leases,
    compute_estimated_cost_decimal,
    release_distributed_leases,
    renew_distributed_leases,
    resolve_pricing_meta,
    resolve_pricing_status,
    to_decimal,
)
from app.modules.agents.closure_models import SuperAgentBudgetReservation
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.models import AgentSession, ModelConfig
from app.modules.agents.workspace_models import SuperAgentTask

_LEDGER_KEYS = (
    "reserved_tokens", "charged_tokens", "provider_tokens", "estimated_charged_tokens", "observed_tokens",
    "uncertain_tokens", "reserved_cost_usd", "charged_cost_usd", "estimated_cost_usd",
    "uncertain_cost_usd", "actual_billed_cost_usd", "currency", "pricing_status",
)

__all__ = [
    "RESERVATION_LEASE_SECONDS", "compute_estimated_cost_decimal", "merge_budget_ledger",
    "reconcile_task_budget", "renew_budget_lease", "reserve_task_budget",
    "resolve_pricing_meta", "resolve_pricing_status", "to_decimal",
]


def merge_budget_ledger(usage: dict[str, Any], ledger: dict[str, Any] | None) -> dict[str, Any]:
    """把预留账本并回任务用量，避免收尾聚合覆盖预留与不确定记录。"""
    merged = dict(usage)
    for key in _LEDGER_KEYS:
        if ledger and key in ledger:
            merged[key] = ledger[key]
    return merged


def _remaining_tokens(budget_limit: int, usage: dict[str, Any]) -> int:
    spent = (
        int(usage.get("charged_tokens") or 0)
        + int(usage.get("estimated_charged_tokens") or 0)
        + int(usage.get("reserved_tokens") or 0)
        + int(usage.get("uncertain_tokens") or 0)
    )
    return int(budget_limit) - spent


def _remaining_cost(cost_limit: Decimal, usage: dict[str, Any]) -> Decimal:
    billed = to_decimal(usage.get("actual_billed_cost_usd"))
    settled_cost = billed if billed > ZERO_USD else to_decimal(usage.get("estimated_cost_usd"))
    spent = settled_cost + to_decimal(usage.get("reserved_cost_usd")) + to_decimal(usage.get("uncertain_cost_usd"))
    return (cost_limit - spent).quantize(QUANT_USD, rounding=ROUND_HALF_UP)


def _estimate_conservative_request(
    *,
    prompt_text: str,
    exact_input_tokens: int | None,
    model_cfg: ModelConfig | None,
    message_history: list[Any] | None,
    request_limit: int,
    remaining_tokens: int,
    per_request: bool,
) -> tuple[int, Decimal, int, str, str, str]:
    p_status, p_ver, p_src = resolve_pricing_meta(model_cfg)
    if exact_input_tokens is not None:
        input_est = max(64, int(exact_input_tokens))
    else:
        history_chars = sum(len(str(m)) for m in (message_history or []))
        input_est = max(64, estimate_tokens_marked(prompt_text) + (history_chars // 4) + 128)
    model_max_out = int(model_cfg.max_output_tokens) if model_cfg else 1024
    model_ctx = int(model_cfg.context_window) if model_cfg else 32768
    avail_for_out = max(0, remaining_tokens - input_est)
    permitted_out = min(model_max_out, avail_for_out) if avail_for_out >= 64 else min(model_max_out, 64)
    turns = 1 if per_request else max(1, int(request_limit or 1))
    total_input = input_est if turns == 1 else min(model_ctx * turns, input_est * turns + (turns - 1) * min(1024, permitted_out))
    total_output = permitted_out * turns
    raw_total = max(64, total_input + total_output)
    est_cost = compute_estimated_cost_decimal(model_cfg, input_tokens=total_input, output_tokens=total_output)
    return raw_total, est_cost, max(64, permitted_out), p_status, p_ver, p_src


def _expire_stale_db_reservations(
    side: Session, *, task_id: int | None, session_id: int | None, usage: dict[str, Any], now: datetime
) -> None:
    stmt = select(SuperAgentBudgetReservation).where(
        SuperAgentBudgetReservation.status == "reserved",
        SuperAgentBudgetReservation.lease_expires_at <= now,
    )
    stmt = stmt.where(SuperAgentBudgetReservation.task_id == task_id) if task_id else stmt.where(
        SuperAgentBudgetReservation.session_id == session_id, SuperAgentBudgetReservation.task_id.is_(None)
    )
    for row in side.scalars(stmt.with_for_update()).all():
        row.status = "expired"
        row.usage_source = "uncertain"
        row.settled_at = now
        row_cost = to_decimal(row.reserved_cost_usd)
        usage["reserved_tokens"] = max(0, int(usage.get("reserved_tokens") or 0) - int(row.reserved_tokens))
        usage["reserved_cost_usd"] = float(max(ZERO_USD, to_decimal(usage.get("reserved_cost_usd")) - row_cost))
        usage["uncertain_tokens"] = int(usage.get("uncertain_tokens") or 0) + int(row.reserved_tokens)
        usage["uncertain_cost_usd"] = float((to_decimal(usage.get("uncertain_cost_usd")) + row_cost).quantize(QUANT_USD))


def renew_budget_lease(reservation: dict[str, Any] | None, *, extend_seconds: int = RESERVATION_LEASE_SECONDS) -> bool:
    """续期活跃中的预算与分布式并发租约；租约已过期或令牌不匹配时返回 False。"""
    if not reservation or not reservation.get("reservation_id"):
        return False
    lease_token = str(reservation.get("lease_token") or "")
    now = datetime.now(UTC)
    with SessionLocal() as side:
        rec = side.scalar(
            select(SuperAgentBudgetReservation)
            .where(SuperAgentBudgetReservation.id == int(reservation["reservation_id"]))
            .with_for_update()
        )
        if rec is None or rec.status != "reserved" or rec.lease_token != lease_token or rec.lease_expires_at <= now:
            return False
        rec.lease_expires_at = now + timedelta(seconds=extend_seconds)
        side.commit()
    renew_distributed_leases(list(reservation.get("redis_keys") or []), lease_token, extend_seconds)
    return True


def _resolve_requested_budget(
    *,
    tokens: int | None,
    cost: float | Decimal | None,
    prompt_text: str,
    exact_input_tokens: int | None,
    model_cfg: ModelConfig | None,
    message_history: list[Any] | None,
    request_limit: int,
    rem_tokens: int,
    per_request: bool,
) -> tuple[int, Decimal, int, str, str, str]:
    p_status, p_ver, p_src = resolve_pricing_meta(model_cfg)
    if tokens is not None:
        return max(1, int(tokens)), max(ZERO_USD, to_decimal(cost)), min(int(tokens), max(64, rem_tokens)), p_status, p_ver, p_src
    requested, price, clamped_out, p_status, p_ver, p_src = _estimate_conservative_request(
        prompt_text=prompt_text, exact_input_tokens=exact_input_tokens, model_cfg=model_cfg,
        message_history=message_history, request_limit=request_limit, remaining_tokens=max(rem_tokens, 0), per_request=per_request,
    )
    if rem_tokens > 0 and requested > rem_tokens:
        base_in = max(64, exact_input_tokens if exact_input_tokens is not None else estimate_tokens_marked(prompt_text) + 64)
        if rem_tokens >= base_in + 64:
            requested = rem_tokens
            clamped_out = max(64, rem_tokens - base_in)
            price = compute_estimated_cost_decimal(model_cfg, input_tokens=base_in, output_tokens=clamped_out)
    return requested, price, clamped_out, p_status, p_ver, p_src


def _enforce_budget_policy(
    *,
    strict_cost: bool,
    cost_budget: Decimal,
    model_cfg: ModelConfig | None,
    pricing_status: str,
    rem_tokens: int,
    requested: int,
    rem_cost: Decimal,
    price: Decimal,
) -> None:
    if strict_cost and pricing_status == "unknown" and cost_budget > ZERO_USD and model_cfg is not None and model_cfg.provider != "test_double":
        raise AppError(402, "PRICING_UNKNOWN_BLOCKED", f"模型 {model_cfg.name} 未配置单价，受成本预算约束的调用已按安全策略拒绝")
    if rem_tokens < requested:
        raise AppError(429, "BUDGET_EXCEEDED", f"剩余预算不足（Token 剩余 {max(0, rem_tokens)}，需预留 {requested}），请提高预算或精简上下文后重试")
    if cost_budget > ZERO_USD and price > ZERO_USD and rem_cost < price:
        raise AppError(429, "BUDGET_EXCEEDED", f"剩余成本预算不足（剩余 ${max(ZERO_USD, rem_cost):.6f}，需预留 ${price:.6f}），请调高成本上限后重试")


def _lock_budget_scope(side: Session, task: SuperAgentTask, now: datetime) -> tuple[Any, Any, dict[str, Any], int, Decimal, bool, str, int | None, int | None]:
    # 使用 PostgreSQL FOR NO KEY UPDATE（key_share=True）：对并发预留/核销严格互斥防超支，
    # 同时不与外层事务写入子表（job_events / superagent_events / agent_messages）持有的 FOR KEY SHARE 外键锁死锁。
    locked_task = side.scalar(select(SuperAgentTask).where(SuperAgentTask.id == task.id).with_for_update(key_share=True)) if task.id else None
    locked_sess = (
        side.scalar(select(AgentSession).where(AgentSession.id == task.session_id).with_for_update(key_share=True))
        if not task.id and task.session_id
        else None
    )
    if locked_task is not None:
        usage = dict(locked_task.usage_json or {})
        _expire_stale_db_reservations(side, task_id=locked_task.id, session_id=None, usage=usage, now=now)
        return (
            locked_task, None, usage, int(locked_task.token_budget), to_decimal(locked_task.cost_budget_usd),
            bool((locked_task.effective_team_snapshot_json or {}).get("strict_cost_limit")), "task", locked_task.id, locked_task.session_id,
        )
    if locked_sess is not None:
        usage = dict((locked_sess.task_state_json or {}).get("budget_ledger") or {})
        _expire_stale_db_reservations(side, task_id=None, session_id=locked_sess.id, usage=usage, now=now)
        return (
            None, locked_sess, usage, int(task.token_budget), to_decimal(task.cost_budget_usd),
            bool((task.effective_team_snapshot_json or {}).get("strict_cost_limit")), "session", None, locked_sess.id,
        )
    return (
        None, None, dict(task.usage_json or {}), int(task.token_budget), to_decimal(task.cost_budget_usd),
        bool((task.effective_team_snapshot_json or {}).get("strict_cost_limit")), "local", None, None,
    )


def reserve_task_budget(
    db: Session, task: SuperAgentTask, tokens: int | None = None, cost: float | Decimal | None = None, *,
    prompt_text: str = "", exact_input_tokens: int | None = None, model_cfg: ModelConfig | None = None,
    role_name: str = "worker", worker_run_id: int | None = None, message_history: list[Any] | None = None,
    request_limit: int = 1, per_request: bool = False, request_seq: int = 1,
) -> dict[str, Any]:
    """排他行锁原子预留保守 Token/Decimal 成本预算并获取分布式并发租约（覆盖任务与纯会话路径）。"""
    del db
    provider = model_cfg.provider if model_cfg else "test_double"
    model_name = model_cfg.model_id if model_cfg else "test_double"
    lease_token, now = uuid.uuid4().hex, datetime.now(UTC)
    redis_keys = acquire_distributed_leases(
        org_id=task.organization_id, project_id=task.project_id, provider=provider, model_name=model_name, lease_token=lease_token
    )
    try:
        with SessionLocal() as side:
            locked_task, locked_sess, usage, tok_budget, cost_budget, strict_cost, scope, target_task_id, target_sess_id = _lock_budget_scope(side, task, now)
            rem_tokens = _remaining_tokens(tok_budget, usage)
            rem_cost = _remaining_cost(cost_budget, usage)
            requested, price, clamped_out, p_status, p_ver, p_src = _resolve_requested_budget(
                tokens=tokens, cost=cost, prompt_text=prompt_text, exact_input_tokens=exact_input_tokens,
                model_cfg=model_cfg, message_history=message_history, request_limit=request_limit,
                rem_tokens=rem_tokens, per_request=per_request,
            )
            _enforce_budget_policy(
                strict_cost=strict_cost, cost_budget=cost_budget, model_cfg=model_cfg, pricing_status=p_status,
                rem_tokens=rem_tokens, requested=requested, rem_cost=rem_cost, price=price,
            )
            _hold(usage, requested, price, pricing_status=p_status)

            res_id: int | None = None
            if locked_task is not None or locked_sess is not None:
                if locked_task is not None:
                    locked_task.usage_json = usage
                else:
                    state = dict(locked_sess.task_state_json or {})
                    state["budget_ledger"] = usage
                    locked_sess.task_state_json = state
                res_row = SuperAgentBudgetReservation(
                    organization_id=task.organization_id, project_id=task.project_id,
                    task_id=target_task_id, session_id=target_sess_id, worker_run_id=worker_run_id,
                    role_name=role_name, provider=provider, model_name=model_name,
                    pricing_status=p_status, pricing_version=p_ver, pricing_source=p_src, currency="USD",
                    request_seq=max(1, int(request_seq)), reserved_tokens=requested, reserved_cost_usd=float(price),
                    status="reserved", lease_token=lease_token,
                    lease_expires_at=now + timedelta(seconds=RESERVATION_LEASE_SECONDS),
                )
                side.add(res_row)
                side.commit()
                res_id = res_row.id
            else:
                task.usage_json = usage
        return {
            "scope": scope, "reservation_id": res_id, "task_id": target_task_id, "session_id": target_sess_id,
            "tokens": requested, "cost": float(price), "cost_decimal": str(price),
            "granted_tokens": min(tok_budget, max(requested, rem_tokens)), "clamped_max_tokens": clamped_out,
            "pricing_status": p_status, "pricing_version": p_ver, "pricing_source": p_src, "currency": "USD",
            "redis_keys": redis_keys, "lease_token": lease_token,
        }
    except Exception:
        release_distributed_leases(redis_keys, lease_token)
        raise


def reconcile_task_budget(
    db: Session,
    task: SuperAgentTask,
    reservation: dict[str, Any] | None,
    actual_tokens: int,
    actual_cost: float | Decimal,
    *,
    uncertain: bool = False,
    charge_actual: bool = False,
    billed_cost_usd: float | Decimal | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    reasoning_tokens: int = 0,
) -> bool:
    """按 lease_token 围栏与单次状态机原子核销预留并释放分布式并发租约（防重复扣减与过期错账）。"""
    del db
    if not reservation:
        return False
    est_cost_dec = max(ZERO_USD, to_decimal(actual_cost))
    billed_dec = to_decimal(billed_cost_usd) if billed_cost_usd is not None else None
    try:
        if reservation.get("scope") == "local":
            if reservation.get("_settled"):
                return False
            reservation["_settled"] = True
            usage = dict(task.usage_json or {})
            _settle(usage, reservation, actual_tokens, est_cost_dec, billed_dec, uncertain=uncertain, provider_tokens=charge_actual)
            task.usage_json = usage
            return True

        res_id = reservation.get("reservation_id")
        lease_token = str(reservation.get("lease_token") or "")
        now = datetime.now(UTC)
        with SessionLocal() as side:
            locked_task = side.scalar(select(SuperAgentTask).where(SuperAgentTask.id == reservation["task_id"]).with_for_update(key_share=True)) if reservation.get("task_id") else None
            locked_sess = (
                side.scalar(select(AgentSession).where(AgentSession.id == reservation["session_id"]).with_for_update(key_share=True))
                if locked_task is None and reservation.get("session_id")
                else None
            )
            if locked_task is None and locked_sess is None:
                return False
            if res_id is not None:
                rec = side.scalar(select(SuperAgentBudgetReservation).where(SuperAgentBudgetReservation.id == int(res_id)).with_for_update())
                if rec is None or rec.status != "reserved" or (lease_token and rec.lease_token != lease_token):
                    return False
                rec.status = "expired" if uncertain else "settled"
                rec.input_tokens = max(0, int(input_tokens))
                rec.output_tokens = max(0, int(output_tokens))
                rec.cached_tokens = max(0, int(cached_tokens))
                rec.reasoning_tokens = max(0, int(reasoning_tokens))
                rec.actual_tokens = max(0, int(actual_tokens))
                rec.estimated_cost_usd = est_cost_dec
                rec.actual_billed_cost_usd = billed_dec
                rec.actual_cost_usd = float(billed_dec) if billed_dec is not None else 0.0
                rec.usage_source = "uncertain" if uncertain else ("provider" if charge_actual else "estimated")
                rec.settled_at = now
            usage = dict(locked_task.usage_json or {}) if locked_task is not None else dict((locked_sess.task_state_json or {}).get("budget_ledger") or {})
            _settle(usage, reservation, actual_tokens, est_cost_dec, billed_dec, uncertain=uncertain, provider_tokens=charge_actual)
            if locked_task is not None:
                locked_task.usage_json = usage
            else:
                state = dict(locked_sess.task_state_json or {})
                state["budget_ledger"] = usage
                locked_sess.task_state_json = state
            side.commit()
            return True
    finally:
        release_distributed_leases(list(reservation.get("redis_keys") or []), str(reservation.get("lease_token") or ""))


def _hold(usage: dict[str, Any], tokens: int, cost: Decimal, *, pricing_status: str) -> None:
    usage["reserved_tokens"] = int(usage.get("reserved_tokens") or 0) + tokens
    usage["reserved_cost_usd"] = float((to_decimal(usage.get("reserved_cost_usd")) + cost).quantize(QUANT_USD))
    usage["currency"] = "USD"
    usage["pricing_status"] = pricing_status


def _settle(
    usage: dict[str, Any],
    reservation: dict[str, Any],
    actual_tokens: int,
    est_cost: Decimal,
    billed_cost: Decimal | None,
    *,
    uncertain: bool,
    provider_tokens: bool,
) -> None:
    res_tokens = int(reservation["tokens"])
    res_cost = to_decimal(reservation.get("cost_decimal", reservation.get("cost")))
    usage["reserved_tokens"] = max(0, int(usage.get("reserved_tokens") or 0) - res_tokens)
    usage["reserved_cost_usd"] = float(max(ZERO_USD, to_decimal(usage.get("reserved_cost_usd")) - res_cost))
    observed = max(0, int(actual_tokens))
    usage["observed_tokens"] = int(usage.get("observed_tokens") or 0) + observed
    usage["currency"] = "USD"
    if uncertain:
        usage["uncertain_tokens"] = int(usage.get("uncertain_tokens") or 0) + res_tokens
        usage["uncertain_cost_usd"] = float((to_decimal(usage.get("uncertain_cost_usd")) + res_cost).quantize(QUANT_USD))
        return
    if provider_tokens:
        usage["charged_tokens"] = int(usage.get("charged_tokens") or 0) + observed
        usage["provider_tokens"] = int(usage.get("provider_tokens") or 0) + observed
    else:
        usage["estimated_charged_tokens"] = int(usage.get("estimated_charged_tokens") or 0) + observed
    usage["estimated_cost_usd"] = float((to_decimal(usage.get("estimated_cost_usd")) + est_cost).quantize(QUANT_USD))
    if billed_cost is not None:
        prev_billed = to_decimal(usage.get("actual_billed_cost_usd"))
        next_billed = (prev_billed + billed_cost).quantize(QUANT_USD)
        usage["actual_billed_cost_usd"] = float(next_billed)
        usage["charged_cost_usd"] = float(next_billed)
    else:
        usage.setdefault("actual_billed_cost_usd", None)
