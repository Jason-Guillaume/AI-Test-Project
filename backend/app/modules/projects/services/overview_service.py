"""工作台概览聚合服务（归属 projects 层，消除 system -> projects 循环依赖）。"""
from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember, User
from app.modules.system.schemas import DashboardOverviewOut


class DashboardOverviewService:
    """跨组织/项目工作台概览统计服务（仅聚合真实组织、项目与账号运行指标）。"""

    @staticmethod
    def get_overview(db: Session, auth: AuthContext) -> DashboardOverviewOut:
        if auth.is_admin:
            org_count = (
                db.scalar(select(func.count()).select_from(Organization).where(Organization.deleted_at.is_(None))) or 0
            )
            project_count = (
                db.scalar(select(func.count()).select_from(Project).where(Project.deleted_at.is_(None))) or 0
            )
            archived_project_count = (
                db.scalar(
                    select(func.count())
                    .select_from(Project)
                    .where(Project.deleted_at.is_(None), Project.archived_at.is_not(None))
                )
                or 0
            )
            active_project_count = max(project_count - archived_project_count, 0)
            active_users: int | None = (
                db.scalar(select(func.count()).select_from(User).where(User.is_active.is_(True))) or 0
            )
            total_users: int | None = db.scalar(select(func.count()).select_from(User)) or 0
            admin_users: int | None = (
                db.scalar(
                    select(func.count()).select_from(User).where(User.is_active.is_(True), User.is_admin.is_(True))
                )
                or 0
            )
        else:
            my_org_ids = select(OrganizationMember.organization_id).where(OrganizationMember.user_id == auth.user_id)
            org_count = (
                db.scalar(
                    select(func.count())
                    .select_from(Organization)
                    .where(Organization.deleted_at.is_(None), Organization.id.in_(my_org_ids))
                )
                or 0
            )
            admin_org_ids = select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == auth.user_id,
                OrganizationMember.role.in_(["owner", "admin"]),
            )
            member_proj_ids = select(ProjectMember.project_id).where(ProjectMember.user_id == auth.user_id)
            visible_filter = (
                Project.deleted_at.is_(None),
                Project.organization_id.in_(my_org_ids),
                or_(Project.organization_id.in_(admin_org_ids), Project.id.in_(member_proj_ids)),
            )
            project_count = db.scalar(select(func.count()).select_from(Project).where(*visible_filter)) or 0
            archived_project_count = (
                db.scalar(
                    select(func.count()).select_from(Project).where(*visible_filter, Project.archived_at.is_not(None))
                )
                or 0
            )
            active_project_count = max(project_count - archived_project_count, 0)
            active_users = None
            total_users = None
            admin_users = None

        return DashboardOverviewOut(
            organization_count=org_count,
            project_count=project_count,
            active_project_count=active_project_count,
            archived_project_count=archived_project_count,
            active_user_count=active_users,
            total_user_count=total_users,
            admin_user_count=admin_users,
        )
