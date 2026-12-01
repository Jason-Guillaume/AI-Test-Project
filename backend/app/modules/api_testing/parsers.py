"""多格式接口定义导入导出解析器（cURL、OpenAPI/Swagger、Postman、Bruno）。"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

import yaml

from app.core.errors import AppError

VALID_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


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
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_curl_command(curl_str: str) -> dict[str, Any]:
    """解析标准 curl 命令（含 Header、Query、JSON/Form/Multipart、Cookie、Basic Auth）。"""
    tokens = shlex.split(curl_str.replace("\\\n", " ").replace("\\\r\n", " "))
    method = "GET"
    explicit_method = False
    url = ""
    headers: dict[str, str] = {}
    cookies: dict[str, str] = {}
    auth_config: dict[str, Any] = {}
    body_raw: str | None = None
    form_fields: dict[str, str] = {}
    multipart_fields: list[dict[str, Any]] = []

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "curl":
            i += 1
            continue
        if tok in {"-X", "--request"} and i + 1 < len(tokens):
            method = tokens[i + 1].upper()
            explicit_method = True
            i += 2
        elif tok in {"-H", "--header"} and i + 1 < len(tokens):
            if ":" in tokens[i + 1]:
                k, v = tokens[i + 1].split(":", 1)
                headers[k.strip()] = v.strip()
            i += 2
        elif tok in {"-b", "--cookie"} and i + 1 < len(tokens):
            for pair in tokens[i + 1].split(";"):
                if "=" in pair:
                    ck, cv = pair.split("=", 1)
                    cookies[ck.strip()] = cv.strip()
            i += 2
        elif tok in {"-u", "--user"} and i + 1 < len(tokens):
            raw_user = tokens[i + 1]
            u, _, p = raw_user.partition(":")
            auth_config = {"type": "basic", "username": u, "password": p}
            i += 2
        elif tok in {"-F", "--form"} and i + 1 < len(tokens):
            raw_f = tokens[i + 1]
            if "=" in raw_f:
                fk, fv = raw_f.split("=", 1)
                if fv.startswith("@"):
                    multipart_fields.append({"name": fk.strip(), "type": "file", "filename": fv[1:].strip()})
                else:
                    multipart_fields.append({"name": fk.strip(), "type": "text", "value": fv})
            if not explicit_method:
                method = "POST"
            i += 2
        elif tok == "--data-urlencode" and i + 1 < len(tokens):
            if "=" in tokens[i + 1]:
                fk, fv = tokens[i + 1].split("=", 1)
                form_fields[fk.strip()] = fv
            if not explicit_method:
                method = "POST"
            i += 2
        elif tok in {"-d", "--data", "--data-raw", "--data-binary"} and i + 1 < len(tokens):
            body_raw = tokens[i + 1]
            if not explicit_method:
                method = "POST"
            i += 2
        elif tok.startswith(("http://", "https://", "/")):
            url = tok
            i += 1
        else:
            i += 1

    if not url:
        raise AppError(400, "INVALID_CURL", "无法从 curl 命令中解析目标 URL")

    parsed = urlparse(url)
    path = parsed.path or "/"
    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))

    body_type = "none"
    body_content: Any = None
    if multipart_fields:
        body_type = "multipart"
        body_content = multipart_fields
    elif form_fields:
        body_type = "form"
        body_content = form_fields
    elif body_raw is not None:
        ct = next((v.lower() for k, v in headers.items() if k.lower() == "content-type"), "")
        if "application/x-www-form-urlencoded" in ct:
            body_type = "form"
            body_content = dict(parse_qsl(body_raw, keep_blank_values=True))
        else:
            try:
                body_content = json.loads(body_raw)
                body_type = "json"
            except json.JSONDecodeError:
                body_content = body_raw
                body_type = "raw"

    return {
        "name": f"{method} {path}",
        "method": method if method in VALID_HTTP_METHODS else "GET",
        "path": path,
        "description": "",
        "headers": headers,
        "query_params": query_params,
        "path_params": {},
        "cookies": cookies,
        "auth_config": auth_config,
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
        for field in api.body_content:
            if not isinstance(field, dict):
                continue
            fname = field.get("name", "field")
            if field.get("type") == "file":
                parts.append(f"-F '{fname}=@{field.get('filename', 'file.bin')}'")
            else:
                parts.append(f"-F '{fname}={field.get('value', '')}'")
    elif api.body_type == "raw" and api.body_content:
        parts.append(f"-d '{api.body_content}'")
    return " \\\n  ".join(parts)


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
            op = op or {}
            headers: dict[str, str] = {}
            query_params: dict[str, str] = {}
            path_params: dict[str, str] = {}
            cookies: dict[str, str] = {}
            body_type = "none"
            body_content: Any = None

            all_params = [*path_level_params, *(op.get("parameters") or [])]
            for param in all_params:
                if not isinstance(param, dict):
                    continue
                pname = str(param.get("name") or "")
                pin = str(param.get("in") or "").lower()
                p_schema = param.get("schema") or {}
                default_val = param.get("example", p_schema.get("example", p_schema.get("default", "")))
                val_str = "" if default_val is None else str(default_val)
                if pin == "header" and pname:
                    headers[pname] = val_str
                elif pin == "query" and pname:
                    query_params[pname] = val_str
                elif pin == "path" and pname:
                    path_params[pname] = val_str
                elif pin == "cookie" and pname:
                    cookies[pname] = val_str
                elif pin == "body":
                    # Swagger 2.0 body 参数
                    body_type = "json"
                    body_content = param.get("schema") or {}
                elif pin == "formdata" and pname:
                    body_type = "form"
                    if not isinstance(body_content, dict):
                        body_content = {}
                    body_content[pname] = val_str

            # OpenAPI 3.x requestBody
            req_body = op.get("requestBody")
            if isinstance(req_body, dict):
                rb_content = req_body.get("content") or {}
                if "application/json" in rb_content:
                    body_type = "json"
                    media = rb_content["application/json"] or {}
                    body_content = media.get("example") or _example_from_schema(media.get("schema"))
                elif "multipart/form-data" in rb_content:
                    body_type = "multipart"
                    media = rb_content["multipart/form-data"] or {}
                    props = (media.get("schema") or {}).get("properties") or {}
                    body_content = [
                        {
                            "name": k,
                            "type": "file" if (v or {}).get("format") == "binary" else "text",
                            "value": "",
                        }
                        for k, v in props.items()
                    ]
                elif "application/x-www-form-urlencoded" in rb_content:
                    body_type = "form"
                    media = rb_content["application/x-www-form-urlencoded"] or {}
                    props = (media.get("schema") or {}).get("properties") or {}
                    body_content = {k: str((v or {}).get("example", "")) for k, v in props.items()}
                elif rb_content:
                    body_type = "raw"
                    body_content = ""

            # 提取 200/201 响应 JSON Schema
            response_schema: dict[str, Any] | None = None
            responses = op.get("responses") or {}
            for code in ("200", "201", 200, 201):
                if code in responses and isinstance(responses[code], dict):
                    resp_obj = responses[code]
                    if "content" in resp_obj and "application/json" in (resp_obj["content"] or {}):
                        response_schema = (resp_obj["content"]["application/json"] or {}).get("schema")
                    elif "schema" in resp_obj:
                        response_schema = resp_obj["schema"]
                    break

            parsed_items.append(
                {
                    "name": op.get("summary") or f"{m_upper} {path}",
                    "method": m_upper,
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
                }
            )
    return parsed_items


def _example_from_schema(schema: Any) -> Any:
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


def _parse_postman_auth(auth_obj: Any) -> dict[str, Any]:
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


def parse_postman_collection(content: str) -> list[dict[str, Any]]:
    """递归解析 Postman v2.0 / v2.1 集合 JSON（支持嵌套文件夹、Query、Header、Body、Auth）。"""
    try:
        doc = json.loads(content)
    except json.JSONDecodeError as exc:
        raise AppError(400, "INVALID_POSTMAN", f"Postman 集合 JSON 解析失败：{exc}") from exc

    parsed_items: list[dict[str, Any]] = []

    def _walk(nodes: list[Any], folder_tags: list[str]) -> None:
        for it in nodes:
            if not isinstance(it, dict):
                continue
            if "item" in it and isinstance(it["item"], list):
                tag = str(it.get("name") or "").strip()
                _walk(it["item"], [*folder_tags, tag] if tag else folder_tags)
                continue
            req = it.get("request")
            if not isinstance(req, dict):
                continue
            raw_url = req.get("url")
            query_params: dict[str, str] = {}
            if isinstance(raw_url, dict):
                for q in raw_url.get("query") or []:
                    if isinstance(q, dict) and q.get("key") and not q.get("disabled"):
                        query_params[str(q["key"])] = str(q.get("value", ""))
                raw_url = raw_url.get("raw") or ("/" + "/".join(raw_url.get("path") or []))
            parsed_url = urlparse(str(raw_url or "/"))
            if not query_params and parsed_url.query:
                query_params = dict(parse_qsl(parsed_url.query, keep_blank_values=True))

            method = str(req.get("method") or "GET").upper()
            headers = {
                str(h["key"]): str(h.get("value", ""))
                for h in (req.get("header") or [])
                if isinstance(h, dict) and h.get("key") and not h.get("disabled")
            }

            body_type = "none"
            body_content: Any = None
            body = req.get("body")
            if isinstance(body, dict):
                mode = str(body.get("mode") or "").lower()
                if mode == "raw":
                    raw_text = str(body.get("raw") or "")
                    try:
                        body_content = json.loads(raw_text)
                        body_type = "json"
                    except json.JSONDecodeError:
                        body_content = raw_text
                        body_type = "raw"
                elif mode == "urlencoded":
                    body_type = "form"
                    body_content = {
                        str(x["key"]): str(x.get("value", ""))
                        for x in (body.get("urlencoded") or [])
                        if isinstance(x, dict) and x.get("key") and not x.get("disabled")
                    }
                elif mode == "formdata":
                    body_type = "multipart"
                    body_content = [
                        {
                            "name": str(x["key"]),
                            "type": "file" if x.get("type") == "file" else "text",
                            "value": str(x.get("value", "")),
                            "filename": str(x.get("src", "")),
                        }
                        for x in (body.get("formdata") or [])
                        if isinstance(x, dict) and x.get("key") and not x.get("disabled")
                    ]
            elif body is not None:
                body_type = "json"
                body_content = body

            parsed_items.append(
                {
                    "name": it.get("name") or f"{method} {parsed_url.path or '/'}",
                    "method": method if method in VALID_HTTP_METHODS else "GET",
                    "path": parsed_url.path or "/",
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
                }
            )

    _walk(doc.get("item") or doc.get("items") or [], [])
    return parsed_items


def _parse_bru_text(content: str) -> list[dict[str, Any]]:
    """解析 Bruno 原生 .bru 纯文本 DSL（不依赖 Node.js 运行时，支持块内 {{var}} 与嵌套 JSON）。"""
    blocks: dict[str, str] = {}
    for m in re.finditer(r"^([a-zA-Z0-9_:-]+)\s*\{\r?\n(.*?)\r?\n\}", content, re.MULTILINE | re.DOTALL):
        blocks[m.group(1).strip().lower()] = m.group(2).strip()

    def _kv(block_text: str) -> dict[str, str]:
        res: dict[str, str] = {}
        for line in block_text.splitlines():
            line = line.strip()
            if not line or line.startswith("~") or ":" not in line:
                continue
            k, v = line.split(":", 1)
            res[k.strip()] = v.strip()
        return res

    meta = _kv(blocks.get("meta", ""))
    method = "GET"
    url = "/"
    for m_name in ("get", "post", "put", "patch", "delete", "head", "options"):
        if m_name in blocks:
            method = m_name.upper()
            url = _kv(blocks[m_name]).get("url", "/")
            break

    # 剥离 {{base_url}} 等前缀以提取规范 path
    cleaned_url = re.sub(r"^\{\{[^}]+\}\}", "", url).strip() or "/"
    parsed_url = urlparse(cleaned_url)
    path = parsed_url.path or "/"
    query_params = dict(parse_qsl(parsed_url.query, keep_blank_values=True))
    query_params.update(_kv(blocks.get("query", "") or blocks.get("params:query", "")))
    headers = _kv(blocks.get("headers", ""))

    body_type = "none"
    body_content: Any = None
    if "body:json" in blocks:
        body_type = "json"
        try:
            body_content = json.loads(blocks["body:json"])
        except json.JSONDecodeError:
            body_type = "raw"
            body_content = blocks["body:json"]
    elif "body:form-urlencoded" in blocks:
        body_type = "form"
        body_content = _kv(blocks["body:form-urlencoded"])
    elif "body:text" in blocks:
        body_type = "raw"
        body_content = blocks["body:text"]

    return [
        {
            "name": meta.get("name") or f"{method} {path}",
            "method": method,
            "path": path,
            "description": "",
            "headers": headers,
            "query_params": query_params,
            "path_params": _kv(blocks.get("params:path", "")),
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
