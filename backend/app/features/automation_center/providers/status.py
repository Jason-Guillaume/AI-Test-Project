"""共享的外部运行状态映射。

将 Jenkins 构建结果及常见 CI 平台状态归一化为平台统一执行状态，
未知状态保持 RUNNING，避免提前结束正在进行的构建。
"""

from __future__ import annotations

_STATUS_MAP = {
    "SUCCESS": "SUCCESS",
    "SUCCEEDED": "SUCCESS",
    "PASS": "SUCCESS",
    "PASSED": "SUCCESS",
    "FAIL": "FAILED",
    "FAILED": "FAILED",
    "ERROR": "FAILED",
    "FAILURE": "FAILED",
    "UNSTABLE": "FAILED",
    "RUNNING": "RUNNING",
    "IN_PROGRESS": "RUNNING",
    "BUILDING": "RUNNING",
    "NOT_STARTED": "PENDING",
    "PENDING": "PENDING",
    "WAITING": "PENDING",
    "QUEUED": "PENDING",
    "CANCEL": "CANCELLED",
    "CANCELED": "CANCELLED",
    "CANCELLED": "CANCELLED",
    "ABORTED": "CANCELLED",
    "NOT_BUILT": "CANCELLED",
    "TIMEOUT": "TIMEOUT",
    "TIMED_OUT": "TIMEOUT",
    "PARTIALLY_SUCCEEDED": "FAILED",
    "REJECTED": "FAILED",
}


def map_external_status(payload: dict | str | None) -> str:
    """把常见 CI / Jenkins 构建状态归一化；未知状态保持运行中，避免提前结束。"""
    if isinstance(payload, str):
        return _STATUS_MAP.get(payload.strip().upper(), "RUNNING")
    if not isinstance(payload, dict):
        return "RUNNING"
    if payload.get("building") is True or payload.get("inProgress") is True:
        return "RUNNING"
    raw = str(payload.get("result") or payload.get("statusLabel") or payload.get("status") or "").strip().upper()
    if raw:
        return _STATUS_MAP.get(raw, "RUNNING")
    return "RUNNING"
