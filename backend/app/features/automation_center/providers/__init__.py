"""自动化中心流水线 Provider 契约与工厂导出。"""

from app.features.automation_center.providers.base import (
    AutomationProvider,
    ProviderConnectionResult,
    ProviderError,
    ProviderExecution,
    RemoteJob,
)
from app.features.automation_center.providers.factory import ProviderFactory, provider_factory
from app.features.automation_center.providers.mcp_provider import McpPipelineProvider

__all__ = [
    "AutomationProvider",
    "McpPipelineProvider",
    "ProviderConnectionResult",
    "ProviderError",
    "ProviderExecution",
    "ProviderFactory",
    "RemoteJob",
    "provider_factory",
]
