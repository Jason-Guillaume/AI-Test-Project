"""通知消息脱敏器：确保站内通知、飞书群消息与投递日志不泄露密钥、令牌或敏感环境变量。"""
from __future__ import annotations

import re
from urllib.parse import urlparse

_SENSITIVE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(authorization\s*[:=]\s*)[^\s,;\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:api[_-]?key|secret|token|password|passwd|cookie|access_key)\s*[:=]\s*)[^\s,;\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)sk-[A-Za-z0-9]{16,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"(?i)postgres(?:ql)?(?:\+psycopg)?://[^@\s]+@"), "postgresql://[REDACTED]@"),
]


def sanitize_message_text(text: str, *, max_length: int = 2000) -> str:
    """对通知标题/正文进行敏感凭据脱敏与长度截断。"""
    cleaned = text or ""
    for pattern, repl in _SENSITIVE_PATTERNS:
        cleaned = pattern.sub(repl, cleaned)
    if len(cleaned) > max_length:
        cleaned = f"{cleaned[:max_length - 3]}..."
    return cleaned


def mask_webhook_url(url: str) -> str:
    """将 Webhook URL 脱敏为仅保留协议、域名与末 4 位，防止完整 hook 令牌泄露。"""
    parsed = urlparse(url.strip())
    tail = parsed.path[-4:] if len(parsed.path) >= 4 else "****"
    host = parsed.netloc or "unknown"
    return f"{parsed.scheme}://{host}/***/{tail}"
