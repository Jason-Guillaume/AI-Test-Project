"""MCP Streamable HTTP 协议客户端公共实现。

提供 JSON-RPC / SSE 响应解析、匿名/Bearer/Basic 认证头组装以及可复用的
Streamable HTTP 会话客户端，供平台管理端 MCP 与自动化流水线 MCP 共用。
所有错误信息均去除认证头与凭据，避免日志或接口响应泄露密钥。
"""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx

from app.mcp.models import MCPServer

MCP_PROTOCOL_VERSION = "2025-11-25"
_MAX_RESPONSE_BYTES = 2_000_000


class MCPClientError(Exception):
    """MCP 协议调用异常；消息已脱敏，不包含认证凭据。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        is_timeout: bool = False,
        is_tool_error: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.is_timeout = is_timeout
        self.is_tool_error = is_tool_error


def build_mcp_headers(
    auth_type: str,
    *,
    secret: str | None = None,
    username: str | None = None,
    session_id: str | None = None,
) -> dict[str, str]:
    """按认证方式构建 MCP Streamable HTTP 请求头。

    支持 none（匿名）、bearer（Authorization: Bearer）与 basic（用户名 + API Token）。
    """
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
        "Content-Type": "application/json",
    }
    normalized = (auth_type or "none").strip().lower()
    if normalized == "bearer":
        if not secret:
            raise MCPClientError("MCP Bearer 凭据未配置或无法解密")
        headers["Authorization"] = f"Bearer {secret}"
    elif normalized == "basic":
        if not username or not secret:
            raise MCPClientError("MCP Basic 认证缺少用户名或 API Token")
        # 按 RFC 7617 将 username:token 编码为 Basic 凭据，绝不写入日志或异常信息。
        token = base64.b64encode(f"{username}:{secret}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {token}"
    elif normalized != "none":
        raise MCPClientError(f"不支持的 MCP 认证方式：{auth_type}")
    if session_id:
        headers["MCP-Session-Id"] = session_id
    return headers


def _json_rpc_result(response: httpx.Response) -> Any:
    """解析 JSON-RPC 或 text/event-stream 格式的 MCP 响应结果（兼容对象与数组结果）。"""
    response.raise_for_status()
    if len(response.content) > _MAX_RESPONSE_BYTES:
        raise ValueError("MCP 响应超过 2 MB 限制")
    content_type = response.headers.get("content-type", "").lower()
    raw_text = response.text
    candidates: list[str] = []
    if "text/event-stream" in content_type or raw_text.lstrip().startswith(("event:", "data:")):
        data_lines: list[str] = []
        for line in raw_text.splitlines() + [""]:
            stripped = line.strip()
            if stripped.startswith("data:"):
                data_lines.append(stripped[5:].strip())
            elif not stripped and data_lines:
                candidates.append("\n".join(data_lines))
                data_lines.clear()
    else:
        candidates.append(raw_text)
    for candidate in candidates:
        if not candidate or candidate == "[DONE]":
            continue
        try:
            payload = json.loads(candidate)
        except ValueError:
            # 跳过非 JSON 的 SSE 心跳帧或注释行，继续尝试后续事件帧。
            continue
        if isinstance(payload, dict) and ("result" in payload or "error" in payload):
            if "error" in payload:
                error_obj = payload["error"]
                message = (
                    error_obj.get("message", "MCP 返回 JSON-RPC 错误")
                    if isinstance(error_obj, dict)
                    else str(error_obj)
                )
                raise ValueError(str(message)[:400])
            result = payload.get("result")
            return {} if result is None else result
    raise ValueError("MCP 服务没有返回有效的 JSON-RPC 响应")


def _mcp_post(
    client: httpx.Client,
    row: MCPServer,
    payload: dict[str, Any],
    headers: dict[str, str],
) -> tuple[httpx.Response, dict[str, Any] | None]:
    """向 MCP 服务发送单次 JSON-RPC POST 请求（兼容管理端既有调用方）。"""
    response = client.post(row.endpoint, json=payload, headers=headers)
    response.raise_for_status()
    if payload.get("id") is None:
        return response, None
    return response, _json_rpc_result(response)


def _normalize_discovered_tools(tools_result: dict[str, Any] | None) -> list[dict[str, Any]]:
    """归一化 tools/list 返回的工具摘要，限制体积避免大 schema 撑爆数据库列。"""
    tools: list[dict[str, Any]] = []
    for item in (tools_result or {}).get("tools", [])[:200]:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        tool: dict[str, Any] = {
            "name": name.strip()[:128],
            "description": str(item.get("description", ""))[:1000],
        }
        annotations = item.get("annotations")
        if isinstance(annotations, dict):
            tool["annotations"] = {
                key: annotations[key]
                for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
                if isinstance(annotations.get(key), bool)
            }
        schema = item.get("inputSchema")
        if isinstance(schema, dict) and len(json.dumps(schema, ensure_ascii=False)) <= 20000:
            tool["inputSchema"] = schema
        tools.append(tool)
    return tools


class MCPStreamableHTTPClient:
    """可复用的 MCP Streamable HTTP 客户端，支持握手、工具发现与工具调用。"""

    def __init__(
        self,
        endpoint: str,
        *,
        auth_type: str = "none",
        username: str | None = None,
        secret: str | None = None,
        timeout_seconds: float = 15.0,
        client_name: str = "test-platform-pipeline-mcp",
        client_version: str = "1.0",
        http_client: httpx.Client | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.auth_type = auth_type
        self.username = username
        self.secret = secret
        self.timeout_seconds = timeout_seconds
        self.client_name = client_name
        self.client_version = client_version
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
        )
        self._session_id: str | None = None
        self._initialized = False
        self._req_id = 0
        self.server_info: dict[str, Any] = {}
        self.protocol_version: str = MCP_PROTOCOL_VERSION

    def close(self) -> None:
        """关闭内部持有的 HTTP 客户端连接池。"""
        if self._owns_client:
            self._client.close()

    def _next_id(self) -> int:
        """生成单会话递增的 JSON-RPC 请求 ID。"""
        self._req_id += 1
        return self._req_id

    def _headers(self) -> dict[str, str]:
        """构建带当前会话 ID 和认证信息的请求头。"""
        return build_mcp_headers(
            self.auth_type,
            secret=self.secret,
            username=self.username,
            session_id=self._session_id,
        )

    def _post(self, payload: dict[str, Any]) -> tuple[httpx.Response, dict[str, Any] | None]:
        """发送 JSON-RPC 请求并把 HTTP / 超时异常统一归一化为脱敏的 MCPClientError。"""
        headers = self._headers()
        try:
            response = self._client.post(self.endpoint, json=payload, headers=headers)
            if response.status_code == 401:
                raise MCPClientError("MCP 认证失败（401），请检查用户名或令牌是否正确", status_code=401)
            if response.status_code == 403:
                raise MCPClientError("MCP 权限不足（403），当前账号无权访问该端点或工具", status_code=403)
            if response.status_code == 404:
                raise MCPClientError("MCP 端点不存在（404），请确认地址路径是否正确", status_code=404)
            if response.status_code >= 400:
                raise MCPClientError(
                    f"MCP 服务返回 HTTP {response.status_code}",
                    status_code=response.status_code,
                )
            if payload.get("id") is None:
                return response, None
            return response, _json_rpc_result(response)
        except MCPClientError:
            raise
        except httpx.TimeoutException as exc:
            raise MCPClientError("MCP 请求超时", is_timeout=True) from exc
        except httpx.HTTPError as exc:
            raise MCPClientError(f"无法连接 MCP 服务：{type(exc).__name__}") from exc
        except ValueError as exc:
            # 清理异常消息中可能意外出现的凭据字样
            text = self._scrub(str(exc))
            raise MCPClientError(text[:400]) from exc

    def _scrub(self, text: str) -> str:
        """去除文本中可能出现的明文凭据。"""
        cleaned = text
        if self.secret:
            cleaned = cleaned.replace(self.secret, "***")
        return cleaned

    def initialize(self) -> dict[str, Any]:
        """执行 MCP Streamable HTTP 握手并发送 notifications/initialized。"""
        if self._initialized:
            return {"serverInfo": self.server_info, "protocolVersion": self.protocol_version}
        init_payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": self.client_name, "version": self.client_version},
            },
        }
        response, result = self._post(init_payload)
        session_id = response.headers.get("MCP-Session-Id") or response.headers.get("mcp-session-id")
        if session_id:
            self._session_id = session_id
        self.server_info = dict((result or {}).get("serverInfo") or {})
        self.protocol_version = str((result or {}).get("protocolVersion") or MCP_PROTOCOL_VERSION)
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True
        return result or {}

    def list_tools(self) -> list[dict[str, Any]]:
        """执行只读的 tools/list 工具发现，不会调用任何业务工具。"""
        self.initialize()
        _, tools_result = self._post({
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/list",
            "params": {},
        })
        return _normalize_discovered_tools(tools_result)

    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> Any:
        """调用指定 MCP 工具并返回原始结果（兼容对象与顶层数组）。isError 时抛出 MCPClientError。"""
        self.initialize()
        _, result = self._post({
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments or {}},
        })
        payload = {} if result is None else result
        if isinstance(payload, dict) and payload.get("isError") is True:
            detail = extract_tool_text(payload) or f"MCP 工具 {tool_name} 执行失败"
            raise MCPClientError(self._scrub(detail)[:400], is_tool_error=True)
        return payload


def extract_tool_text(result: Any) -> str:
    """从 MCP tools/call 结果的 content 数组中提取可读文本。"""
    if isinstance(result, str):
        return result.strip()
    if not isinstance(result, dict):
        return ""
    content = result.get("content")
    if isinstance(content, list):
        parts = [
            str(item.get("text"))
            for item in content
            if isinstance(item, dict) and item.get("text") is not None
        ]
        if parts:
            return "\n".join(parts).strip()
    return ""


def parse_tool_payload(result: Any) -> Any:
    """解析 MCP 工具结果：兼容顶层数组、structuredContent、单段 JSON 文本及多段 JSON 文本。"""
    if isinstance(result, list):
        return result
    if not isinstance(result, dict):
        return result
    if "structuredContent" in result and result["structuredContent"] is not None:
        return result["structuredContent"]
    content = result.get("content")
    if isinstance(content, list):
        text_parts = [
            str(item.get("text")).strip()
            for item in content
            if isinstance(item, dict) and item.get("text") is not None and str(item.get("text")).strip()
        ]
        if len(text_parts) > 1:
            # 某些 MCP 服务会把列表中的每个元素分别包装为独立的 content text 项。
            parsed_items: list[Any] = []
            all_json = True
            for part in text_parts:
                try:
                    parsed_items.append(json.loads(part))
                except ValueError:
                    all_json = False
                    break
            if all_json:
                return parsed_items
    text = extract_tool_text(result)
    if not text:
        return result
    try:
        return json.loads(text)
    except ValueError:
        return text
