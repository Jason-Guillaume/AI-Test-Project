"""知识摘要集中式预算策略、预估计划与并发安全原子账本（K07）。

职责边界：
- 统一管理输入/输出/总 Token 上限、最大调用次数、可选费用上限与墙钟时间上限；
- 定价未知时必须显式返回 `cost_known=False` 与 `estimated_cost_usd=None`，严禁伪造 `$0` 费用；
- 每次出站模型调用前通过互斥锁执行原子预留（`reserve`），防止并发超额放行；
- 调用返回或超时不确定时通过 `reconcile` 对账，缺失用量或超时场景保留保守预留并标记 `usage_uncertain=True`。
"""
from __future__ import annotations

import math
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from app.core.errors import AppError
from app.modules.knowledge.summaries import budget_validation as _bv

DEFAULT_SYSTEM_PROMPT_OVERHEAD_TOKENS, DEFAULT_USER_PROMPT_OVERHEAD_TOKENS = 350, 250


class SummaryBudgetExceededError(AppError):
    """摘要预算超限异常（阻止继续发起出站模型调用）。"""

    def __init__(self, message: str, *, limit_kind: str = "budget") -> None:
        super().__init__(429, "SUMMARY_BUDGET_EXCEEDED", message)
        self.failure_category = "budget_exceeded"
        self.limit_kind = limit_kind


class SummaryBudgetPersistenceError(SummaryBudgetExceededError):
    """预算状态持久化失败或租约/取消阻断异常（严格 fail-closed，严禁继续出站调用）。"""

    def __init__(self, message: str, *, limit_kind: str = "persistence_failed") -> None:
        super().__init__(message, limit_kind=limit_kind)
        self.code = "SUMMARY_BUDGET_PERSISTENCE_FAILED"
        self.failure_category = limit_kind


@dataclass(frozen=True)
class SummaryBudgetPolicy:
    """摘要任务硬预算上限与重试/定价策略。"""

    max_input_tokens: int = 24_000
    max_output_tokens: int = 8_000
    max_calls: int = 20
    max_total_tokens: int = 32_000
    max_cost_usd: float | None = None
    max_wall_clock_seconds: float = 180.0
    input_cost_per_1k_usd: float | None = None
    output_cost_per_1k_usd: float | None = None
    max_retries: int = 2
    max_retry_after_seconds: float = 15.0
    system_prompt_overhead_tokens: int = DEFAULT_SYSTEM_PROMPT_OVERHEAD_TOKENS
    user_prompt_overhead_tokens: int = DEFAULT_USER_PROMPT_OVERHEAD_TOKENS

    @property
    def pricing_known(self) -> bool:
        """仅当输入与输出单价均为已知非负数时，费用估算才视为已知。"""
        in_p, out_p = self.input_cost_per_1k_usd, self.output_cost_per_1k_usd
        return in_p is not None and out_p is not None and in_p >= 0.0 and out_p >= 0.0

    def estimate_cost_usd(self, input_tokens: int, output_tokens: int) -> float | None:
        """按已知单价估算美元费用；定价未知时恒返回 None，绝不伪造 0 费用。"""
        if not self.pricing_known:
            return None
        in_cost = (max(0, int(input_tokens)) / 1000.0) * float(self.input_cost_per_1k_usd or 0.0)
        out_cost = (max(0, int(output_tokens)) / 1000.0) * float(self.output_cost_per_1k_usd or 0.0)
        return round(in_cost + out_cost, 6)

    @classmethod
    def from_kb_config(
        cls, config_json: dict[str, Any] | None, *, pricing: dict[str, float] | None = None
    ) -> SummaryBudgetPolicy:
        """从知识库 `summary_config_json` 与可选模型定价严格构造有界预算策略（拒绝零值/负数/非有限/静默放宽）。"""
        cfg = config_json if isinstance(config_json, dict) else {}
        max_in = _bv.parse_bounded_int(cfg, "max_input_tokens", default=24_000, min_v=100, max_v=10_000_000)
        max_out = _bv.parse_bounded_int(cfg, "max_output_tokens", default=8_000, min_v=64, max_v=2_000_000)
        raw_total = cfg.get("max_total_tokens")
        if raw_total is None:
            max_total = max_in + max_out
        else:
            max_total = _bv.parse_bounded_int(cfg, "max_total_tokens", default=max_in + max_out, min_v=164, max_v=12_000_000)
            if max_total < max_in + max_out:
                raise AppError(422, "INVALID_BUDGET_POLICY", f"总 Token 上限（{max_total}）不得小于单次输入与输出上限之和（{max_in + max_out}）")
        max_calls = _bv.parse_bounded_int(cfg, "max_calls", default=20, min_v=1, max_v=1000)
        wall_key = "max_wall_clock_seconds" if "max_wall_clock_seconds" in cfg and cfg.get("max_wall_clock_seconds") is not None else "timeout_seconds"
        wall_clock = _bv.parse_bounded_float(cfg, wall_key, default=180.0, min_v=5.0, max_v=3600.0)
        max_retries = _bv.parse_bounded_int(cfg, "max_retries", default=2, min_v=0, max_v=3)
        max_cost = _bv.parse_optional_positive_float(cfg, "max_cost_usd", max_v=1000.0)
        in_p = pricing.get("input_cost_per_1k_usd") if isinstance(pricing, dict) else None
        out_p = pricing.get("output_cost_per_1k_usd") if isinstance(pricing, dict) else None
        return cls(
            max_input_tokens=max_in, max_output_tokens=max_out, max_calls=max_calls, max_total_tokens=max_total,
            max_cost_usd=max_cost, max_wall_clock_seconds=wall_clock,
            input_cost_per_1k_usd=float(in_p) if in_p is not None else None,
            output_cost_per_1k_usd=float(out_p) if out_p is not None else None, max_retries=max_retries,
        )

    def limits_dict(self) -> dict[str, Any]:
        return {
            "max_input_tokens": self.max_input_tokens, "max_output_tokens": self.max_output_tokens,
            "max_total_tokens": self.max_total_tokens, "max_calls": self.max_calls,
            "max_cost_usd": self.max_cost_usd, "max_wall_clock_seconds": self.max_wall_clock_seconds,
        }

    def to_dict(self) -> dict[str, Any]:
        """导出可 JSON 序列化的冻结预算策略快照。"""
        return {
            "max_input_tokens": self.max_input_tokens, "max_output_tokens": self.max_output_tokens,
            "max_calls": self.max_calls, "max_total_tokens": self.max_total_tokens,
            "max_cost_usd": self.max_cost_usd, "max_wall_clock_seconds": self.max_wall_clock_seconds,
            "input_cost_per_1k_usd": self.input_cost_per_1k_usd, "output_cost_per_1k_usd": self.output_cost_per_1k_usd,
            "max_retries": self.max_retries, "max_retry_after_seconds": self.max_retry_after_seconds,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> SummaryBudgetPolicy:
        """从任务冻结配置恢复预算策略。"""
        if not isinstance(data, dict) or not data:
            return cls()
        in_p, out_p = data.get("input_cost_per_1k_usd"), data.get("output_cost_per_1k_usd")
        pricing = {"input_cost_per_1k_usd": float(in_p), "output_cost_per_1k_usd": float(out_p)} if (in_p is not None and out_p is not None) else None
        policy = cls.from_kb_config(data, pricing=pricing)
        if data.get("max_retry_after_seconds") is not None:
            return cls(**{**policy.to_dict(), "max_retry_after_seconds": max(0.0, float(data["max_retry_after_seconds"]))})
        return policy


@dataclass(slots=True)
class BudgetReservation:
    """单次模型调用的原子预算预留凭证。"""

    reservation_id: str
    estimated_input: int
    estimated_output: int
    estimated_cost_usd: float | None
    reconciled: bool = False


def estimate_text_tokens(text: str, *, chars_per_token: float = 2.0) -> int:
    """保守估算中英文混合文本的 Token 数量（向上取整，最小为 1）。"""
    if not text:
        return 0
    ratio = max(1.0, float(chars_per_token))
    return max(1, math.ceil(len(text) / ratio))


def plan_budget(
    policy: SummaryBudgetPolicy, *, source_chars: int = 0, partition_count: int = 1,
    reduction_calls: int = 0, per_call_output_tokens: int = 1200, chars_per_token: float = 2.0,
) -> dict[str, Any]:
    """派发前保守预估摘要任务预算，含提示词开销、分区/归并调用次数与有界重试余量。"""
    partitions, reductions = max(1, int(partition_count)), max(0, int(reduction_calls))
    planned_calls = partitions + reductions
    prompt_overhead = max(0, policy.system_prompt_overhead_tokens) + max(0, policy.user_prompt_overhead_tokens)
    content_tokens = math.ceil(max(0, int(source_chars)) / max(1.0, float(chars_per_token))) if source_chars > 0 else 0
    estimated_input = content_tokens + (planned_calls * prompt_overhead) + reductions * max(256, int(per_call_output_tokens) // 2)
    estimated_output = planned_calls * max(128, int(per_call_output_tokens))
    estimated_total = estimated_input + estimated_output
    retry_allowance_calls = planned_calls * max(0, int(policy.max_retries))
    cost_known, estimated_cost = policy.pricing_known, policy.estimate_cost_usd(estimated_input, estimated_output)
    violations: list[str] = []
    if planned_calls > policy.max_calls:
        violations.append(f"计划调用次数（{planned_calls}）超出上限（{policy.max_calls}）")
    if estimated_input > policy.max_input_tokens:
        violations.append(f"预估输入 Token（{estimated_input}）超出上限（{policy.max_input_tokens}）")
    if estimated_output > policy.max_output_tokens:
        violations.append(f"预估输出 Token（{estimated_output}）超出上限（{policy.max_output_tokens}）")
    if estimated_total > policy.max_total_tokens:
        violations.append(f"预估总 Token（{estimated_total}）超出上限（{policy.max_total_tokens}）")
    if policy.max_cost_usd is not None and not cost_known:
        violations.append("已配置费用上限但模型单价未知，无法安全放行付费调用")
    elif policy.max_cost_usd is not None and cost_known and estimated_cost is not None and estimated_cost > policy.max_cost_usd:
        violations.append(f"预估费用（${estimated_cost:.6f}）超出上限（${policy.max_cost_usd:.6f}）")
    return {
        "partition_calls": partitions, "reduction_calls": reductions, "planned_calls": planned_calls,
        "retry_allowance_calls": retry_allowance_calls, "max_calls_with_retries": planned_calls + retry_allowance_calls,
        "prompt_overhead_tokens_per_call": prompt_overhead,
        "estimated_input_tokens": estimated_input, "estimated_output_tokens": estimated_output,
        "estimated_total_tokens": estimated_total, "cost_known": cost_known, "estimated_cost_usd": estimated_cost,
        "within_policy": len(violations) == 0, "violations": violations, "limits": policy.limits_dict(),
    }


def _extract_reported_usage(actual_usage: dict[str, Any] | None) -> tuple[int, int, bool]:
    """解析上游返回的实际用量；若缺失或全为 0 则判定为未上报。"""
    if not isinstance(actual_usage, dict) or actual_usage.get("usage_reported") is False:
        return 0, 0, False
    p_t, c_t, t_t = actual_usage.get("prompt_tokens"), actual_usage.get("completion_tokens"), actual_usage.get("total_tokens")
    p_val = int(p_t) if isinstance(p_t, int) and p_t >= 0 else 0
    c_val = int(c_t) if isinstance(c_t, int) and c_t >= 0 else 0
    t_val = int(t_t) if isinstance(t_t, int) and t_t >= 0 else 0
    if p_val > 0 or c_val > 0:
        return p_val, c_val, True
    return (t_val, 0, True) if t_val > 0 else (0, 0, False)


class SummaryBudgetLedger:
    """线程安全的摘要预算原子账本（预留 -> 持久落盘 -> 执行 -> 实耗对账）。"""

    def __init__(
        self, policy: SummaryBudgetPolicy, *,
        clock: Callable[[], float] = time.monotonic, on_state_change: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.policy, self._clock, self._started_at, self._elapsed_offset = policy, clock, clock(), 0.0
        self._on_state_change, self._lock = on_state_change, threading.Lock()
        self._completed_calls = self._reserved_calls = 0
        self._actual_input_tokens = self._actual_output_tokens = 0
        self._reserved_input_tokens = self._reserved_output_tokens = 0
        self._uncertain_calls = self._uncertain_tokens = 0
        self._usage_uncertain = self._budget_exceeded = self.had_unresolved_inflight_recovery = False
        self._limit_kind = ""
        self._active: dict[str, BudgetReservation] = {}
        self._recovered_reservation_ids: list[str] = []

    def _fold_unresolved_snapshot(self, snapshot: dict[str, Any]) -> None:
        """崩溃恢复时将未结清在途预留保守折算入实耗，按 reservation_id 去重防重复计费。"""
        raw_rec = snapshot.get("recovered_reservation_ids")
        if isinstance(raw_rec, list):
            self._recovered_reservation_ids = [str(x) for x in raw_rec if str(x)][-200:]
        seen = set(self._recovered_reservation_ids)
        raw_active = snapshot.get("active_reservations")
        if isinstance(raw_active, list) and raw_active:
            for item in raw_active:
                rid = str(item.get("reservation_id") or "") if isinstance(item, dict) else ""
                if not isinstance(item, dict) or (rid and rid in seen):
                    continue
                est_in = max(0, int(item.get("estimated_input_tokens") or item.get("estimated_input") or 0))
                est_out = max(0, int(item.get("estimated_output_tokens") or item.get("estimated_output") or 0))
                self._completed_calls += 1
                self._actual_input_tokens, self._actual_output_tokens = self._actual_input_tokens + est_in, self._actual_output_tokens + est_out
                self._uncertain_calls, self._uncertain_tokens = self._uncertain_calls + 1, self._uncertain_tokens + est_in + est_out
                self._usage_uncertain = self.had_unresolved_inflight_recovery = True
                if rid:
                    seen.add(rid)
                    self._recovered_reservation_ids.append(rid)
        else:
            rem_calls = max(0, int(snapshot.get("in_flight_calls") or snapshot.get("reserved_calls") or 0))
            if rem_calls > 0:
                rem_in, rem_out = max(0, int(snapshot.get("reserved_input_tokens") or 0)), max(0, int(snapshot.get("reserved_output_tokens") or 0))
                self._completed_calls, self._uncertain_calls = self._completed_calls + rem_calls, self._uncertain_calls + rem_calls
                self._actual_input_tokens, self._actual_output_tokens = self._actual_input_tokens + rem_in, self._actual_output_tokens + rem_out
                self._uncertain_tokens += rem_in + rem_out
                self._usage_uncertain = self.had_unresolved_inflight_recovery = True
        self._recovered_reservation_ids = self._recovered_reservation_ids[-200:]

    @classmethod
    def from_snapshot(
        cls, policy: SummaryBudgetPolicy, snapshot: dict[str, Any] | None, *,
        clock: Callable[[], float] = time.monotonic, on_state_change: Callable[[dict[str, Any]], None] | None = None,
    ) -> SummaryBudgetLedger:
        """从持久化账本快照水合账本，折算未结清在途预留，确保重试或跨批续跑绝不重置累计消耗。"""
        ledger = cls(policy, clock=clock, on_state_change=on_state_change)
        if not isinstance(snapshot, dict) or not snapshot:
            return ledger
        ledger._completed_calls = max(0, int(snapshot.get("calls") or 0))
        ledger._actual_input_tokens = max(0, int(snapshot.get("input_tokens") or 0))
        ledger._actual_output_tokens = max(0, int(snapshot.get("output_tokens") or 0))
        ledger._uncertain_calls = max(0, int(snapshot.get("uncertain_calls") or 0))
        ledger._uncertain_tokens = max(0, int(snapshot.get("uncertain_tokens") or 0))
        ledger._usage_uncertain = bool(snapshot.get("usage_uncertain", False))
        ledger._elapsed_offset = max(0.0, float(snapshot.get("elapsed_seconds") or 0.0))
        ledger._budget_exceeded = bool(snapshot.get("budget_exceeded", False))
        ledger._limit_kind = str(snapshot.get("limit_kind") or "")
        ledger._fold_unresolved_snapshot(snapshot)
        return ledger

    def remaining_wall_clock_seconds(self) -> float:
        """返回当前剩余墙钟秒数（供重试退避封顶）。"""
        elapsed = self._elapsed_offset + max(0.0, self._clock() - self._started_at)
        return max(0.0, self.policy.max_wall_clock_seconds - elapsed)

    def _emit_state(self) -> None:
        if self._on_state_change is not None:
            self._on_state_change(self.snapshot())

    def _check_caps_locked(self, est_in: int, est_out: int) -> float | None:
        elapsed = self._elapsed_offset + max(0.0, self._clock() - self._started_at)
        if elapsed >= self.policy.max_wall_clock_seconds:
            raise SummaryBudgetExceededError(f"摘要任务执行耗时已达 {elapsed:.1f}s，超出墙钟上限 {self.policy.max_wall_clock_seconds:.1f}s", limit_kind="wall_clock")
        if self.policy.max_cost_usd is not None and not self.policy.pricing_known:
            raise SummaryBudgetExceededError("已配置费用上限但模型单价未知，已阻断付费调用", limit_kind="pricing_unknown")
        proj_calls = self._completed_calls + self._reserved_calls + 1
        if proj_calls > self.policy.max_calls:
            raise SummaryBudgetExceededError(f"摘要模型调用次数将达 {proj_calls}，超出上限 {self.policy.max_calls}", limit_kind="calls")
        proj_in = self._actual_input_tokens + self._reserved_input_tokens + est_in
        if proj_in > self.policy.max_input_tokens:
            raise SummaryBudgetExceededError(f"摘要输入 Token 将达 {proj_in}，超出上限 {self.policy.max_input_tokens}", limit_kind="input_tokens")
        proj_out = self._actual_output_tokens + self._reserved_output_tokens + est_out
        if proj_out > self.policy.max_output_tokens:
            raise SummaryBudgetExceededError(f"摘要输出 Token 将达 {proj_out}，超出上限 {self.policy.max_output_tokens}", limit_kind="output_tokens")
        proj_total = proj_in + proj_out
        if proj_total > self.policy.max_total_tokens:
            raise SummaryBudgetExceededError(f"摘要总 Token 将达 {proj_total}，超出上限 {self.policy.max_total_tokens}", limit_kind="total_tokens")
        proj_cost = self.policy.estimate_cost_usd(proj_in, proj_out)
        if self.policy.max_cost_usd is not None and self.policy.pricing_known and proj_cost is not None and proj_cost > self.policy.max_cost_usd:
            raise SummaryBudgetExceededError(f"摘要累计预估费用将达 ${proj_cost:.6f}，超出上限 ${self.policy.max_cost_usd:.6f}", limit_kind="cost_usd")
        return self.policy.estimate_cost_usd(est_in, est_out)

    def _pop_reservation_locked(self, reservation_id: str) -> BudgetReservation | None:
        active = self._active.pop(reservation_id, None)
        if active is not None:
            self._reserved_calls = max(0, self._reserved_calls - 1)
            self._reserved_input_tokens = max(0, self._reserved_input_tokens - active.estimated_input)
            self._reserved_output_tokens = max(0, self._reserved_output_tokens - active.estimated_output)
        return active

    def reserve(self, estimated_input: int, estimated_output: int) -> BudgetReservation:
        """在出站调用前原子预留预算并强制落盘；任一上限或持久化失败均回滚预留并阻断调用。"""
        est_in, est_out = max(0, int(estimated_input)), max(0, int(estimated_output))
        with self._lock:
            try:
                est_cost = self._check_caps_locked(est_in, est_out)
            except SummaryBudgetExceededError as exc:
                self._budget_exceeded, self._limit_kind = True, exc.limit_kind
                exceeded = exc
            else:
                exceeded = None
                res = BudgetReservation(uuid.uuid4().hex[:12], est_in, est_out, est_cost)
                self._reserved_calls += 1
                self._reserved_input_tokens += est_in
                self._reserved_output_tokens += est_out
                self._active[res.reservation_id] = res
        if exceeded is not None:
            try:
                self._emit_state()
            except Exception:  # noqa: BLE001
                pass
            raise exceeded
        try:
            self._emit_state()
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._pop_reservation_locked(res.reservation_id)
            if isinstance(exc, SummaryBudgetExceededError):
                raise
            raise SummaryBudgetPersistenceError(f"预算预留持久化失败：{exc}", limit_kind="persistence_failed") from exc
        return res

    def reconcile(
        self, reservation: BudgetReservation, actual_usage: dict[str, Any] | None = None, *, uncertain: bool = False
    ) -> None:
        """按上游实耗对账；若上游未上报用量或调用超时不确定，则保留保守预留并标记 `usage_uncertain=True`。"""
        with self._lock:
            active = self._pop_reservation_locked(reservation.reservation_id)
            if active is not None:
                active.reconciled = True
                self._completed_calls += 1
                reported_in, reported_out, has_reported = _extract_reported_usage(actual_usage)
                if uncertain or not has_reported:
                    self._usage_uncertain = True
                    self._uncertain_calls += 1
                    self._uncertain_tokens += active.estimated_input + active.estimated_output
                    self._actual_input_tokens += active.estimated_input
                    self._actual_output_tokens += active.estimated_output
                else:
                    self._actual_input_tokens += reported_in
                    self._actual_output_tokens += reported_out
        if active is not None:
            self._emit_state()

    def release_unused(self, reservation: BudgetReservation) -> None:
        """仅用于请求未发往网络前的本地校验失败场景，释放未消耗的预留。"""
        with self._lock:
            active = self._pop_reservation_locked(reservation.reservation_id)
            if active is not None:
                active.reconciled = True
        if active is not None:
            self._emit_state()

    def snapshot(self) -> dict[str, Any]:
        """导出脱敏的预算账本快照（供任务结果与观测面持久化）。"""
        with self._lock:
            total_in = self._actual_input_tokens + self._reserved_input_tokens
            total_out = self._actual_output_tokens + self._reserved_output_tokens
            elapsed = self._elapsed_offset + max(0.0, self._clock() - self._started_at)
            return {
                "calls": self._completed_calls, "in_flight_calls": self._reserved_calls,
                "input_tokens": self._actual_input_tokens, "output_tokens": self._actual_output_tokens,
                "total_tokens": self._actual_input_tokens + self._actual_output_tokens,
                "reserved_input_tokens": self._reserved_input_tokens, "reserved_output_tokens": self._reserved_output_tokens,
                "active_reservations": [
                    {"reservation_id": r.reservation_id, "estimated_input_tokens": r.estimated_input, "estimated_output_tokens": r.estimated_output}
                    for r in self._active.values()
                ],
                "recovered_reservation_ids": list(self._recovered_reservation_ids[-200:]),
                "usage_uncertain": self._usage_uncertain, "uncertain_calls": self._uncertain_calls,
                "uncertain_tokens": self._uncertain_tokens, "budget_exceeded": self._budget_exceeded,
                "limit_kind": self._limit_kind, "cost_known": self.policy.pricing_known,
                "estimated_cost_usd": self.policy.estimate_cost_usd(total_in, total_out),
                "elapsed_seconds": round(elapsed, 3), "limits": self.policy.limits_dict(),
            }
