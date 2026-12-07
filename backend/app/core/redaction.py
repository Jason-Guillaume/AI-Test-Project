"""审计、日志、清单视图与导出面的结构化递归敏感信息脱敏工具。

覆盖：
1. 深层嵌套字典/列表/元组与 JSON 字符串内容；
2. 显式敏感标记（{"__sensitive__": True, "value": ...}）与字段名匹配；
3. URL userinfo（user:pass@host）与敏感查询参数（?token=...&api_key=...）；
4. 内联 Bearer/Basic/JWT/常见密钥前缀及已知明文凭据（含 URL 编码与 Base64 形式）擦除；
5. 未知非原生对象保守替换为脱敏占位符，绝不原样泄漏。
"""
from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit, urlunsplit

SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_key",
    "private_key",
    "client_secret",
    "authorization",
    "auth",
    "cookie",
    "session",
    "credential",
    "encrypted_value",
    "ciphertext",
    "bearer",
    "signature",
    "sig",
    "sign",
    "jwt",
    "otp",
    "pin",
    "x-api-key",
    "x-auth",
)

# 避免误伤常见非敏感业务字段名（如 auth_type、author、authorize_count、total_tokens、token_type 等）
_BENIGN_KEY_EXACT = frozenset({
    "auth_type",
    "author",
    "author_id",
    "author_name",
    "authorized",
    "authorized_target",
    "token_type",
    "has_sensitive_material",
    "has_redacted_headers",
    "credential_refs",
    "credential_names",
    "key_id",
    "case_key",
    "source_key",
    "canonical_key",
    "parameter_key",
    "dedupe_key",
    "idempotency_key",
    "concurrency_key",
    "requirement_key",
    "import_key",
    "defect_key",
    "operation_key",
    "public_key_id",
    "sign_off",
})

MASK_PLACEHOLDER = "***REDACTED***"

_INLINE_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}\b"),
    re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._+/=-]{8,}"),
    re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
        r"secret|password|passwd|token|signature|sig)\s*([:=])\s*([^\s,'\"&;<>]{3,})"
    ),
)

_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)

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


def is_sensitive_key(key: str, *, strict_header_mode: bool = False) -> bool:
    """判断字段名是否命中敏感信息脱敏规则。"""
    lowered = key.strip().lower()
    if not lowered or lowered in _BENIGN_KEY_EXACT:
        return False
    if lowered.endswith("_count") or lowered.endswith("_at") or lowered.endswith("_id") or lowered.endswith("_ids"):
        return False
    if strict_header_mode and ("key" in lowered or "token" in lowered or "auth" in lowered):
        return True
    return any(fragment in lowered for fragment in SENSITIVE_KEY_FRAGMENTS)


def redact_url(url: str) -> str:
    """脱敏 URL 中的 userinfo（user:pass@）与敏感查询参数，保留非敏感路径与主机便于定位。"""
    if not url or not isinstance(url, str):
        return url
    try:
        parsed = urlsplit(url)
    except ValueError:
        return MASK_PLACEHOLDER

    netloc = parsed.netloc
    if "@" in netloc:
        _, host_part = netloc.rsplit("@", 1)
        netloc = f"{MASK_PLACEHOLDER}@{host_part}"

    query = parsed.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        redacted_pairs: list[tuple[str, str]] = []
        for k, v in pairs:
            if is_sensitive_key(k, strict_header_mode=True):
                redacted_pairs.append((k, MASK_PLACEHOLDER))
            else:
                redacted_pairs.append((k, redact_sensitive_text(v)))
        query = urlencode(redacted_pairs, doseq=True)

    path = redact_request_path(parsed.path)
    return urlunsplit((parsed.scheme, netloc, path, query, ""))


def _scrub_known_secrets(text: str, known_secrets: Iterable[str] | None) -> str:
    if not known_secrets or not text:
        return text
    out = text
    variants: list[str] = []
    for raw in known_secrets:
        if not raw or len(raw) < 3:
            continue
        variants.append(raw)
        variants.append(quote(raw, safe=""))
        variants.append(quote_plus(raw))
        try:
            b64 = base64.b64encode(raw.encode("utf-8")).decode("ascii")
            if len(b64) >= 6:
                variants.append(b64)
        except Exception:  # noqa: BLE001
            pass
    for token in sorted(set(variants), key=len, reverse=True):
        if token in out:
            out = out.replace(token, MASK_PLACEHOLDER)
    return out


def redact_sensitive_text(text: str, *, known_secrets: Iterable[str] | None = None) -> str:
    """对自由文本中的 URL 凭据/查询参数、分享令牌、内联密钥及已知明文执行彻底脱敏。"""
    if not text:
        return text
    redacted = redact_request_path(text)
    if "://" in redacted:
        redacted = _URL_RE.sub(lambda m: redact_url(m.group(0)), redacted)
    elif "?" in redacted and "=" in redacted and redacted.startswith("/"):
        # 处理相对路径带查询串（如 /echo?api_key=xxx）
        redacted = redact_url(redacted)
    for idx, pat in enumerate(_INLINE_SECRET_PATTERNS):
        if idx == 3:
            redacted = pat.sub(lambda m: f"{m.group(1)} {MASK_PLACEHOLDER}", redacted)
        elif idx == 4:
            redacted = pat.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK_PLACEHOLDER}", redacted)
        else:
            redacted = pat.sub(MASK_PLACEHOLDER, redacted)
    return _scrub_known_secrets(redacted, known_secrets)


def _maybe_redact_json_string(text: str, *, max_depth: int, known_secrets: Iterable[str] | None) -> str | None:
    stripped = text.strip()
    if len(stripped) < 2 or stripped[0] not in "{[":
        return None
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return None
    cleaned = redact_sensitive_data(parsed, max_depth=max_depth - 1, known_secrets=known_secrets)
    return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))


def redact_sensitive_data(
    value: Any,
    *,
    max_depth: int = 20,
    known_secrets: Iterable[str] | None = None,
    strict_header_mode: bool = False,
    sensitive_keys: set[str] | None = None,
) -> Any:
    """递归脱敏嵌套字典/列表/字符串/URL 与显式敏感元数据；未知对象保守替换为占位符。"""
    if max_depth <= 0:
        return MASK_PLACEHOLDER
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        json_redacted = _maybe_redact_json_string(value, max_depth=max_depth, known_secrets=known_secrets)
        if json_redacted is not None:
            return _scrub_known_secrets(json_redacted, known_secrets)
        return redact_sensitive_text(value, known_secrets=known_secrets)
    if isinstance(value, dict):
        if value.get("__sensitive__") is True or value.get("sensitive") is True:
            return MASK_PLACEHOLDER
        extra_keys = {k.lower() for k in (sensitive_keys or set())}
        result: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str.lower() in extra_keys or is_sensitive_key(key_str, strict_header_mode=strict_header_mode):
                result[key_str] = MASK_PLACEHOLDER
            else:
                result[key_str] = redact_sensitive_data(
                    v,
                    max_depth=max_depth - 1,
                    known_secrets=known_secrets,
                    strict_header_mode=strict_header_mode,
                    sensitive_keys=sensitive_keys,
                )
        return result
    if isinstance(value, (list, tuple)):
        return [
            redact_sensitive_data(
                item,
                max_depth=max_depth - 1,
                known_secrets=known_secrets,
                strict_header_mode=strict_header_mode,
                sensitive_keys=sensitive_keys,
            )
            for item in value
        ]
    # 未知复杂对象保守处理，避免 __repr__ 意外泄露敏感属性
    return MASK_PLACEHOLDER


def collect_potential_secrets(value: Any, *, max_depth: int = 20, strict_header_mode: bool = False) -> list[str]:
    """从可执行载荷中收集全部敏感明文值（含 URL userinfo 与敏感 query 值），供日志与响应擦除。"""
    found: set[str] = set()
    _walk_collect_secrets(value, found, max_depth=max_depth, strict_header_mode=strict_header_mode)
    return sorted(found, key=len, reverse=True)


def _walk_collect_secrets(value: Any, found: set[str], *, max_depth: int, strict_header_mode: bool) -> None:
    if max_depth <= 0 or value is None:
        return
    if isinstance(value, str):
        _extract_url_secrets(value, found)
        return
    if isinstance(value, dict):
        if value.get("__sensitive__") is True or value.get("sensitive") is True:
            raw_v = value.get("value")
            if isinstance(raw_v, str) and len(raw_v) >= 3:
                found.add(raw_v)
            return
        for k, v in value.items():
            key_str = str(k)
            if is_sensitive_key(key_str, strict_header_mode=strict_header_mode):
                _collect_leaf_strings(v, found, max_depth=max_depth - 1)
            else:
                _walk_collect_secrets(v, found, max_depth=max_depth - 1, strict_header_mode=strict_header_mode)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _walk_collect_secrets(item, found, max_depth=max_depth - 1, strict_header_mode=strict_header_mode)


def _collect_leaf_strings(value: Any, found: set[str], *, max_depth: int) -> None:
    if max_depth <= 0 or value is None:
        return
    if isinstance(value, str):
        val = value.strip()
        if len(val) >= 3 and not val.startswith("{{") and not val.startswith("${"):
            found.add(val)
            if val.lower().startswith(("bearer ", "basic ")):
                parts = val.split(None, 1)
                if len(parts) == 2 and len(parts[1]) >= 3:
                    found.add(parts[1])
    elif isinstance(value, dict):
        for v in value.values():
            _collect_leaf_strings(v, found, max_depth=max_depth - 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect_leaf_strings(item, found, max_depth=max_depth - 1)


def _extract_url_secrets(text: str, found: set[str]) -> None:
    if "://" not in text and "?" not in text:
        return
    candidates = _URL_RE.findall(text) if "://" in text else ([text] if text.startswith("/") and "?" in text else [])
    for candidate in candidates:
        try:
            parsed = urlsplit(candidate)
        except ValueError:
            continue
        if parsed.password and len(parsed.password) >= 3:
            found.add(parsed.password)
        if parsed.username and "@" in parsed.netloc and len(parsed.username) >= 3:
            found.add(parsed.username)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True):
            if is_sensitive_key(k, strict_header_mode=True) and len(v) >= 3:
                found.add(v)
