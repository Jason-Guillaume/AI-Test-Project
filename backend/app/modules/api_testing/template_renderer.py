"""请求模板渲染、路径参数替换、凭据安全注入与敏感信息脱敏模块。"""
from __future__ import annotations

import base64
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import CryptoKeyError, decrypt_secret, mask_secret
from app.core.errors import AppError
from app.core.redaction import MASK_PLACEHOLDER, redact_sensitive_data, redact_sensitive_text
from app.modules.projects.models import Credential

# 支持 {{var}} 与 ${var} 两种占位符（含 cred.xxx / env.xxx / global.xxx）
VAR_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}|\$\{\s*([a-zA-Z0-9_.-]+)\s*\}")
CRED_REF_PATTERN = re.compile(r"(?:\{\{\s*cred\.([a-zA-Z0-9_.-]+)\s*\}\}|\$\{\s*cred\.([a-zA-Z0-9_.-]+)\s*\})")
PATH_PARAM_PATTERN = re.compile(r"\{([a-zA-Z0-9_.-]+)\}|:([a-zA-Z0-9_.-]+)")


def render_template(value: Any, variables: dict[str, Any]) -> Any:
    """递归替换字符串、字典、列表中的 {{var}} 或 ${var} 变量占位符。"""
    if isinstance(value, str):
        def _repl(match: re.Match[str]) -> str:
            key = match.group(1) or match.group(2)
            if key in variables:
                return str(variables[key])
            return match.group(0)

        return VAR_PATTERN.sub(_repl, value)
    if isinstance(value, dict):
        return {k: render_template(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [render_template(v, variables) for v in value]
    return value


def resolve_path_params(path: str, path_params: dict[str, Any], variables: dict[str, Any]) -> str:
    """将 URL 路径中的 {id} 或 :id 占位符按 path_params / variables 替换为实际值。"""
    rendered_params = render_template(path_params or {}, variables)

    def _repl(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        if name in rendered_params and rendered_params[name] not in (None, ""):
            return str(rendered_params[name])
        if name in variables and variables[name] not in (None, ""):
            return str(variables[name])
        return match.group(0)

    return PATH_PARAM_PATTERN.sub(_repl, path)


def collect_credential_names(obj: Any, out: set[str] | None = None) -> set[str]:
    """递归提取对象中通过 {{cred.name}} / ${cred.name} 或 auth_config.credential_name 引用的凭据名。"""
    names = out if out is not None else set()
    if isinstance(obj, str):
        for m in CRED_REF_PATTERN.finditer(obj):
            names.add(m.group(1) or m.group(2))
    elif isinstance(obj, dict):
        cred_name = obj.get("credential_name")
        if isinstance(cred_name, str) and cred_name.strip():
            names.add(cred_name.strip())
        for v in obj.values():
            collect_credential_names(v, names)
    elif isinstance(obj, list):
        for v in obj:
            collect_credential_names(v, names)
    return names


def load_project_credentials(
    db: Session,
    project_id: int,
    *,
    referenced_objects: list[Any],
    explicit_names: set[str] | None = None,
    fail_on_missing: bool = True,
) -> tuple[dict[str, str], list[str]]:
    """按需加载并解密项目内被引用的加密凭据；缺失、已吊销或跨项目引用立即阻断。"""
    names: set[str] = set(explicit_names or set())
    for obj in referenced_objects:
        collect_credential_names(obj, names)
    if not names:
        return {}, []

    rows = db.scalars(
        select(Credential).where(Credential.project_id == project_id, Credential.name.in_(list(names)))
    ).all()
    found_by_name = {row.name: row for row in rows}
    missing = sorted(names - set(found_by_name))
    if missing and fail_on_missing:
        raise AppError(
            403,
            "CREDENTIAL_UNAVAILABLE",
            f"引用的项目凭据不存在、已吊销或无权跨项目访问：{', '.join(missing[:5])}",
        )

    cred_vars: dict[str, str] = {}
    secrets_plain: list[str] = []
    for row in rows:
        try:
            plain = decrypt_secret(row.encrypted_value)
        except CryptoKeyError as exc:
            raise AppError(500, "CREDENTIAL_DECRYPT_FAILED", f"凭据 {row.name} 解密失败：{exc}") from exc
        cred_vars[f"cred.{row.name}"] = plain
        if plain:
            secrets_plain.append(plain)
    return cred_vars, secrets_plain


def apply_auth_config(
    auth_config: dict[str, Any] | None,
    *,
    headers: dict[str, str],
    query_params: dict[str, Any],
    variables: dict[str, Any],
    secrets_plain: list[str],
    db: Session | None = None,
    project_id: int | None = None,
) -> None:
    """根据接口 auth_config 安全注入 Bearer / Basic / API Key 鉴权信息，并登记脱敏列表。"""
    if not auth_config or not isinstance(auth_config, dict):
        return
    auth_type = str(auth_config.get("type") or "none").lower()
    if auth_type == "none":
        return

    # 支持通过 credential_name 直接引用项目加密凭据（不存在/跨项目立即拦截）
    cred_secret: str | None = None
    cred_name = auth_config.get("credential_name")
    if cred_name and db is not None and project_id is not None:
        row = db.scalar(
            select(Credential).where(Credential.project_id == project_id, Credential.name == str(cred_name))
        )
        if row is None:
            raise AppError(
                403,
                "CREDENTIAL_UNAVAILABLE",
                f"鉴权引用的项目凭据「{cred_name}」不存在、已吊销或不属于当前项目",
            )
        try:
            cred_secret = decrypt_secret(row.encrypted_value)
        except CryptoKeyError as exc:
            raise AppError(500, "CREDENTIAL_DECRYPT_FAILED", f"凭据 {cred_name} 解密失败：{exc}") from exc
        if cred_secret:
            secrets_plain.append(cred_secret)

    if auth_type == "bearer":
        token = cred_secret or str(render_template(auth_config.get("token", ""), variables))
        if token:
            headers.setdefault("Authorization", f"Bearer {token}")
            secrets_plain.append(token)
    elif auth_type == "basic":
        username = str(render_template(auth_config.get("username", ""), variables))
        password = cred_secret or str(render_template(auth_config.get("password", ""), variables))
        encoded = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        headers.setdefault("Authorization", f"Basic {encoded}")
        if password:
            secrets_plain.append(password)
        secrets_plain.append(encoded)
    elif auth_type == "api_key":
        key_name = str(auth_config.get("key") or "X-API-Key")
        key_value = cred_secret or str(render_template(auth_config.get("value", ""), variables))
        location = str(auth_config.get("in") or "header").lower()
        if key_value:
            if location == "query":
                query_params.setdefault(key_name, key_value)
            else:
                headers.setdefault(key_name, key_value)
            secrets_plain.append(key_value)


def redact_secrets(value: Any, secrets_plain: list[str]) -> Any:
    """递归对请求快照与执行日志中的凭据明文、URL 凭据与敏感字段做不可逆脱敏。"""
    valid_secrets = [s for s in set(secrets_plain) if s]
    if isinstance(value, str):
        masked = redact_sensitive_text(value, known_secrets=valid_secrets)
        for s in valid_secrets:
            if s in masked:
                masked = masked.replace(s, mask_secret(s))
        return masked
    cleaned = redact_sensitive_data(value, known_secrets=valid_secrets, strict_header_mode=True)
    if isinstance(cleaned, str) and MASK_PLACEHOLDER not in cleaned:
        for s in valid_secrets:
            if s in cleaned:
                cleaned = cleaned.replace(s, mask_secret(s))
    return cleaned
