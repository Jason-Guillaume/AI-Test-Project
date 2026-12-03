"""审计与日志敏感信息自动脱敏工具。

用于在写入 AuditLog.detail 或输出结构化日志前递归遮蔽密码、令牌、密钥与认证头。
"""
from __future__ import annotations

import re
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

_INLINE_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{16,}"),
    re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|secret|password|passwd|token)\s*([:=])\s*([^\s,'\"&;]{4,})"),
)

_PUBLIC_TOKEN_PATH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(/api/v1/public/reports/)([^/?#\s\"']+)"),
    re.compile(r"(/public/reports/)([^/?#\s\"']+)"),
    re.compile(r"(/api/v1/public/defects/)([^/?#\s\"']+)"),
    re.compile(r"(/public/defects/)([^/?#\s\"']+)"),
)


def redact_request_path(path: str) -> str:
    """脱敏 URL 路径中的公开分享令牌，保留路由模板与报告版本号便于排查。"""
    redacted = path
    for pat in _PUBLIC_TOKEN_PATH_PATTERNS:
        redacted = pat.sub(rf"\1{MASK_PLACEHOLDER}", redacted)
    return redacted


def is_sensitive_key(key: str) -> bool:
    """判断字段名是否命中敏感信息脱敏规则。"""
    lowered = key.strip().lower()
    return any(fragment in lowered for fragment in SENSITIVE_KEY_FRAGMENTS)


def redact_sensitive_text(text: str) -> str:
    """对自由文本中内联出现的密钥、Bearer 令牌与键值凭据执行正则遮蔽。"""
    redacted = text
    for idx, pat in enumerate(_INLINE_SECRET_PATTERNS):
        if idx == 3:
            redacted = pat.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK_PLACEHOLDER}", redacted)
        else:
            redacted = pat.sub(MASK_PLACEHOLDER, redacted)
    return redacted


def redact_sensitive_data(value: Any, *, max_depth: int = 8) -> Any:
    """递归脱敏嵌套字典/列表及字符串中的敏感字段与内联凭据，避免明文凭据进入审计与事件流。"""
    if max_depth <= 0:
        return MASK_PLACEHOLDER
    if isinstance(value, str):
        return redact_sensitive_text(value)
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
