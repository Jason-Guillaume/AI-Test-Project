"""基于官方 MCP Python SDK（modelcontextprotocol/python-sdk）的 MCP Server 接入与治理服务。

安全与治理能力：
- 支持 stdio 与 Streamable HTTP（及旧版 SSE 兼容）传输方式；
- 默认严禁任意命令执行权限（allow_command_execution=False，stdio 仅允许安全白名单可执行文件）；
- 支持服务连通性检查、工具发现、基于 inputSchema 的参数校验、工具级启停、权限与项目隔离、加密凭据注入、
  调用超时、连接关闭/异常恢复与统一 ToolExecutionLog 审计日志。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import jsonschema
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.deps import PROJECT_ROLE_RANK, AuthContext, require_project_role
from app.core.errors import AppError
from app.core.outbound_http import AsyncGuardedTransport
from app.modules.agents.models import McpServer
from app.modules.agents.tool_registry import record_tool_execution_log
from app.modules.projects.models import Credential
from app.modules.system.service import record_audit

# 严禁作为 stdio MCP 命令启动的任意 Shell 解释器
FORBIDDEN_STDIO_BINARIES = {"sh", "bash", "zsh", "dash", "ksh", "csh", "cmd", "cmd.exe", "powershell", "pwsh"}
SAFE_STDIO_BINARIES = {"python", "python3", "uvx", "npx", "node", "mcp-server-fetch", "mcp-server-filesystem"}


def _validate_stdio_policy(command: str, allow_command_execution: bool) -> None:
    """默认禁止任意 MCP 命令执行权限；仅当显式授权且非 Shell 解释器时才允许 stdio 启动。"""
    if not allow_command_execution:
        raise AppError(
            403,
            "MCP_COMMAND_EXECUTION_DENIED",
            "安全策略默认禁止 MCP stdio 命令执行权限，需项目负责人显式开启 allow_command_execution 并限定安全命令",
        )
    binary = Path(command.strip()).name.lower()
    if not binary or binary in FORBIDDEN_STDIO_BINARIES:
        raise AppError(403, "MCP_FORBIDDEN_COMMAND", f"禁止将任意 Shell 解释器 ({binary or 'empty'}) 配置为 MCP 命令")
    if binary not in SAFE_STDIO_BINARIES and not binary.startswith("python3."):
        raise AppError(403, "MCP_COMMAND_NOT_ALLOWLISTED", f"命令 {binary} 不在受控 MCP stdio 白名单内")


def _resolve_mcp_auth_headers(db: Session, srv: McpServer) -> dict[str, str]:
    """按需解密项目凭据用于 MCP HTTP 请求头，绝不写入日志或返回响应。"""
    if not srv.credential_id:
        return {}
    cred = db.scalar(
        select(Credential).where(Credential.id == srv.credential_id, Credential.project_id == srv.project_id)
    )
    if cred is None or not cred.encrypted_value:
        return {}
    secret = decrypt_secret(cred.encrypted_value)
    return {"Authorization": f"Bearer {secret}"} if secret else {}


def _filter_tools_by_policy(srv: McpServer, tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 allowed_tools 白名单与 disabled_tools 禁用列表过滤工具。"""
    disabled = set(srv.disabled_tools or [])
    allowed = set(srv.allowed_tools or [])
    result: list[dict[str, Any]] = []
    for t in tools:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        name = str(t["name"])
        if name in disabled:
            continue
        if allowed and name not in allowed:
            continue
        result.append(t)
    return result


def _parse_legacy_sse_jsonrpc(raw_text: str) -> dict[str, Any]:
    """兼容旧版 SSE JSON-RPC 帧响应解析。"""
    text = raw_text.strip()
    if "data:" in text:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("data:"):
                candidate = line[5:].strip()
                if candidate and candidate != "[DONE]":
                    try:
                        return json.loads(candidate)
                    except json.JSONDecodeError:
                        continue
    return json.loads(text)


class McpManagerService:
    """MCP Server 全生命周期与官方 SDK 调度管理服务。"""

    @staticmethod
    def list_servers(db: Session, auth: AuthContext, project_id: int) -> list[McpServer]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(select(McpServer).where(McpServer.project_id == project_id).order_by(McpServer.id.desc())).all()
        )

    @staticmethod
    def create_server(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> McpServer:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        if data.get("transport") == "stdio":
            _validate_stdio_policy(str(data.get("command") or ""), bool(data.get("allow_command_execution", False)))
        srv = McpServer(project_id=project_id, **data)
        db.add(srv)
        db.flush()
        record_audit(
            db,
            action="mcp_server.create",
            resource_type="mcp_server",
            resource_id=srv.id,
            summary=f"新增 MCP Server：{srv.name} ({srv.transport})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(srv)
        return srv

    @staticmethod
    def update_server(
        db: Session, auth: AuthContext, project_id: int, server_id: int, data: dict[str, Any]
    ) -> McpServer:
        require_project_role(db, auth, project_id, min_role="owner")
        srv = db.scalar(select(McpServer).where(McpServer.id == server_id, McpServer.project_id == project_id))
        if srv is None:
            raise AppError(404, "MCP_NOT_FOUND", "MCP Server 不存在")
        next_transport = str(data.get("transport") or srv.transport)
        if next_transport == "stdio" and any(k in data for k in ("transport", "command", "allow_command_execution")):
            _validate_stdio_policy(str(data.get("command") if "command" in data else srv.command), bool(data.get("allow_command_execution") if "allow_command_execution" in data else srv.allow_command_execution))
        for k, v in data.items():
            if v is not None:
                setattr(srv, k, v)
        db.commit()
        db.refresh(srv)
        return srv

    @staticmethod
    def toggle_tool(
        db: Session, auth: AuthContext, project_id: int, server_id: int, *, tool_name: str, enabled: bool
    ) -> McpServer:
        """单独启用或禁用指定 MCP 工具。"""
        require_project_role(db, auth, project_id, min_role="owner")
        srv = db.scalar(select(McpServer).where(McpServer.id == server_id, McpServer.project_id == project_id))
        if srv is None:
            raise AppError(404, "MCP_NOT_FOUND", "MCP Server 不存在")
        disabled = list(srv.disabled_tools or [])
        if enabled and tool_name in disabled:
            disabled.remove(tool_name)
        elif not enabled and tool_name not in disabled:
            disabled.append(tool_name)
        srv.disabled_tools = disabled
        db.commit()
        db.refresh(srv)
        return srv

    @staticmethod
    async def _discover_via_sdk(db: Session, srv: McpServer) -> list[dict[str, Any]]:
        """使用官方 MCP Python SDK 建立受控连接、发现工具并在退出时干净关闭连接。"""
        timeout = float(min(max(srv.timeout_seconds, 3), 60))
        if srv.transport == "stdio":
            _validate_stdio_policy(srv.command, srv.allow_command_execution)
            # 严格最小环境变量隔离，绝不传 env=None 导致继承宿主机 SECRET_KEY/DATABASE_URL
            safe_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            for k in srv.env_keys_json or []:
                if k in os.environ and not any(s in k.upper() for s in ("SECRET", "DATABASE_URL", "ENCRYPTION", "PASSWORD")):
                    safe_env[k] = os.environ[k]
            params = StdioServerParameters(command=srv.command, args=list(srv.args_json or []), env=safe_env)
            async with asyncio.timeout(timeout):
                async with stdio_client(params) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        res = await session.list_tools()
                        return [
                            {
                                "name": t.name,
                                "description": t.description or "",
                                "inputSchema": t.inputSchema or {"type": "object", "properties": {}},
                                "annotations": t.annotations.model_dump(mode="json", exclude_none=True) if getattr(t, "annotations", None) else {},
                            }
                            for t in res.tools
                        ]

        if not srv.endpoint_url:
            raise AppError(400, "MCP_ENDPOINT_MISSING", "未配置 endpoint_url")
        headers = _resolve_mcp_auth_headers(db, srv)

        if srv.transport == "streamable_http":
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(headers=headers, timeout=timeout, trust_env=False, transport=AsyncGuardedTransport(), follow_redirects=False) as http_client:
                    async with streamable_http_client(srv.endpoint_url, http_client=http_client) as (
                        read_stream,
                        write_stream,
                        _,
                    ):
                        async with ClientSession(read_stream, write_stream) as session:
                            await session.initialize()
                            res = await session.list_tools()
                            return [
                                {
                                    "name": t.name,
                                    "description": t.description or "",
                                    "inputSchema": t.inputSchema or {"type": "object", "properties": {}},
                                    "annotations": t.annotations.model_dump(mode="json", exclude_none=True) if getattr(t, "annotations", None) else {},
                                }
                                for t in res.tools
                            ]

        # 兼容旧版 SSE JSON-RPC 端点（如测试桩或历史 SSE MCP 服务端）
        async with httpx.AsyncClient(headers=headers, timeout=timeout, trust_env=False, transport=AsyncGuardedTransport(), follow_redirects=False) as client:
            resp = await client.post(
                srv.endpoint_url,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            )
        if resp.status_code >= 400:
            raise RuntimeError(f"MCP 返回 HTTP {resp.status_code}")
        parsed = _parse_legacy_sse_jsonrpc(resp.text)
        raw_tools = parsed.get("result", {}).get("tools") or parsed.get("tools") or []
        return [
            {
                "name": str(t["name"]),
                "description": str(t.get("description") or ""),
                "inputSchema": t.get("inputSchema") or {"type": "object", "properties": {}},
                "annotations": t.get("annotations") if isinstance(t.get("annotations"), dict) else {},
            }
            for t in raw_tools
            if isinstance(t, dict) and t.get("name")
        ]

    @staticmethod
    async def discover_tools(
        db: Session, auth: AuthContext, project_id: int, server_id: int
    ) -> dict[str, Any]:
        """检查 MCP Server 连通性并发现工具（强制过滤白名单与禁用列表）。"""
        require_project_role(db, auth, project_id, min_role="tester")
        srv = db.scalar(select(McpServer).where(McpServer.id == server_id, McpServer.project_id == project_id))
        if srv is None:
            raise AppError(404, "MCP_NOT_FOUND", "MCP Server 不存在")
        if not srv.enabled:
            raise AppError(400, "MCP_DISABLED", "该 MCP Server 已禁用")
        try:
            previous_tools = list(srv.discovered_tools or [])
            raw_tools = await McpManagerService._discover_via_sdk(db, srv)
            filtered = _filter_tools_by_policy(srv, raw_tools)
            prev_names = [str(t["name"]) for t in previous_tools if isinstance(t, dict) and t.get("name")]
            curr_names = [str(t["name"]) for t in filtered if isinstance(t, dict) and t.get("name")]
            prev_set, curr_set = set(prev_names), set(curr_names)
            diff = {"added_tools": [n for n in curr_names if n not in prev_set], "removed_tools": [n for n in prev_names if n not in curr_set], "unchanged_tools": [n for n in curr_names if n in prev_set]}
            srv.discovered_tools = filtered
            srv.last_connected_at = datetime.now(UTC)
            srv.last_error = ""
            db.commit()
            return {"ok": True, "transport": srv.transport, "tools": filtered, "diff": diff, **diff}
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001
            from app.core.redaction import redact_sensitive_text

            safe_err = redact_sensitive_text(str(exc))[:1000]
            srv.last_error = safe_err
            db.commit()
            return {"ok": False, "transport": srv.transport, "detail": f"MCP 连接失败：{safe_err}", "tools": []}

    @staticmethod
    def _validate_mcp_tool_call(
        db: Session, auth: AuthContext, project_id: int, server_id: int, tool_name: str, arguments: dict[str, Any]
    ) -> McpServer:
        _, role = require_project_role(db, auth, project_id, min_role="viewer")
        srv = db.scalar(select(McpServer).where(McpServer.id == server_id, McpServer.project_id == project_id))
        if srv is None:
            raise AppError(404, "MCP_NOT_FOUND", "MCP Server 不存在")
        if not srv.enabled:
            raise AppError(400, "MCP_DISABLED", "该 MCP Server 已禁用")
        if PROJECT_ROLE_RANK.get(role, 0) < PROJECT_ROLE_RANK.get(srv.required_role, 99):
            raise AppError(403, "MCP_PERMISSION_DENIED", f"当前角色 ({role}) 无权调用 MCP 服务 {srv.name}")
        if tool_name in (srv.disabled_tools or []):
            raise AppError(403, "MCP_TOOL_DISABLED", f"MCP 工具 {tool_name} 已被管理员禁用")
        if srv.allowed_tools and tool_name not in srv.allowed_tools:
            raise AppError(403, "MCP_TOOL_NOT_ALLOWED", f"MCP 工具 {tool_name} 不在允许白名单内")
        tool_meta = next((t for t in (srv.discovered_tools or []) if isinstance(t, dict) and t.get("name") == tool_name), None)
        if tool_meta and isinstance(tool_meta.get("inputSchema"), dict):
            try:
                jsonschema.validate(instance=arguments, schema=tool_meta["inputSchema"])
            except jsonschema.ValidationError as exc:
                raise AppError(422, "MCP_INVALID_ARGS", f"MCP 工具参数校验失败：{exc.message}") from exc
        return srv

    @staticmethod
    async def call_mcp_tool(
        db: Session,
        auth: AuthContext,
        project_id: int,
        server_id: int,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        session_id: int | None = None,
        trace_id: str = "",
    ) -> dict[str, Any]:
        """受控调用 MCP 工具：校验角色权限、白名单/启停状态、JSON Schema 参数、超时与审计落库。"""
        srv = McpManagerService._validate_mcp_tool_call(db, auth, project_id, server_id, tool_name, arguments)
        start = time.perf_counter()
        timeout = float(min(max(srv.timeout_seconds, 3), 120))
        log_common = dict(
            project_id=project_id,
            user_id=auth.user_id,
            tool_name=tool_name,
            args=arguments,
            session_id=session_id,
            tool_source="mcp",
            mcp_server_id=srv.id,
            trace_id=trace_id,
        )
        try:
            from app.core.redaction import redact_sensitive_data

            result_payload = await McpManagerService._invoke_via_sdk(db, srv, tool_name, arguments, timeout)
            safe_payload = redact_sensitive_data(result_payload, max_depth=20)
            record_tool_execution_log(
                db, status="succeeded", duration_ms=int((time.perf_counter() - start) * 1000), **log_common
            )
            db.commit()
            return {"server_id": srv.id, "tool_name": tool_name, "trust_level": "UNTRUSTED_MCP_DATA", "result": safe_payload}
        except TimeoutError as exc:
            record_tool_execution_log(
                db, status="timeout", duration_ms=int((time.perf_counter() - start) * 1000), error_message="MCP 调用超时", **log_common
            )
            db.commit()
            raise AppError(504, "MCP_TIMEOUT", f"MCP 工具 {tool_name} 调用超时（>{int(timeout)}s）") from exc
        except Exception as exc:  # noqa: BLE001
            from app.core.redaction import redact_sensitive_text

            safe_err = redact_sensitive_text(str(exc))[:1000]
            srv.last_error = safe_err
            record_tool_execution_log(
                db, status="failed", duration_ms=int((time.perf_counter() - start) * 1000), error_message=safe_err, **log_common
            )
            db.commit()
            raise AppError(502, "MCP_CALL_FAILED", f"MCP 工具调用失败：{safe_err}") from exc

    @staticmethod
    async def _invoke_via_sdk(
        db: Session, srv: McpServer, tool_name: str, arguments: dict[str, Any], timeout: float
    ) -> Any:
        if srv.transport == "stdio":
            _validate_stdio_policy(srv.command, srv.allow_command_execution)
            safe_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            for k in srv.env_keys_json or []:
                if k in os.environ and not any(s in k.upper() for s in ("SECRET", "DATABASE_URL", "ENCRYPTION", "PASSWORD")):
                    safe_env[k] = os.environ[k]
            params = StdioServerParameters(command=srv.command, args=list(srv.args_json or []), env=safe_env)
            async with asyncio.timeout(timeout):
                async with stdio_client(params) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        res = await session.call_tool(tool_name, arguments)
                        return [c.model_dump(mode="json") for c in res.content]

        headers = _resolve_mcp_auth_headers(db, srv)
        if srv.transport == "streamable_http":
            async with asyncio.timeout(timeout):
                async with httpx.AsyncClient(headers=headers, timeout=timeout, trust_env=False, transport=AsyncGuardedTransport(), follow_redirects=False) as http_client:
                    async with streamable_http_client(srv.endpoint_url, http_client=http_client) as (
                        read_stream,
                        write_stream,
                        _,
                    ):
                        async with ClientSession(read_stream, write_stream) as session:
                            await session.initialize()
                            res = await session.call_tool(tool_name, arguments)
                            return [c.model_dump(mode="json") for c in res.content]

        async with httpx.AsyncClient(headers=headers, timeout=timeout, trust_env=False, transport=AsyncGuardedTransport(), follow_redirects=False) as client:
            resp = await client.post(
                srv.endpoint_url,
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool_name, "arguments": arguments}},
            )
        if resp.status_code >= 400:
            raise RuntimeError(f"MCP 返回 HTTP {resp.status_code}")
        return _parse_legacy_sse_jsonrpc(resp.text).get("result")
