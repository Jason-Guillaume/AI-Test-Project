"""按接入配置选择流水线 Provider。

当前仅注册项目级 MCP 流水线适配器；已下线的云效 Flow、Dagu 与 LEGACY 配置不再可执行。
"""

from __future__ import annotations

from collections.abc import Callable

from app.features.automation_center.models.entities import AutomationIntegrationConfig
from app.features.automation_center.providers.base import AutomationProvider, ProviderError
from app.features.automation_center.providers.mcp_provider import McpPipelineProvider

ProviderBuilder = Callable[[AutomationIntegrationConfig], AutomationProvider]


class ProviderFactory:
    """Provider 注册表；具体平台分支集中在此处。"""

    def __init__(self) -> None:
        self._builders: dict[str, ProviderBuilder] = {
            "MCP": McpPipelineProvider.from_config,
        }

    def register(self, provider_type: str, builder: ProviderBuilder) -> None:
        """注册新的 Provider 实现，便于后续扩展其他流水线接入。"""
        self._builders[provider_type.strip().upper()] = builder

    def get(
        self,
        provider_type: str | None,
        config: AutomationIntegrationConfig,
    ) -> AutomationProvider:
        """获取对应 Provider；已下线或未注册的平台明确失败。"""
        key = (provider_type or "").strip().upper()
        builder = self._builders.get(key)
        if builder is None:
            raise ProviderError(f"执行平台已下线或暂不支持：{key or '未指定'}")
        return builder(config)


provider_factory = ProviderFactory()
