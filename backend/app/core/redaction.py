"""审计与日志敏感信息自动脱敏工具。

用于在写入 AuditLog.detail 或输出结构化日志前递归遮蔽密码、令牌、密钥与认证头。
"""
from __future__ import annotations

from typing import Any

SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "private_key",
    "credential",
    "encrypted_value",
)

MASK_PLACEHOLDER = "***REDACTED***"


def is_sensitive_key(key: str) -> bool:
    """判断字段名是否命中敏感信息脱敏规则。"""
    lowered = key.strip().lower()
    return any(fragment in lowered for fragment in SENSITIVE_KEY_FRAGMENTS)


def redact_sensitive_data(value: Any, *, max_depth: int = 8) -> Any:
    """递归脱敏嵌套字典/列表中的敏感字段值，避免明文凭据进入审计日志。"""
    if max_depth <= 0:
        return MASK_PLACEHOLDER
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if is_sensitive_key(key_str):
                result[key_str] = MASK_PLACEHOLDER
            else:
                result[key_str] = redact_sensitive_data(v, max_depth=max_depth - 1)
        return result
    if isinstance(value, list):
        return [redact_sensitive_data(item, max_depth=max_depth - 1) for item in value]
    if isinstance(value, tuple):
        return [redact_sensitive_data(item, max_depth=max_depth - 1) for item in value]
    return value
