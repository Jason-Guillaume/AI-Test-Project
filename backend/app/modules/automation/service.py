"""平台原生本地项目管理与自动化流水线业务服务门面（向后兼容 re-export）。

按职责已拆分为：
- local_project_service.py: 授权本地项目与可选远端 Git 仓库管理
- pipeline_def_service.py: 流水线定义、DAG 校验、版本与发布、定时同步
- pipeline_run_service.py: 流水线触发、从失败步骤重跑、历史与日志查询
"""
from __future__ import annotations

from app.modules.automation import executor as _pipeline_executor  # noqa: F401  # 确保向统一执行引擎注册 pipeline handler
from app.modules.automation.local_project_service import (
    LocalProjectService,
    parse_git_smart_http_refs,
    parse_jenkins_mcp_payload,
)
from app.modules.automation.pipeline_def_service import PipelineDefinitionService
from app.modules.automation.pipeline_run_service import PipelineRunService


class AutomationService(LocalProjectService, PipelineDefinitionService, PipelineRunService):
    """原生本地项目管理、DAG 流水线全生命周期与执行门面服务。"""


__all__ = [
    "AutomationService",
    "LocalProjectService",
    "PipelineDefinitionService",
    "PipelineRunService",
    "parse_git_smart_http_refs",
    "parse_jenkins_mcp_payload",
]
