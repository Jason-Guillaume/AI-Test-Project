"""OpenAPI 3.x 与 Swagger 2.0 规范文档解析器。"""
from __future__ import annotations

from typing import Any

import yaml

from app.core.errors import AppError
from app.modules.api_testing.collection_resolver import extract_folder_path_from_openapi
from app.modules.api_testing.curl_parser import VALID_HTTP_METHODS


def _example_from_schema(schema: Any) -> Any:
    """根据 JSON Schema 生成默认示例数据。"""
    if not isinstance(schema, dict):
        return None
    if "example" in schema:
        return schema["example"]
    stype = schema.get("type")
    if stype == "object" or "properties" in schema:
        return {k: _example_from_schema(v) for k, v in (schema.get("properties") or {}).items()}
    if stype == "array":
        return [_example_from_schema(schema.get("items") or {})]
    if stype == "integer":
        return 0
    if stype == "number":
        return 0.0
    if stype == "boolean":
        return True
    return ""


def _extract_openapi_params(
    all_params: list[Any],
) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, str], str, Any]:
    """提取 OpenAPI/Swagger 参数列表中的 Header、Query、Path、Cookie 与 Swagger 2.0 请求体。"""
    headers: dict[str, str] = {}
    query_params: dict[str, str] = {}
    path_params: dict[str, str] = {}
    cookies: dict[str, str] = {}
    body_type = "none"
    body_content: Any = None
    target_map = {"header": headers, "query": query_params, "path": path_params, "cookie": cookies}

    for param in all_params:
        if not isinstance(param, dict):
            continue
        pname = str(param.get("name") or "")
        pin = str(param.get("in") or "").lower()
        p_schema = param.get("schema") or {}
        default_val = param.get("example", p_schema.get("example", p_schema.get("default", "")))
        val_str = "" if default_val is None else str(default_val)
        if pin in target_map and pname:
            target_map[pin][pname] = val_str
        elif pin == "body":
            body_type = "json"
            body_content = param.get("schema") or {}
        elif pin == "formdata" and pname:
            body_type = "form"
            if not isinstance(body_content, dict):
                body_content = {}
            body_content[pname] = val_str
    return headers, query_params, path_params, cookies, body_type, body_content


def _extract_openapi_request_body(req_body: Any, body_type: str, body_content: Any) -> tuple[str, Any]:
    """解析 OpenAPI 3.x requestBody 内容。"""
    if not isinstance(req_body, dict):
        return body_type, body_content
    rb_content = req_body.get("content") or {}
    if "application/json" in rb_content:
        media = rb_content["application/json"] or {}
        return "json", media.get("example") or _example_from_schema(media.get("schema"))
    if "multipart/form-data" in rb_content:
        media = rb_content["multipart/form-data"] or {}
        props = (media.get("schema") or {}).get("properties") or {}
        items = [
            {"name": k, "type": "file" if (v or {}).get("format") == "binary" else "text", "value": ""}
            for k, v in props.items()
        ]
        return "multipart", items
    if "application/x-www-form-urlencoded" in rb_content:
        media = rb_content["application/x-www-form-urlencoded"] or {}
        props = (media.get("schema") or {}).get("properties") or {}
        return "form", {k: str((v or {}).get("example", "")) for k, v in props.items()}
    if rb_content:
        return "raw", ""
    return body_type, body_content


def _extract_openapi_response_schema(responses: dict[str, Any]) -> dict[str, Any] | None:
    """提取 200/201 成功响应的 JSON Schema。"""
    for code in ("200", "201", 200, 201):
        resp_obj = responses.get(code)
        if not isinstance(resp_obj, dict):
            continue
        if "content" in resp_obj and "application/json" in (resp_obj["content"] or {}):
            return (resp_obj["content"]["application/json"] or {}).get("schema")
        if "schema" in resp_obj:
            return resp_obj["schema"]
        break
    return None


def _parse_openapi_operation(
    path: str,
    method: str,
    op: dict[str, Any],
    path_level_params: list[Any],
) -> dict[str, Any]:
    """将单个 OpenAPI Operation 转换为平台统一接口定义字典。"""
    all_params = [*path_level_params, *(op.get("parameters") or [])]
    headers, query_params, path_params, cookies, body_type, body_content = _extract_openapi_params(all_params)
    body_type, body_content = _extract_openapi_request_body(op.get("requestBody"), body_type, body_content)
    response_schema = _extract_openapi_response_schema(op.get("responses") or {})
    return {
        "name": op.get("summary") or f"{method} {path}",
        "method": method,
        "path": path,
        "description": op.get("description", ""),
        "headers": headers,
        "query_params": query_params,
        "path_params": path_params,
        "cookies": cookies,
        "auth_config": {},
        "body_type": body_type,
        "body_content": body_content,
        "response_schema": response_schema,
        "tags": list(op.get("tags") or []),
        "folder_path": extract_folder_path_from_openapi(op, path),
    }


def parse_openapi_spec(content: str) -> list[dict[str, Any]]:
    """解析 OpenAPI 3.x 与 Swagger 2.0 文档（使用 yaml.safe_load，提取参数/请求体/响应契约/标签）。"""
    try:
        spec = yaml.safe_load(content)
    except yaml.YAMLError as exc:
        raise AppError(400, "INVALID_OPENAPI", f"OpenAPI/Swagger 文档解析失败：{exc}") from exc

    if not isinstance(spec, dict) or "paths" not in spec:
        raise AppError(400, "INVALID_OPENAPI", "无效的 OpenAPI/Swagger 文档（缺少 paths）")

    parsed_items: list[dict[str, Any]] = []
    for path, methods in (spec.get("paths") or {}).items():
        if not isinstance(methods, dict):
            continue
        path_level_params = methods.get("parameters") or []
        for method, op in methods.items():
            m_upper = method.upper()
            if m_upper not in VALID_HTTP_METHODS:
                continue
            parsed_items.append(_parse_openapi_operation(path, m_upper, op or {}, path_level_params))
    return parsed_items
