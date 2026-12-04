"""Postman v2.0/v2.1 与 Bruno 集合解析器。"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlparse

from app.core.errors import AppError
from app.modules.api_testing.curl_parser import VALID_HTTP_METHODS


def _parse_postman_auth(auth_obj: Any) -> dict[str, Any]:
    """解析 Postman 请求鉴权配置（Bearer / Basic / API Key）。"""
    if not isinstance(auth_obj, dict):
        return {}
    atype = str(auth_obj.get("type") or "").lower()
    if atype == "bearer":
        items = auth_obj.get("bearer") or []
        tok = next((x.get("value", "") for x in items if isinstance(x, dict) and x.get("key") == "token"), "")
        return {"type": "bearer", "token": tok}
    if atype == "basic":
        items = auth_obj.get("basic") or []
        u = next((x.get("value", "") for x in items if isinstance(x, dict) and x.get("key") == "username"), "")
        p = next((x.get("value", "") for x in items if isinstance(x, dict) and x.get("key") == "password"), "")
        return {"type": "basic", "username": u, "password": p}
    if atype == "apikey":
        items = auth_obj.get("apikey") or []
        k = next((x.get("value", "X-API-Key") for x in items if isinstance(x, dict) and x.get("key") == "key"), "X-API-Key")
        v = next((x.get("value", "") for x in items if isinstance(x, dict) and x.get("key") == "value"), "")
        loc = next((x.get("value", "header") for x in items if isinstance(x, dict) and x.get("key") == "in"), "header")
        return {"type": "api_key", "key": k, "value": v, "in": loc}
    return {}


def _parse_postman_url(raw_url: Any) -> tuple[str, dict[str, str]]:
    """提取 Postman URL 路径与 Query 参数。"""
    query_params: dict[str, str] = {}
    if isinstance(raw_url, dict):
        for q in raw_url.get("query") or []:
            if isinstance(q, dict) and q.get("key") and not q.get("disabled"):
                query_params[str(q["key"])] = str(q.get("value", ""))
        raw_url = raw_url.get("raw") or ("/" + "/".join(raw_url.get("path") or []))
    parsed_url = urlparse(str(raw_url or "/"))
    if not query_params and parsed_url.query:
        query_params = dict(parse_qsl(parsed_url.query, keep_blank_values=True))
    return parsed_url.path or "/", query_params


def _parse_postman_body(body: Any) -> tuple[str, Any]:
    """解析 Postman 请求体（raw / urlencoded / formdata）。"""
    if not isinstance(body, dict):
        return ("json", body) if body is not None else ("none", None)
    mode = str(body.get("mode") or "").lower()
    if mode == "raw":
        raw_text = str(body.get("raw") or "")
        try:
            return "json", json.loads(raw_text)
        except json.JSONDecodeError:
            return "raw", raw_text
    if mode == "urlencoded":
        return "form", {
            str(x["key"]): str(x.get("value", ""))
            for x in (body.get("urlencoded") or [])
            if isinstance(x, dict) and x.get("key") and not x.get("disabled")
        }
    if mode == "formdata":
        return "multipart", [
            {
                "name": str(x["key"]),
                "type": "file" if x.get("type") == "file" else "text",
                "value": str(x.get("value", "")),
                "filename": str(x.get("src", "")),
            }
            for x in (body.get("formdata") or [])
            if isinstance(x, dict) and x.get("key") and not x.get("disabled")
        ]
    return "none", None


def _parse_postman_item(item: dict[str, Any], folder_tags: list[str]) -> dict[str, Any] | None:
    """将单个 Postman 请求节点转换为平台统一接口定义字典。"""
    req = item.get("request")
    if not isinstance(req, dict):
        return None
    path, query_params = _parse_postman_url(req.get("url"))
    method = str(req.get("method") or "GET").upper()
    headers = {
        str(h["key"]): str(h.get("value", ""))
        for h in (req.get("header") or [])
        if isinstance(h, dict) and h.get("key") and not h.get("disabled")
    }
    body_type, body_content = _parse_postman_body(req.get("body"))
    return {
        "name": item.get("name") or f"{method} {path}",
        "method": method if method in VALID_HTTP_METHODS else "GET",
        "path": path,
        "description": str(req.get("description") or ""),
        "headers": headers,
        "query_params": query_params,
        "path_params": {},
        "cookies": {},
        "auth_config": _parse_postman_auth(req.get("auth")),
        "body_type": body_type,
        "body_content": body_content,
        "response_schema": None,
        "tags": list(folder_tags),
        "folder_path": list(folder_tags),
    }


def _walk_postman_nodes(nodes: list[Any], folder_tags: list[str], out: list[dict[str, Any]]) -> None:
    """递归遍历 Postman 文件夹与请求节点。"""
    for it in nodes:
        if not isinstance(it, dict):
            continue
        if "item" in it and isinstance(it["item"], list):
            tag = str(it.get("name") or "").strip()
            _walk_postman_nodes(it["item"], [*folder_tags, tag] if tag else folder_tags, out)
            continue
        parsed = _parse_postman_item(it, folder_tags)
        if parsed is not None:
            out.append(parsed)


def parse_postman_collection(content: str) -> list[dict[str, Any]]:
    """递归解析 Postman v2.0 / v2.1 集合 JSON（支持嵌套文件夹、Query、Header、Body、Auth）。"""
    try:
        doc = json.loads(content)
    except json.JSONDecodeError as exc:
        raise AppError(400, "INVALID_POSTMAN", f"Postman 集合 JSON 解析失败：{exc}") from exc

    parsed_items: list[dict[str, Any]] = []
    _walk_postman_nodes(doc.get("item") or doc.get("items") or [], [], parsed_items)
    # 若集合无子文件夹但 info.name 有值，则用集合名称作为默认目录避免零散堆在根目录
    collection_name = str((doc.get("info") or {}).get("name") or "").strip() if isinstance(doc, dict) else ""
    if collection_name and parsed_items and all(not it.get("folder_path") for it in parsed_items):
        for it in parsed_items:
            it["folder_path"] = [collection_name]
    return parsed_items


def _parse_bru_kv(block_text: str) -> dict[str, str]:
    """解析 Bruno .bru 块内的 key: value 键值对。"""
    res: dict[str, str] = {}
    for line in block_text.splitlines():
        line = line.strip()
        if not line or line.startswith("~") or ":" not in line:
            continue
        k, v = line.split(":", 1)
        res[k.strip()] = v.strip()
    return res


def _parse_bru_text(content: str) -> list[dict[str, Any]]:
    """解析 Bruno 原生 .bru 纯文本 DSL（不依赖 Node.js 运行时，支持块内 {{var}} 与嵌套 JSON）。"""
    blocks = {
        m.group(1).strip().lower(): m.group(2).strip()
        for m in re.finditer(r"^([a-zA-Z0-9_:-]+)\s*\{\r?\n(.*?)\r?\n\}", content, re.MULTILINE | re.DOTALL)
    }
    meta = _parse_bru_kv(blocks.get("meta", ""))
    method, url = "GET", "/"
    for m_name in ("get", "post", "put", "patch", "delete", "head", "options"):
        if m_name in blocks:
            method = m_name.upper()
            url = _parse_bru_kv(blocks[m_name]).get("url", "/")
            break

    cleaned_url = re.sub(r"^\{\{[^}]+\}\}", "", url).strip() or "/"
    parsed_url = urlparse(cleaned_url)
    path = parsed_url.path or "/"
    query_params = dict(parse_qsl(parsed_url.query, keep_blank_values=True))
    query_params.update(_parse_bru_kv(blocks.get("query", "") or blocks.get("params:query", "")))

    body_type, body_content = "none", None
    if "body:json" in blocks:
        body_type = "json"
        try:
            body_content = json.loads(blocks["body:json"])
        except json.JSONDecodeError:
            body_type, body_content = "raw", blocks["body:json"]
    elif "body:form-urlencoded" in blocks:
        body_type, body_content = "form", _parse_bru_kv(blocks["body:form-urlencoded"])
    elif "body:text" in blocks:
        body_type, body_content = "raw", blocks["body:text"]

    return [
        {
            "name": meta.get("name") or f"{method} {path}",
            "method": method,
            "path": path,
            "description": "",
            "headers": _parse_bru_kv(blocks.get("headers", "")),
            "query_params": query_params,
            "path_params": _parse_bru_kv(blocks.get("params:path", "")),
            "cookies": {},
            "auth_config": {},
            "body_type": body_type,
            "body_content": body_content,
            "response_schema": None,
            "tags": [],
        }
    ]


def parse_bruno_collection(content: str) -> list[dict[str, Any]]:
    """解析 Bruno 集合（同时支持 Bruno JSON 导出格式与原生 .bru 纯文本格式）。"""
    stripped = content.strip()
    if stripped.startswith("{"):
        return parse_postman_collection(stripped)
    return _parse_bru_text(stripped)
