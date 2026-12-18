"""摘要预算策略数值边界与有限性严格校验辅助函数。"""
from __future__ import annotations

import math
from typing import Any

from app.core.errors import AppError


def parse_bounded_int(cfg: dict[str, Any], key: str, *, default: int, min_v: int, max_v: int) -> int:
    """解析有界整数配置，拒绝布尔值、非整数、零/负数或越界值，绝不静默放宽。"""
    if key not in cfg or cfg[key] is None:
        return default
    raw = cfg[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise AppError(422, "INVALID_BUDGET_POLICY", f"预算参数 {key} 必须为整数")
    if isinstance(raw, float) and (not math.isfinite(raw) or not raw.is_integer()):
        raise AppError(422, "INVALID_BUDGET_POLICY", f"预算参数 {key} 必须为有限整数")
    val = int(raw)
    if val < min_v or val > max_v:
        raise AppError(422, "INVALID_BUDGET_POLICY", f"预算参数 {key}={val} 超出合法范围 [{min_v}, {max_v}]")
    return val


def parse_bounded_float(cfg: dict[str, Any], key: str, *, default: float, min_v: float, max_v: float) -> float:
    """解析有界有限浮点数配置，拒绝布尔值、NaN/Inf 或越界值。"""
    if key not in cfg or cfg[key] is None:
        return default
    raw = cfg[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise AppError(422, "INVALID_BUDGET_POLICY", f"预算参数 {key} 必须为数字")
    val = float(raw)
    if not math.isfinite(val) or val < min_v or val > max_v:
        raise AppError(422, "INVALID_BUDGET_POLICY", f"预算参数 {key}={raw} 超出合法范围 [{min_v}, {max_v}]")
    return val


def parse_optional_positive_float(cfg: dict[str, Any], key: str, *, max_v: float) -> float | None:
    """解析可选正数费用上限，拒绝 0、负数、NaN/Inf 或越界值。"""
    if key not in cfg or cfg[key] is None:
        return None
    raw = cfg[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise AppError(422, "INVALID_BUDGET_POLICY", f"预算参数 {key} 必须为正数")
    val = float(raw)
    if not math.isfinite(val) or val <= 0.0 or val > max_v:
        raise AppError(422, "INVALID_BUDGET_POLICY", f"预算参数 {key}={raw} 必须位于 (0, {max_v}]")
    return val
