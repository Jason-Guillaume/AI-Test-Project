"""平台工具注册表兼容导出层（真实实现见 tool_registry.py）。"""
from app.modules.agents.tool_registry import (  # noqa: F401
    PLATFORM_TOOLS,
    ToolSpec,
    compute_args_hash,
    execute_platform_tool,
    record_tool_execution_log,
)
