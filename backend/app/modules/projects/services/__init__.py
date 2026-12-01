"""项目模块领域服务集合。"""
from __future__ import annotations

from app.modules.projects.services.authorized_target_service import AuthorizedTargetService
from app.modules.projects.services.credential_service import CredentialService
from app.modules.projects.services.environment_service import EnvironmentService
from app.modules.projects.services.overview_service import DashboardOverviewService
from app.modules.projects.services.project_service import ProjectService

__all__ = [
    "AuthorizedTargetService",
    "CredentialService",
    "DashboardOverviewService",
    "EnvironmentService",
    "ProjectService",
]
