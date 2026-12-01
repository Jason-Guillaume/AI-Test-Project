"""服务端缺陷状态机：强制校验所有状态流转与外部受控回写边界。

参考 TestJam 与 OpenProject 缺陷工作流规范，严禁前端或外部调用直接跳过状态机修改任意状态。
"""
from __future__ import annotations

from app.core.errors import AppError

# 平台合法状态集合
VALID_STATUSES: tuple[str, ...] = (
    "待确认",
    "已确认",
    "处理中",
    "待复测",
    "已修复",
    "已关闭",
    "已拒绝",
    "重新打开",
)

# 服务端状态机合法流转矩阵（当前状态 -> 允许流转的目标状态集合）
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "待确认": {"已确认", "处理中", "已拒绝"},
    "已确认": {"处理中", "已修复", "待复测", "已拒绝"},
    "处理中": {"待复测", "已修复", "已拒绝"},
    "待复测": {"已修复", "已关闭", "重新打开", "处理中"},
    "已修复": {"待复测", "已关闭", "重新打开"},
    "已关闭": {"重新打开"},
    "已拒绝": {"重新打开", "已关闭"},
    "重新打开": {"已确认", "处理中", "已拒绝"},
}

# 外部飞书匿名分享仅允许提交的状态（语义归一化：已解决 -> 已修复）
EXTERNAL_STATUS_NORMALIZATION: dict[str, str] = {
    "已解决": "已修复",
    "待复测": "待复测",
    "已修复": "已修复",
}

# 缺陷工作流显式动作 -> 目标状态映射
ACTION_TARGET_STATUS: dict[str, str | None] = {
    "assign": None,  # 仅分配负责人，不强制变更状态
    "confirm": "已确认",
    "start": "处理中",
    "fix": "已修复",
    "retest": "待复测",
    "close": "已关闭",
    "reopen": "重新打开",
    "reject": "已拒绝",
}


def get_allowed_next_statuses(current_status: str) -> list[str]:
    """返回当前状态允许流转的下一状态列表。"""
    return sorted(ALLOWED_TRANSITIONS.get(current_status, set()))


def validate_status_transition(current_status: str, target_status: str) -> str:
    """严格校验服务端缺陷状态迁移；非法状态或越级流转抛出 400。"""
    if target_status not in VALID_STATUSES:
        raise AppError(400, "INVALID_DEFECT_STATUS", f"不支持的缺陷状态：{target_status}")
    if target_status == current_status:
        return target_status
    allowed = ALLOWED_TRANSITIONS.get(current_status, set())
    if target_status not in allowed:
        allowed_text = "、".join(sorted(allowed)) or "无"
        raise AppError(
            400,
            "INVALID_STATUS_TRANSITION",
            f"禁止从「{current_status}」直接流转到「{target_status}」，允许的目标状态：{allowed_text}",
        )
    return target_status


def validate_external_proposed_status(raw_status: str, current_status: str) -> str:
    """校验飞书匿名分享页提交的外部状态：仅允许「已解决」或「待复测」，并检查当前缺陷是否处于可修复状态。"""
    normalized = EXTERNAL_STATUS_NORMALIZATION.get(raw_status)
    if normalized is None:
        raise AppError(403, "EXTERNAL_STATUS_FORBIDDEN", f"外部匿名分享仅允许提交「已解决」或「待复测」，禁止提交「{raw_status}」")
    if current_status in {"已关闭", "已拒绝"}:
        raise AppError(400, "DEFECT_ALREADY_TERMINAL", f"当前缺陷处于「{current_status}」终态，无法通过外部链接直接回写")
    return normalized
