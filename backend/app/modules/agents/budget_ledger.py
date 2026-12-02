"""任务预算的短事务预留。模型调用期间不持有行锁。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.agents.workspace_models import SuperAgentTask

_LEDGER_KEYS = ("reserved_tokens", "charged_tokens", "observed_tokens", "uncertain_tokens", "reserved_cost_usd")


def merge_budget_ledger(usage: dict[str, Any], ledger: dict[str, Any] | None) -> dict[str, Any]:
    """把预留账本并回任务用量，避免收尾聚合覆盖预留记录。"""
    merged = dict(usage)
    for key in _LEDGER_KEYS:
        if ledger and key in ledger:
            merged[key] = ledger[key]
    return merged


def reserve_task_budget(db: Session, task: SuperAgentTask, tokens: int, cost: float) -> dict[str, Any]:
    """先放开调用方锁，再在短事务里占用额度。"""
    requested = max(1, int(tokens))
    price = max(0.0, float(cost))
    task_id = task.id
    db.commit()
    with SessionLocal() as side:
        locked = side.scalar(select(SuperAgentTask).where(SuperAgentTask.id == task_id).with_for_update())
        if locked is None:
            return _reserve_local(task, requested, price)
        usage = dict(locked.usage_json or {})
        if _remaining(locked, usage) < requested:
            raise AppError(429, "BUDGET_EXCEEDED", "剩余预算不足，已拒绝本次模型或工具调用")
        _hold(usage, requested, price)
        locked.usage_json = usage
        side.commit()
    db.expire_all()
    return {"scope": "committed", "tokens": requested, "cost": price}


def reconcile_task_budget(
    db: Session, task: SuperAgentTask, reservation: dict[str, Any] | None, actual_tokens: int, actual_cost: float, *,
    uncertain: bool = False, charge_actual: bool = False,
) -> None:
    """释放未使用的预留。供应商实报用量才计入硬额度，中断调用记为不确定。"""
    if not reservation:
        return
    if reservation.get("scope") == "local":
        usage = dict(task.usage_json or {})
        _settle(usage, reservation, actual_tokens, actual_cost, uncertain=uncertain, charge_actual=charge_actual)
        task.usage_json = usage
        return
    task_id = task.id
    db.commit()
    with SessionLocal() as side:
        locked = side.scalar(select(SuperAgentTask).where(SuperAgentTask.id == task_id).with_for_update())
        if locked is None:
            return
        usage = dict(locked.usage_json or {})
        _settle(usage, reservation, actual_tokens, actual_cost, uncertain=uncertain, charge_actual=charge_actual)
        locked.usage_json = usage
        side.commit()
    db.expire_all()


def _remaining(task: SuperAgentTask, usage: dict[str, Any]) -> int:
    spent = int(usage.get("charged_tokens") or 0) + int(usage.get("reserved_tokens") or 0)
    return int(task.token_budget) - spent


def _reserve_local(task: SuperAgentTask, tokens: int, cost: float) -> dict[str, Any]:
    usage = dict(task.usage_json or {})
    if _remaining(task, usage) < tokens:
        raise AppError(429, "BUDGET_EXCEEDED", "剩余预算不足，已拒绝本次模型或工具调用")
    _hold(usage, tokens, cost)
    task.usage_json = usage
    return {"scope": "local", "tokens": tokens, "cost": cost}


def _hold(usage: dict[str, Any], tokens: int, cost: float) -> None:
    usage["reserved_tokens"] = int(usage.get("reserved_tokens") or 0) + tokens
    usage["reserved_cost_usd"] = round(float(usage.get("reserved_cost_usd") or 0) + cost, 6)


def _settle(
    usage: dict[str, Any], reservation: dict[str, Any], actual_tokens: int, actual_cost: float, *,
    uncertain: bool, charge_actual: bool,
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
