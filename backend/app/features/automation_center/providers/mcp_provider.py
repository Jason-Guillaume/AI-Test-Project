"""基于 MCP Streamable HTTP 的流水线执行适配器（首期支持 Jenkins MCP Server）。

复用 app.mcp.client.MCPStreamableHTTPClient 完成握手、工具发现和工具调用。
核心设计约束：
1. 连接测试仅执行 initialize + tools/list，绝不触发任何构建。
2. 分别判定「连接成功」与「可执行流水线」，缺少必需工具时明确列明缺项。
3. 并发触发按本次提交获得的 queue_id / build_number 跟踪构建，绝不查询 Job 最近一次构建。
4. 触发超时或响应缺少可追踪标识时返回 uncertain=True（待核对），避免自动重发。
5. 支持通过 mcp_tool_mapping 扩展或覆盖工具名和参数键，便于后续对接公司平台。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from app.core.security.crypto import decrypt_secret
from app.features.automation_center.models.entities import AutomationIntegrationConfig
from app.features.automation_center.providers.base import (
    ProviderConnectionResult,
    ProviderError,
    ProviderExecution,
    RemoteJob,
)
from app.features.automation_center.providers.status import map_external_status
from app.mcp.client import MCPClientError, MCPStreamableHTTPClient, extract_tool_text, parse_tool_payload

# 逻辑操作对应的默认工具候选名（首期面向 Jenkins MCP Server 插件，后续可通过 tool_mapping 扩展）
DEFAULT_TOOL_CANDIDATES: dict[str, tuple[str, ...]] = {
    "list_jobs": ("getJobs", "listJobs", "list_jobs"),
    "get_job": ("getJob", "getJobInfo", "get_job"),
    "trigger_build": ("triggerBuild", "buildJob", "trigger_build"),
    "get_queue_item": ("getQueueItem", "get_queue_item"),
    "get_build": ("getBuild", "getBuildInfo", "get_build"),
    "get_build_log": ("getBuildLog", "getConsoleOutput", "get_build_log"),
    "stop_build": ("stopBuild", "abortBuild", "cancelBuild", "stop_build"),
}

REQUIRED_OPERATIONS: tuple[tuple[str, str], ...] = (
    ("list_jobs", "列出 Job（getJobs）"),
    ("trigger_build", "触发参数化构建（triggerBuild）"),
    ("get_queue_item", "查询队列项（getQueueItem）"),
    ("get_build", "查询构建状态（getBuild）"),
)

_QUEUE_URL_RE = re.compile(r"/queue/item/(\d+)")
_BUILD_URL_RE = re.compile(r"/(\d+)/?$")
_HEX_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")


def _clean_sha(value: Any) -> str | None:
    """校验并归一化 Git 提交 SHA（支持 7~64 位十六进制串）。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if _HEX_SHA_RE.fullmatch(text):
        return text.lower()
    return None


def _extract_job_parameters(payload: Any) -> tuple[list[str], bool | None]:
    """从 Jenkins Job 定义提取参数名列表；若响应未携带参数定义字段则返回 parameterized=None。"""
    if not isinstance(payload, dict):
        return [], None
    has_meta = False
    names: list[str] = []
    seen: set[str] = set()

    def _collect(entries: Any) -> None:
        if not isinstance(entries, list):
            return
        for entry in entries:
            if isinstance(entry, str) and entry.strip():
                key = entry.strip()
                if key not in seen:
                    seen.add(key)
                    names.append(key)
            elif isinstance(entry, dict):
                key = str(entry.get("name") or entry.get("key") or "").strip()
                if key and key not in seen:
                    seen.add(key)
                    names.append(key)

    for direct_key in ("parameterDefinitions", "parameters", "buildParameters"):
        if direct_key in payload:
            has_meta = True
            _collect(payload.get(direct_key))

    for prop_key in ("property", "properties"):
        props = payload.get(prop_key)
        if isinstance(props, list):
            has_meta = True
            for prop in props:
                if isinstance(prop, dict) and "parameterDefinitions" in prop:
                    _collect(prop.get("parameterDefinitions"))

    if not has_meta:
        return [], None
    return names, len(names) > 0


def _extract_actual_commit_sha(payload: Any, build_number: str | None = None) -> str | None:
    """从 Jenkins getBuild 响应中提取本次构建实际检出的 Git 提交 SHA。"""
    if not isinstance(payload, dict):
        return None
    # 1. 优先读取显式提交字段（兼容自定义 MCP 适配器或扁平化 Jenkins MCP 返回）
    for key in (
        "actualCommitSha", "actual_commit_sha", "gitCommit", "git_commit",
        "commitSha", "commit_sha", "scmRevision", "revision", "sha1",
    ):
        found = _clean_sha(payload.get(key))
        if found:
            return found

    scm = payload.get("scm")
    if isinstance(scm, dict):
        for key in ("commit", "commitSha", "sha", "sha1", "revision"):
            found = _clean_sha(scm.get(key))
            if found:
                return found
        last_rev = scm.get("lastBuiltRevision")
        if isinstance(last_rev, dict):
            found = _clean_sha(last_rev.get("SHA1") or last_rev.get("sha1"))
            if found:
                return found

    # 2. 解析 Jenkins 标准 actions 中的 BuildData（hudson.plugins.git.util.BuildData）
    actions = payload.get("actions")
    if isinstance(actions, list):
        for action in actions:
            if not isinstance(action, dict):
                continue
            last_rev = action.get("lastBuiltRevision")
            if isinstance(last_rev, dict):
                found = _clean_sha(last_rev.get("SHA1") or last_rev.get("sha1"))
                if found:
                    return found
            by_branch = action.get("buildsByBranchName")
            if isinstance(by_branch, dict):
                # 若提供构建号，优先匹配 buildNumber 一致的分支记录
                for entry in by_branch.values():
                    if not isinstance(entry, dict):
                        continue
                    if build_number and str(entry.get("buildNumber") or "") == str(build_number):
                        rev = entry.get("revision")
                        if isinstance(rev, dict):
                            found = _clean_sha(rev.get("SHA1") or rev.get("sha1"))
                            if found:
                                return found
                if len(by_branch) == 1:
                    only = next(iter(by_branch.values()))
                    if isinstance(only, dict) and isinstance(only.get("revision"), dict):
                        found = _clean_sha(only["revision"].get("SHA1") or only["revision"].get("sha1"))
                        if found:
                            return found
    return None


def _extract_build_parameters(payload: Any) -> dict[str, str]:
    """从 Jenkins getBuild 响应提取本次构建实际接收的参数（ParametersAction）。"""
    if not isinstance(payload, dict):
        return {}
    result: dict[str, str] = {}
    raw_params = payload.get("parameters")
    if isinstance(raw_params, dict):
        for k, v in raw_params.items():
            if v is not None:
                result[str(k)] = str(v)
    actions = payload.get("actions")
    if isinstance(actions, list):
        for action in actions:
            if not isinstance(action, dict):
                continue
            params = action.get("parameters")
            if isinstance(params, list):
                for item in params:
                    if isinstance(item, dict) and item.get("name"):
                        val = item.get("value")
                        result[str(item["name"])] = "" if val is None else str(val)
    return result


def _extract_queue_id(payload: Any) -> str | None:
    """从 triggerBuild / 队列响应中提取本次提交的唯一队列项 ID。"""
    if isinstance(payload, int) and not isinstance(payload, bool) and payload > 0:
        return str(payload)
    if isinstance(payload, dict):
        for key in (
            "queueId",
            "queue_id",
            "queueItemId",
            "queue_item_id",
            "queueItemNumber",
            "queueNumber",
            "queue_number",
            "itemId",
            "item_id",
            "id",
        ):
            val = payload.get(key)
            if val is not None and not isinstance(val, bool) and str(val).strip():
                # 仅在明确队列上下文或纯数字/短 ID 时采纳
                return str(val).strip()
        for key in ("queueUrl", "queueLocation", "queueItemUrl", "location", "url"):
            val = payload.get(key)
            if isinstance(val, str):
                match = _QUEUE_URL_RE.search(val)
                if match:
                    return match.group(1)
        for nested_key in ("queueItem", "queue", "data", "result"):
            nested = payload.get(nested_key)
            if isinstance(nested, dict):
                found = _extract_queue_id(nested)
                if found:
                    return found
    elif isinstance(payload, str):
        stripped = payload.strip()
        if stripped.isdigit() and int(stripped) > 0:
            return stripped
        match = _QUEUE_URL_RE.search(stripped)
        if match:
            return match.group(1)
        m2 = re.search(r"queue\s*(?:item|id|number)?\s*[:=#]?\s*(\d+)", stripped, re.IGNORECASE)
        if m2:
            return m2.group(1)
    return None


def _extract_build_number(payload: Any) -> str | None:
    """从 triggerBuild / getQueueItem / getBuild 响应中提取明确的构建号。"""
    if isinstance(payload, dict):
        for key in ("buildNumber", "build_number", "number"):
            val = payload.get(key)
            if val is not None and not isinstance(val, bool) and str(val).strip().isdigit():
                return str(val).strip()
        for nested_key in ("executable", "build", "data", "result"):
            nested = payload.get(nested_key)
            if isinstance(nested, dict):
                found = _extract_build_number(nested)
                if found:
                    return found
    elif isinstance(payload, str):
        m = re.search(r"build\s*(?:number|#)?\s*[:=#]?\s*(\d+)", payload, re.IGNORECASE)
        if m:
            return m.group(1)
    return None


def _extract_url(payload: Any) -> str:
    """提取外部运行或构建链接。"""
    if isinstance(payload, dict):
        for key in ("url", "buildUrl", "build_url", "runUrl", "webUrl"):
            val = payload.get(key)
            if isinstance(val, str) and val.startswith(("http://", "https://")):
                return val.strip()[:1000]
        executable = payload.get("executable")
        if isinstance(executable, dict):
            return _extract_url(executable)
    return ""


def _parse_timestamp_ms(value: Any) -> datetime | None:
    """把毫秒时间戳或 ISO 字符串转为本地无时区 datetime。"""
    if isinstance(value, (int, float)) and value > 0:
        seconds = value / 1000.0 if value > 1e11 else float(value)
        return datetime.fromtimestamp(seconds)
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError:
            return None
    return None


def evaluate_mcp_capabilities(
    discovered_tools: list[dict[str, Any]],
    tool_mapping: dict[str, Any] | None = None,
) -> tuple[bool, dict[str, Any], list[str]]:
    """根据已发现工具与自定义映射，评估「可执行流水线」能力与缺项。"""
    tool_index = {
        str(item.get("name", "")).strip(): item
        for item in discovered_tools
        if isinstance(item, dict) and item.get("name")
    }
    lower_index = {name.lower(): name for name in tool_index}
    mapping = tool_mapping if isinstance(tool_mapping, dict) else {}

    resolved: dict[str, str] = {}
    for op_key, candidates in DEFAULT_TOOL_CANDIDATES.items():
        custom_entry = mapping.get(op_key)
        custom_name = (
            custom_entry.get("tool") if isinstance(custom_entry, dict) else custom_entry
        )
        if isinstance(custom_name, str) and custom_name.strip():
            target = custom_name.strip()
            if target in tool_index:
                resolved[op_key] = target
            elif target.lower() in lower_index:
                resolved[op_key] = lower_index[target.lower()]
            continue
        for candidate in candidates:
            if candidate in tool_index:
                resolved[op_key] = candidate
                break
            if candidate.lower() in lower_index:
                resolved[op_key] = lower_index[candidate.lower()]
                break

    missing_required: list[str] = []
    for op_key, label in REQUIRED_OPERATIONS:
        if op_key not in resolved:
            custom_entry = mapping.get(op_key)
            custom_name = (
                custom_entry.get("tool") if isinstance(custom_entry, dict) else custom_entry
            )
            missing_required.append(f"{label}（映射工具 {custom_name} 未发现）" if custom_name else label)

    executable_ready = len(missing_required) == 0
    capabilities = {
        "can_connect": True,
        "can_trigger_build": executable_ready,
        "resolved_tools": resolved,
        "missing_required_tools": missing_required,
        "optional_capabilities": {
            "inspect_job": "get_job" in resolved,
            "console_log": "get_build_log" in resolved,
            "stop_build": "stop_build" in resolved,
        },
        "discovered_tool_count": len(tool_index),
    }
    return executable_ready, capabilities, missing_required


class McpPipelineProvider:
    """通过 MCP Streamable HTTP 对接 Jenkins 及可扩展流水线平台的 Provider。"""

    provider_type = "MCP"

    def __init__(
        self,
        *,
        endpoint: str,
        auth_type: str = "none",
        username: str | None = None,
        secret: str | None = None,
        tool_mapping: dict[str, Any] | None = None,
        cached_tools: list[dict[str, Any]] | None = None,
        cached_capabilities: dict[str, Any] | None = None,
        timeout_seconds: float = 15.0,
        client: MCPStreamableHTTPClient | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.auth_type = auth_type
        self.username = username
        self.secret = secret
        self.tool_mapping = tool_mapping if isinstance(tool_mapping, dict) else {}
        self._cached_tools = list(cached_tools or [])
        self._cached_capabilities = dict(cached_capabilities or {})
        self._client = client or MCPStreamableHTTPClient(
            endpoint,
            auth_type=auth_type,
            username=username,
            secret=secret,
            timeout_seconds=timeout_seconds,
        )

    @classmethod
    def from_config(cls, config: AutomationIntegrationConfig) -> "McpPipelineProvider":
        """从数据库配置构造 MCP Provider，并解密凭据。"""
        endpoint = (config.mcp_endpoint or "").strip()
        if not endpoint:
            raise ProviderError("MCP 连接地址未配置")
        auth_type = (config.mcp_auth_type or "none").strip().lower()
        secret = decrypt_secret(config.mcp_secret_encrypted) if auth_type in {"bearer", "basic"} else None
        if auth_type in {"bearer", "basic"} and not secret:
            raise ProviderError("MCP 凭据未配置或无法解密，请重新保存凭据")
        return cls(
            endpoint=endpoint,
            auth_type=auth_type,
            username=config.mcp_username,
            secret=secret,
            tool_mapping=config.mcp_tool_mapping if isinstance(config.mcp_tool_mapping, dict) else {},
            cached_tools=config.discovered_tools_json if isinstance(config.discovered_tools_json, list) else [],
            cached_capabilities=config.capabilities_json if isinstance(config.capabilities_json, dict) else {},
        )

    def close(self) -> None:
        """释放底层 MCP HTTP 客户端连接。"""
        self._client.close()

    def _resolved_tool(self, operation: str, *, required: bool = True) -> str | None:
        """解析逻辑操作对应的实际 MCP 工具名；缓存缺失时执行一次只读 tools/list。"""
        resolved = self._cached_capabilities.get("resolved_tools")
        if isinstance(resolved, dict) and resolved.get(operation):
            return str(resolved[operation])
        if not self._cached_tools:
            try:
                self._cached_tools = self._client.list_tools()
            except MCPClientError as exc:
                raise ProviderError(
                    str(exc), status_code=exc.status_code,
                    is_timeout=exc.is_timeout, is_tool_error=exc.is_tool_error,
                ) from exc
        _, caps, _ = evaluate_mcp_capabilities(self._cached_tools, self.tool_mapping)
        self._cached_capabilities = caps
        tool_name = caps["resolved_tools"].get(operation)
        if not tool_name and required:
            raise ProviderError(f"当前 MCP 连接缺少所需工具（{operation}），请检查插件版本或账号权限")
        return tool_name

    def _tool_schema_properties(self, tool_name: str) -> set[str]:
        """读取已发现工具的 inputSchema.properties 键集合，用于参数名自适应。"""
        for item in self._cached_tools:
            if item.get("name") == tool_name:
                schema = item.get("inputSchema")
                if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
                    return set(schema["properties"].keys())
        return set()

    def _param_key(self, operation: str, tool_name: str, logical_arg: str, candidates: tuple[str, ...]) -> str:
        """优先采用自定义工具映射的参数名，否则按 inputSchema 匹配，最后使用默认候选。"""
        entry = self.tool_mapping.get(operation)
        if isinstance(entry, dict) and isinstance(entry.get("params"), dict):
            mapped = entry["params"].get(logical_arg)
            if isinstance(mapped, str) and mapped.strip():
                return mapped.strip()
        props = self._tool_schema_properties(tool_name)
        for cand in candidates:
            if cand in props:
                return cand
        return candidates[0]

    def _call(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        """调用指定 MCP 工具并将异常统一转换为 ProviderError。"""
        try:
            raw = self._client.call_tool(tool_name, arguments)
            return parse_tool_payload(raw)
        except MCPClientError as exc:
            raise ProviderError(
                str(exc),
                status_code=exc.status_code,
                is_timeout=exc.is_timeout,
                is_tool_error=exc.is_tool_error,
            ) from exc

    def test_connection(self, resource_id: str | None = None) -> ProviderConnectionResult:
        """仅执行 MCP 握手和 tools/list 工具发现，绝不触发构建。"""
        try:
            init_result = self._client.initialize()
            tools = self._client.list_tools()
        except MCPClientError as exc:
            raise ProviderError(
                str(exc), status_code=exc.status_code,
                is_timeout=exc.is_timeout, is_tool_error=exc.is_tool_error,
            ) from exc

        self._cached_tools = tools
        executable_ready, capabilities, missing_required = evaluate_mcp_capabilities(tools, self.tool_mapping)
        server_info = init_result.get("serverInfo") if isinstance(init_result, dict) else {}
        server_name = str(server_info.get("name") or "") if isinstance(server_info, dict) else ""
        server_version = str(server_info.get("version") or "") if isinstance(server_info, dict) else ""
        capabilities["server_name"] = server_name
        capabilities["server_version"] = server_version
        capabilities["protocol_version"] = self._client.protocol_version
        self._cached_capabilities = capabilities

        # 如果指定了 resource_id（如验证项目绑定的 Job），优先使用 getJob 精准校验（兼容文件夹与超过分页上限的 Job），
        # 仅在服务端未暴露 getJob 时回退到只读 list_jobs。
        if resource_id:
            if not executable_ready:
                return ProviderConnectionResult(
                    ok=False,
                    executable_ready=False,
                    message=f"MCP 连接成功，但缺少执行必需工具：{'、'.join(missing_required)}",
                    service_version=server_version or None,
                    server_name=server_name or None,
                    discovered_tools=tools,
                    capabilities=capabilities,
                    missing_required_tools=missing_required,
                )
            matched = self._verify_remote_job_exists(resource_id)
            if not matched:
                raise ProviderError(f"远端未找到目标 Job：{resource_id}")
            return ProviderConnectionResult(
                ok=True,
                executable_ready=True,
                message=f"连接正常，已确认远端任务 {resource_id}",
                service_version=server_version or None,
                server_name=server_name or None,
                discovered_tools=tools,
                capabilities=capabilities,
                missing_required_tools=[],
            )

        if executable_ready:
            message = f"可以连接（已发现 {len(tools)} 个工具），且具备触发与跟踪构建能力"
        else:
            message = f"可以连接（已发现 {len(tools)} 个工具），但缺少触发/跟踪构建能力或权限：{'、'.join(missing_required)}"
        return ProviderConnectionResult(
            ok=True,
            executable_ready=executable_ready,
            message=message,
            service_version=server_version or None,
            server_name=server_name or None,
            discovered_tools=tools,
            capabilities=capabilities,
            missing_required_tools=missing_required,
        )

    def list_jobs(self, parent_full_name: str | None = None) -> list[RemoteJob]:
        """调用只读 list_jobs 工具获取远端 Job 列表。"""
        tool_name = self._resolved_tool("list_jobs", required=True)
        assert tool_name is not None
        args: dict[str, Any] = {}
        if parent_full_name:
            key = self._param_key("list_jobs", tool_name, "parent", ("parentFullName", "folder", "parent"))
            args[key] = parent_full_name
        payload = self._call(tool_name, args)
        raw_items = self._extract_job_list(payload)
        jobs: list[RemoteJob] = []
        seen: set[str] = set()
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            full_name = str(item.get("fullName") or item.get("full_name") or item.get("name") or "").strip().strip("/")
            if not full_name or full_name in seen:
                continue
            seen.add(full_name)
            params_list, parameterized = _extract_job_parameters(item)
            jobs.append(RemoteJob(
                full_name=full_name,
                name=str(item.get("name") or full_name.split("/")[-1]).strip(),
                url=str(item.get("url") or "").strip()[:1000],
                description=str(item.get("description") or "").strip()[:500],
                buildable=bool(item.get("buildable", True)),
                parameters=tuple(params_list),
                parameterized=parameterized,
            ))
        return jobs

    def inspect_job_parameters(self, resource_id: str) -> list[str] | None:
        """只读探测远端 Jenkins Job 声明的构建参数列表；无法探测时返回 None。"""
        get_job_tool = self._resolved_tool("get_job", required=False)
        if get_job_tool:
            job_key = self._param_key("get_job", get_job_tool, "job", ("jobFullName", "jobName", "job", "name"))
            try:
                payload = self._call(get_job_tool, {job_key: resource_id})
                params_list, parameterized = _extract_job_parameters(payload)
                if parameterized is not None:
                    return params_list
            except ProviderError:
                # 若 getJob 不可用或权限受限，回退尝试从 list_jobs 元数据判断。
                pass
        list_tool = self._resolved_tool("list_jobs", required=False)
        if list_tool:
            try:
                for job in self.list_jobs():
                    if job.full_name == resource_id or job.name == resource_id:
                        if job.parameterized is not None:
                            return list(job.parameters)
                        return None
            except ProviderError:
                return None
        return None

    def _verify_remote_job_exists(self, resource_id: str) -> bool:
        """优先调用 getJob 精准核验远端任务存在性，未暴露 getJob 或返回结构不足时回退到 list_jobs。"""
        get_job_tool = self._resolved_tool("get_job", required=False)
        if get_job_tool:
            job_key = self._param_key("get_job", get_job_tool, "job", ("jobFullName", "jobName", "job", "name"))
            try:
                payload = self._call(get_job_tool, {job_key: resource_id})
                if isinstance(payload, dict) and any(
                    payload.get(field) for field in ("fullName", "full_name", "name", "url", "_class")
                ):
                    return True
            except ProviderError as exc:
                # 明确返回 404 或工具报不存在时直接判定未找到；仅在未知格式时尝试列表兜底。
                if exc.status_code == 404:
                    return False
        jobs = self.list_jobs()
        return any(job.full_name == resource_id or job.name == resource_id for job in jobs)

    @staticmethod
    def _extract_job_list(payload: Any) -> list[dict[str, Any]]:
        """兼容 list / {jobs/items/data/results/list: [...]} / NDJSON 字符串多种工具返回结构。"""
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            for key in ("jobs", "items", "data", "results", "list"):
                val = payload.get(key)
                if isinstance(val, list):
                    return [item for item in val if isinstance(item, dict)]
        if isinstance(payload, str):
            items: list[dict[str, Any]] = []
            for line in payload.splitlines():
                text = line.strip()
                if not text:
                    continue
                try:
                    import json as _json
                    parsed = _json.loads(text)
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    items.append(parsed)
                elif isinstance(parsed, list):
                    items.extend(x for x in parsed if isinstance(x, dict))
            if items:
                return items
        return []

    def trigger_run(self, resource_id: str, params: dict[str, Any]) -> ProviderExecution:
        """触发参数化构建并提取本次提交的队列/构建标识；超时或无标识时标记待核对。"""
        tool_name = self._resolved_tool("trigger_build", required=True)
        assert tool_name is not None
        job_key = self._param_key("trigger_build", tool_name, "job", ("jobFullName", "jobName", "job", "name"))
        params_key = self._param_key("trigger_build", tool_name, "parameters", ("parameters", "params", "buildParams"))

        build_params = self._build_parameters(params)
        arguments: dict[str, Any] = {job_key: resource_id}
        if build_params:
            arguments[params_key] = build_params
        # Jenkins MCP Server 支持通过 tree 精简返回，确保稳定拿到队列 id 与 executable[number,url]。
        if "tree" in self._tool_schema_properties(tool_name):
            arguments["tree"] = "id,executable[number,url],url"

        try:
            payload = self._call(tool_name, arguments)
        except ProviderError as exc:
            if exc.is_timeout:
                # 触发请求已发出但等待响应超时：绝不自动重发，返回待核对状态由人工确认。
                return ProviderExecution(
                    provider_type=self.provider_type,
                    status="UNVERIFIED",
                    external_status="TRIGGER_TIMEOUT",
                    error_message="触发请求超时，远端可能已受理构建；状态已标记为待核对，平台不会自动重试",
                    uncertain=True,
                )
            raise

        queue_id = _extract_queue_id(payload)
        build_number = _extract_build_number(payload)
        run_url = _extract_url(payload)
        if not queue_id and not build_number:
            # 远端未返回可追踪的队列项或构建号：绝不回退查询 Job 最近一次构建。
            return ProviderExecution(
                provider_type=self.provider_type,
                run_url=run_url or None,
                status="UNVERIFIED",
                external_status="MISSING_TRACKING_ID",
                error_message="远端未返回队列 ID 或构建号，无法唯一关联本次构建；状态已标记为待核对",
                uncertain=True,
                raw=payload if isinstance(payload, dict) else {"raw": str(payload)[:500]},
            )

        external_run_id = f"build:{build_number}" if build_number else f"queue:{queue_id}"
        status = "RUNNING" if build_number else "PENDING"
        external_status = "BUILDING" if build_number else "QUEUED"
        return ProviderExecution(
            provider_type=self.provider_type,
            external_run_id=external_run_id,
            queue_id=queue_id,
            build_number=build_number,
            run_url=run_url or None,
            status=status,
            external_status=external_status,
            raw=payload if isinstance(payload, dict) else {"raw": str(payload)[:500]},
        )

    def get_run(
        self,
        resource_id: str,
        external_run_id: str | None = None,
        *,
        queue_id: str | None = None,
        build_number: str | None = None,
    ) -> ProviderExecution:
        """严格按本次提交的 build_number 或 queue_id 查询构建状态，绝不查 Job 最新构建。"""
        resolved_build = build_number
        resolved_queue = queue_id
        if not resolved_build and external_run_id and external_run_id.startswith("build:"):
            resolved_build = external_run_id.split(":", 1)[1]
        if not resolved_queue and external_run_id and external_run_id.startswith("queue:"):
            resolved_queue = external_run_id.split(":", 1)[1]

        run_url = ""
        # 尚未拿到构建号时，先通过本次提交的 queue_id 查队列项。
        if not resolved_build:
            if not resolved_queue:
                raise ProviderError("缺少可追踪的队列 ID 或构建号，无法查询构建状态")
            queue_tool = self._resolved_tool("get_queue_item", required=True)
            assert queue_tool is not None
            q_key = self._param_key("get_queue_item", queue_tool, "queue_id", ("id", "queueId", "queue_id"))
            q_arg: Any = int(resolved_queue) if resolved_queue.isdigit() else resolved_queue
            queue_args: dict[str, Any] = {q_key: q_arg}
            if "tree" in self._tool_schema_properties(queue_tool):
                queue_args["tree"] = "id,cancelled,why,executable[number,url],url"
            queue_payload = self._call(queue_tool, queue_args)
            if isinstance(queue_payload, dict) and queue_payload.get("cancelled") is True:
                return ProviderExecution(
                    provider_type=self.provider_type,
                    external_run_id=f"queue:{resolved_queue}",
                    queue_id=resolved_queue,
                    status="CANCELLED",
                    external_status="QUEUE_CANCELLED",
                    finished_at=datetime.now(),
                    raw=queue_payload,
                )
            resolved_build = _extract_build_number(queue_payload)
            run_url = _extract_url(queue_payload)
            if not resolved_build:
                why = str(queue_payload.get("why") or "")[:300] if isinstance(queue_payload, dict) else ""
                return ProviderExecution(
                    provider_type=self.provider_type,
                    external_run_id=f"queue:{resolved_queue}",
                    queue_id=resolved_queue,
                    run_url=run_url or None,
                    status="PENDING",
                    external_status="QUEUED",
                    error_message=why or None,
                    raw=queue_payload if isinstance(queue_payload, dict) else {},
                )

        # 已关联到具体 build_number，查询该次构建详情。
        build_tool = self._resolved_tool("get_build", required=True)
        assert build_tool is not None
        job_key = self._param_key("get_build", build_tool, "job", ("jobFullName", "jobName", "job", "name"))
        num_key = self._param_key("get_build", build_tool, "build_number", ("buildNumber", "number", "build_number"))
        num_arg: Any = int(resolved_build) if str(resolved_build).isdigit() else resolved_build
        build_payload = self._call(build_tool, {job_key: resource_id, num_key: num_arg})
        if not isinstance(build_payload, dict):
            raise ProviderError("MCP getBuild 返回结构无法解析")

        mapped_status = map_external_status(build_payload)
        raw_result = str(
            build_payload.get("result")
            or ("BUILDING" if build_payload.get("building") else "")
            or mapped_status
        ).strip().upper()
        started_at = _parse_timestamp_ms(build_payload.get("timestamp") or build_payload.get("startedAt"))
        duration_ms = build_payload.get("duration") if isinstance(build_payload.get("duration"), int) else None
        finished_at = None
        if mapped_status in {"SUCCESS", "FAILED", "CANCELLED", "TIMEOUT"}:
            if started_at and duration_ms is not None and duration_ms >= 0:
                finished_at = datetime.fromtimestamp(started_at.timestamp() + duration_ms / 1000.0)
            else:
                finished_at = datetime.now()

        actual_commit_sha = _extract_actual_commit_sha(build_payload, str(resolved_build))
        build_parameters = _extract_build_parameters(build_payload)
        return ProviderExecution(
            provider_type=self.provider_type,
            external_run_id=f"build:{resolved_build}",
            queue_id=resolved_queue,
            build_number=str(resolved_build),
            run_url=_extract_url(build_payload) or run_url or None,
            status=mapped_status,
            external_status=raw_result[:40],
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=duration_ms,
            actual_commit_sha=actual_commit_sha,
            build_parameters=build_parameters,
            raw=build_payload,
        )

    def get_log(
        self,
        resource_id: str,
        external_run_id: str | None = None,
        *,
        build_number: str | None = None,
        max_bytes: int = 200_000,
    ) -> str | None:
        """按实例实际暴露的日志工具读取构建控制台日志。"""
        log_tool = self._resolved_tool("get_build_log", required=False)
        if not log_tool:
            raise ProviderError("当前 MCP 连接未暴露或未授权构建日志工具")
        resolved_build = build_number
        if not resolved_build and external_run_id and external_run_id.startswith("build:"):
            resolved_build = external_run_id.split(":", 1)[1]
        if not resolved_build:
            raise ProviderError("构建尚未分配构建号，暂时无法读取日志")
        job_key = self._param_key("get_build_log", log_tool, "job", ("jobFullName", "jobName", "job", "name"))
        num_key = self._param_key("get_build_log", log_tool, "build_number", ("buildNumber", "number", "build_number"))
        num_arg: Any = int(resolved_build) if str(resolved_build).isdigit() else resolved_build
        payload = self._call(log_tool, {job_key: resource_id, num_key: num_arg})
        if isinstance(payload, str):
            text = payload
        elif isinstance(payload, dict):
            text = str(payload.get("log") or payload.get("content") or payload.get("text") or extract_tool_text(payload))
        else:
            text = str(payload)
        encoded = text.encode("utf-8", errors="replace")
        if len(encoded) > max_bytes:
            return encoded[-max_bytes:].decode("utf-8", errors="replace")
        return text

    def stop_run(
        self,
        resource_id: str,
        external_run_id: str | None = None,
        *,
        queue_id: str | None = None,
        build_number: str | None = None,
    ) -> bool:
        """按实例实际暴露的取消工具停止构建。"""
        stop_tool = self._resolved_tool("stop_build", required=False)
        if not stop_tool:
            raise ProviderError("当前 MCP 连接未暴露或未授权取消构建工具")
        resolved_build = build_number
        if not resolved_build and external_run_id and external_run_id.startswith("build:"):
            resolved_build = external_run_id.split(":", 1)[1]
        if not resolved_build:
            raise ProviderError("构建尚未分配构建号，当前无法通过 MCP 取消")
        job_key = self._param_key("stop_build", stop_tool, "job", ("jobFullName", "jobName", "job", "name"))
        num_key = self._param_key("stop_build", stop_tool, "build_number", ("buildNumber", "number", "build_number"))
        num_arg: Any = int(resolved_build) if str(resolved_build).isdigit() else resolved_build
        self._call(stop_tool, {job_key: resource_id, num_key: num_arg})
        return True

    @staticmethod
    def _build_parameters(params: dict[str, Any]) -> dict[str, str]:
        """汇总传给参数化构建的非空字符串参数，按项目的检出参数映射传递仓库/分支/提交/运行标识。"""
        result: dict[str, str] = {}
        variables = params.get("variables")
        if isinstance(variables, dict):
            for key, val in variables.items():
                if val is not None and str(val) != "":
                    result[str(key)] = str(val)

        checkout_cfg = params.get("checkout_param_config")
        cfg = checkout_cfg if isinstance(checkout_cfg, dict) else {}
        branch_param = str(cfg.get("branch_param") if cfg.get("branch_param") is not None else "BRANCH").strip()
        commit_param = str(cfg.get("commit_param") if cfg.get("commit_param") is not None else "GIT_COMMIT").strip()
        repo_url_param = str(cfg.get("repo_url_param") if cfg.get("repo_url_param") is not None else "REPO_URL").strip()
        run_id_param = str(cfg.get("run_id_param") if cfg.get("run_id_param") is not None else "PLATFORM_EXECUTION_ID").strip()
        pass_commit = cfg.get("pass_commit_sha", True) is not False
        pass_repo_url = cfg.get("pass_repo_url", True) is not False

        branch_val = params.get("branch")
        if branch_param and isinstance(branch_val, str) and branch_val.strip():
            result[branch_param] = branch_val.strip()
        commit_val = params.get("expected_commit_sha")
        if pass_commit and commit_param and isinstance(commit_val, str) and commit_val.strip():
            result[commit_param] = commit_val.strip()
        repo_url_val = params.get("repository_url")
        if pass_repo_url and repo_url_param and isinstance(repo_url_val, str) and repo_url_val.strip():
            result[repo_url_param] = repo_url_val.strip()
        run_token_val = params.get("platform_run_token")
        if run_id_param and isinstance(run_token_val, str) and run_token_val.strip():
            result[run_id_param] = run_token_val.strip()

        for key, param_name in (
            ("environment_name", "ENVIRONMENT"),
            ("pytest_args", "PYTEST_ARGS"),
            ("test_tags", "TEST_TAGS"),
            ("test_scope", "TEST_SCOPE"),
        ):
            val = params.get(key)
            if isinstance(val, str) and val.strip():
                result.setdefault(param_name, val.strip())
        return result
