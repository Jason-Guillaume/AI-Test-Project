"""请求模板渲染、路径参数替换、凭据安全注入与敏感信息脱敏模块。"""
from __future__ import annotations

import base64
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, mask_secret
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


def _collect_cred_names(obj: Any, out: set[str]) -> None:
    if isinstance(obj, str):
        for m in CRED_REF_PATTERN.finditer(obj):
            out.add(m.group(1) or m.group(2))
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_cred_names(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _collect_cred_names(v, out)


def load_project_credentials(
    db: Session,
    project_id: int,
    *,
    referenced_objects: list[Any],
    explicit_names: set[str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """按需加载并解密项目内被引用的加密凭据，返回变量映射与待脱敏明文列表。"""
    names: set[str] = set(explicit_names or set())
    for obj in referenced_objects:
        _collect_cred_names(obj, names)
    if not names:
        return {}, []

    rows = db.scalars(
        select(Credential).where(Credential.project_id == project_id, Credential.name.in_(list(names)))
    ).all()
    cred_vars: dict[str, str] = {}
    secrets_plain: list[str] = []
    for row in rows:
        plain = decrypt_secret(row.encrypted_value)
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

    # 支持通过 credential_name 直接引用项目加密凭据
    cred_secret: str | None = None
    cred_name = auth_config.get("credential_name")
    if cred_name and db is not None and project_id is not None:
        row = db.scalar(
            select(Credential).where(Credential.project_id == project_id, Credential.name == str(cred_name))
        )
        if row is not None:
            cred_secret = decrypt_secret(row.encrypted_value)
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
        encoded = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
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
    """递归对请求快照与执行日志中的凭据明文和 Authorization 头做不可逆脱敏。"""
    valid_secrets = [s for s in set(secrets_plain) if s]
    if isinstance(value, str):
        masked = value
        for s in valid_secrets:
            if s in masked:
                masked = masked.replace(s, mask_secret(s))
        return masked
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for k, v in value.items():
            kl = str(k).lower()
            if kl in {"authorization", "x-api-key", "api-key", "cookie", "x-auth-token"} and isinstance(v, str):
                result[k] = mask_secret(v)
            else:
                result[k] = redact_secrets(v, valid_secrets)
        return result
    if isinstance(value, list):
        return [redact_secrets(v, valid_secrets) for v in value]
    return value
