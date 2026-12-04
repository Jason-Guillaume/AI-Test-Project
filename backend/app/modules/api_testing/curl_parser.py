"""cURL 命令导入解析与接口定义导出为 cURL 工具。"""
from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

from app.core.errors import AppError

VALID_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


@dataclass
class _CurlParseState:
    method: str = "GET"
    explicit_method: bool = False
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    auth_config: dict[str, Any] = field(default_factory=dict)
    body_raw: str | None = None
    form_fields: dict[str, str] = field(default_factory=dict)
    multipart_fields: list[dict[str, Any]] = field(default_factory=list)


def _apply_curl_option(state: _CurlParseState, flag: str, value: str) -> None:
    """处理单个带参数的 curl 选项。"""
    if flag in {"-X", "--request"}:
        state.method = value.upper()
        state.explicit_method = True
    elif flag in {"-H", "--header"} and ":" in value:
        k, v = value.split(":", 1)
        state.headers[k.strip()] = v.strip()
    elif flag in {"-b", "--cookie"}:
        for pair in value.split(";"):
            if "=" in pair:
                ck, cv = pair.split("=", 1)
                state.cookies[ck.strip()] = cv.strip()
    elif flag in {"-u", "--user"}:
        u, _, p = value.partition(":")
        state.auth_config = {"type": "basic", "username": u, "password": p}
    elif flag in {"-F", "--form"}:
        if "=" in value:
            fk, fv = value.split("=", 1)
            entry = (
                {"name": fk.strip(), "type": "file", "filename": fv[1:].strip()}
                if fv.startswith("@")
                else {"name": fk.strip(), "type": "text", "value": fv}
            )
            state.multipart_fields.append(entry)
        if not state.explicit_method:
            state.method = "POST"
    elif flag == "--data-urlencode":
        if "=" in value:
            fk, fv = value.split("=", 1)
            state.form_fields[fk.strip()] = fv
        if not state.explicit_method:
            state.method = "POST"
    elif flag in {"-d", "--data", "--data-raw", "--data-binary"}:
        state.body_raw = value
        if not state.explicit_method:
            state.method = "POST"


_VALUE_FLAGS = {
    "-X",
    "--request",
    "-H",
    "--header",
    "-b",
    "--cookie",
    "-u",
    "--user",
    "-F",
    "--form",
    "--data-urlencode",
    "-d",
    "--data",
    "--data-raw",
    "--data-binary",
}


def _resolve_curl_body(state: _CurlParseState) -> tuple[str, Any]:
    """根据 curl 解析状态推断最终的 body_type 与 body_content。"""
    if state.multipart_fields:
        return "multipart", state.multipart_fields
    if state.form_fields:
        return "form", state.form_fields
    if state.body_raw is None:
        return "none", None

    ct = next((v.lower() for k, v in state.headers.items() if k.lower() == "content-type"), "")
    if "application/x-www-form-urlencoded" in ct:
        return "form", dict(parse_qsl(state.body_raw, keep_blank_values=True))
    try:
        return "json", json.loads(state.body_raw)
    except json.JSONDecodeError:
        return "raw", state.body_raw


def parse_curl_command(curl_str: str) -> dict[str, Any]:
    """解析标准 curl 命令（含 Header、Query、JSON/Form/Multipart、Cookie、Basic Auth）。"""
    try:
        tokens = shlex.split(curl_str.replace("\\\n", " ").replace("\\\r\n", " "))
    except ValueError as exc:
        raise AppError(400, "INVALID_CURL", f"cURL 命令引号或语法解析失败：{exc}") from exc
    state = _CurlParseState()

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "curl":
            i += 1
            continue
        if tok in _VALUE_FLAGS and i + 1 < len(tokens):
            _apply_curl_option(state, tok, tokens[i + 1])
            i += 2
            continue
        if tok.startswith(("http://", "https://", "/")):
            state.url = tok
        i += 1

    if not state.url:
        raise AppError(400, "INVALID_CURL", "无法从 curl 命令中解析目标 URL")

    parsed = urlparse(state.url)
    path = parsed.path or "/"
    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    body_type, body_content = _resolve_curl_body(state)

    return {
        "name": f"{state.method} {path}",
        "method": state.method if state.method in VALID_HTTP_METHODS else "GET",
        "path": path,
        "description": "",
        "headers": state.headers,
        "query_params": query_params,
        "path_params": {},
        "cookies": state.cookies,
        "auth_config": state.auth_config,
        "body_type": body_type,
        "body_content": body_content,
        "response_schema": None,
        "tags": [],
    }


def export_to_curl(api: Any, base_url: str = "") -> str:
    """将统一接口定义导出为标准 curl 命令（兼容 JSON / Form / Multipart / Raw / Query）。"""
    path = str(api.path)
    full_url = f"{base_url.rstrip('/')}/{path.lstrip('/')}" if base_url and not path.startswith(("http://", "https://")) else path
    if api.query_params:
        qs = urlencode(api.query_params)
        sep = "&" if "?" in full_url else "?"
        full_url = f"{full_url}{sep}{qs}"

    parts = [f"curl -X {api.method} '{full_url}'"]
    headers = dict(api.headers or {})
    for k, v in headers.items():
        parts.append(f"-H '{k}: {v}'")
    if api.cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in api.cookies.items())
        parts.append(f"-b '{cookie_str}'")

    has_ct = any(k.lower() == "content-type" for k in headers)
    if api.body_type == "json" and api.body_content is not None:
        if not has_ct:
            parts.append("-H 'Content-Type: application/json'")
        parts.append(f"-d '{json.dumps(api.body_content, ensure_ascii=False)}'")
    elif api.body_type == "form" and isinstance(api.body_content, dict):
        if not has_ct:
            parts.append("-H 'Content-Type: application/x-www-form-urlencoded'")
        parts.append(f"-d '{urlencode(api.body_content)}'")
    elif api.body_type == "multipart" and isinstance(api.body_content, list):
        for field_item in api.body_content:
            if not isinstance(field_item, dict):
                continue
            fname = field_item.get("name", "field")
            if field_item.get("type") == "file":
                parts.append(f"-F '{fname}=@{field_item.get('filename', 'file.bin')}'")
            else:
                parts.append(f"-F '{fname}={field_item.get('value', '')}'")
    elif api.body_type == "raw" and api.body_content:
        parts.append(f"-d '{api.body_content}'")
    return " \\\n  ".join(parts)
