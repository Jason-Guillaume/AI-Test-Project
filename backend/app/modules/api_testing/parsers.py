"""多格式接口定义导入导出解析器统一入口（向后兼容 re-export）。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from app.core.errors import AppError
from app.modules.api_testing.curl_parser import VALID_HTTP_METHODS, export_to_curl, parse_curl_command
from app.modules.api_testing.openapi_parser import parse_openapi_spec
from app.modules.api_testing.postman_parser import parse_bruno_collection, parse_postman_collection

__all__ = [
    "VALID_HTTP_METHODS",
    "compute_definition_hash",
    "export_to_curl",
    "parse_bruno_collection",
    "parse_curl_command",
    "parse_import_source",
    "parse_openapi_spec",
    "parse_postman_collection",
]


def compute_definition_hash(
    method: str,
    path: str,
    headers: dict[str, Any] | None,
    query: dict[str, Any] | None,
    body: Any,
    path_params: dict[str, Any] | None = None,
    auth_config: dict[str, Any] | None = None,
) -> str:
    """计算接口定义规范化 SHA-256 哈希，用于重复识别与差异检测。"""
    canonical = json.dumps(
        {
            "method": method.upper(),
            "path": path,
            "headers": headers or {},
            "query": query or {},
            "path_params": path_params or {},
            "auth_config": auth_config or {},
            "body": body,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def parse_import_source(source_type: str, content: str) -> list[dict[str, Any]]:
    """按来源类型统一分派解析器。"""
    if source_type == "curl":
        return [parse_curl_command(content)]
    if source_type == "openapi":
        return parse_openapi_spec(content)
    if source_type == "postman":
        return parse_postman_collection(content)
    if source_type == "bruno":
        return parse_bruno_collection(content)
    raise AppError(400, "UNSUPPORTED_IMPORT_SOURCE", f"不支持的导入格式：{source_type}")
