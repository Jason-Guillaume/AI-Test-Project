"""项目与项目成员管理服务（含批量角色解析、归档、软删除与回收站恢复）。"""
from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_org_role, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.core.soft_delete import active_only, restore_entity, soft_delete_entity
from app.modules.projects.models import Project, ProjectMember
from app.modules.projects.schemas import (
    ProjectCreateRequest,
    ProjectMemberAddRequest,
    ProjectMemberOut,
    ProjectMemberUpdateRequest,
    ProjectOut,
    ProjectUpdateRequest,
)
from app.modules.system.models import OrganizationMember, User
from app.modules.system.service import record_audit


def _to_project_out(project: Project, role: str) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        organization_id=project.organization_id,
        name=project.name,
        key=project.key,
        description=project.description,
        my_role=role,
        archived_at=project.archived_at,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def _to_member_out(member: ProjectMember, user: User) -> ProjectMemberOut:
    return ProjectMemberOut(
        id=member.id,
        project_id=member.project_id,
        user_id=user.id,
        username=user.username,
        email=user.email,
        full_name=user.full_name,
        role=member.role,
        created_at=member.created_at,
    )


def _resolve_batch_roles(db: Session, auth: AuthContext, projects: list[Project]) -> dict[int, str]:
    """批量解析用户在项目列表中的有效角色，消除列表接口 N+1 查询。"""
    if not projects:
        return {}
    if auth.is_admin:
        return {p.id: "owner" for p in projects}

    org_ids = {p.organization_id for p in projects}
    proj_ids = [p.id for p in projects]
    org_roles = dict(
        db.execute(
            select(OrganizationMember.organization_id, OrganizationMember.role).where(
                OrganizationMember.user_id == auth.user_id,
                OrganizationMember.organization_id.in_(org_ids),
            )
        ).all()
    )
    proj_roles = dict(
        db.execute(
            select(ProjectMember.project_id, ProjectMember.role).where(
                ProjectMember.user_id == auth.user_id,
                ProjectMember.project_id.in_(proj_ids),
            )
        ).all()
    )

    result: dict[int, str] = {}
    for proj in projects:
        if org_roles.get(proj.organization_id) in {"owner", "admin"}:
            result[proj.id] = "owner"
        else:
            result[proj.id] = proj_roles.get(proj.id, "viewer")
    return result


class ProjectService:
    """项目与成员管理服务。"""

    @staticmethod
    def list_projects(
        db: Session,
        auth: AuthContext,
        *,
        page: int,
        page_size: int,
        organization_id: int | None = None,
        keyword: str | None = None,
        include_archived: bool = False,
    ) -> PaginatedResponse[ProjectOut]:
        stmt = active_only(select(Project), Project)
        if include_archived and not auth.is_admin:
            raise AppError(403, "FORBIDDEN", "仅平台管理员可查看已归档项目")
        if not include_archived:
            stmt = stmt.where(Project.archived_at.is_(None))

        if organization_id is not None:
            require_org_role(db, auth, organization_id, min_role="member")
            stmt = stmt.where(Project.organization_id == organization_id)

        if not auth.is_admin:
            my_org_ids = select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == auth.user_id
            )
            admin_org_ids = select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == auth.user_id,
                OrganizationMember.role.in_(["owner", "admin"]),
            )
            member_proj_ids = select(ProjectMember.project_id).where(
                ProjectMember.user_id == auth.user_id
            )
            stmt = stmt.where(
                Project.organization_id.in_(my_org_ids),
                or_(Project.organization_id.in_(admin_org_ids), Project.id.in_(member_proj_ids)),
            )

        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(Project.name.ilike(pattern), Project.key.ilike(pattern)))

        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        projects = list(
            db.scalars(
                stmt.order_by(Project.id.desc()).offset((page - 1) * page_size).limit(page_size)
            ).all()
        )
        role_map = _resolve_batch_roles(db, auth, projects)
        items = [_to_project_out(p, role_map[p.id]) for p in projects]
        return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)

    @staticmethod
    def create_project(db: Session, auth: AuthContext, body: ProjectCreateRequest) -> ProjectOut:
        require_org_role(db, auth, body.organization_id, min_role="admin")
        dup = db.scalar(
            select(Project.id).where(
                Project.organization_id == body.organization_id,
                Project.key == body.key.upper(),
                Project.deleted_at.is_(None),
            )
        )
        if dup is not None:
            raise AppError(409, "PROJECT_KEY_EXISTS", "该组织下已存在相同项目标识（key）")

        project = Project(
            organization_id=body.organization_id,
            name=body.name.strip(),
            key=body.key.strip().upper(),
            description=body.description.strip(),
            created_by=auth.user_id,
        )
        db.add(project)
        try:
            db.flush()
        except Exception as exc:
            from sqlalchemy.exc import IntegrityError

            if isinstance(exc, IntegrityError):
                db.rollback()
                raise AppError(409, "PROJECT_KEY_EXISTS", "该组织下已存在相同项目标识（key）") from exc
            raise
        db.add(ProjectMember(project_id=project.id, user_id=auth.user_id, role="owner"))
        record_audit(
            db,
            action="project.create",
            resource_type="project",
            resource_id=project.id,
            summary=f"创建项目：{project.name}（{project.key}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=project.organization_id,
            project_id=project.id,
        )
        db.commit()
        db.refresh(project)
        return _to_project_out(project, "owner")

    @staticmethod
    def get_project(db: Session, auth: AuthContext, project_id: int) -> ProjectOut:
        _, role = require_project_role(db, auth, project_id, min_role="viewer")
        project = db.get(Project, project_id)
        assert project is not None
        return _to_project_out(project, role)

    @staticmethod
    def update_project(
        db: Session, auth: AuthContext, project_id: int, body: ProjectUpdateRequest
    ) -> ProjectOut:
        org_id, role = require_project_role(db, auth, project_id, min_role="owner")
        project = db.get(Project, project_id)
        assert project is not None
        if body.name is not None:
            project.name = body.name.strip()
        if body.description is not None:
            project.description = body.description.strip()
        record_audit(
            db,
            action="project.update",
            resource_type="project",
            resource_id=project.id,
            summary=f"更新项目：{project.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project.id,
        )
        db.commit()
        db.refresh(project)
        return _to_project_out(project, role)

    @staticmethod
    def archive_project(
        db: Session, auth: AuthContext, project_id: int, *, restore: bool = False
    ) -> ProjectOut:
        org_id, role = require_project_role(db, auth, project_id, min_role="owner")
        project = db.get(Project, project_id)
        assert project is not None
        project.archived_at = None if restore else datetime.now(UTC)
        record_audit(
            db,
            action="project.restore" if restore else "project.archive",
            resource_type="project",
            resource_id=project.id,
            summary=f"{'恢复' if restore else '归档'}项目：{project.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project.id,
        )
        db.commit()
        db.refresh(project)
        return _to_project_out(project, role)

    @staticmethod
    def delete_project(db: Session, auth: AuthContext, project_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        project = db.get(Project, project_id)
        assert project is not None
        soft_delete_entity(project)
        record_audit(
            db,
            action="project.delete",
            resource_type="project",
            resource_id=project.id,
            summary=f"软删除项目：{project.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project.id,
        )
        db.commit()

    @staticmethod
    def restore_deleted_project(db: Session, auth: AuthContext, project_id: int) -> ProjectOut:
        """从回收站恢复已软删除项目（仅组织 admin/owner 或平台管理员）。"""
        project = db.get(Project, project_id)
        if project is None or project.deleted_at is None:
            raise AppError(404, "PROJECT_NOT_FOUND", "回收站中未找到该项目")
        require_org_role(db, auth, project.organization_id, min_role="admin")
        restore_entity(project)
        record_audit(
            db,
            action="project.undelete",
            resource_type="project",
            resource_id=project.id,
            summary=f"从回收站恢复项目：{project.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=project.organization_id,
            project_id=project.id,
        )
        db.commit()
        db.refresh(project)
        return _to_project_out(project, "owner")

    @staticmethod
    def list_members(db: Session, auth: AuthContext, project_id: int) -> list[ProjectMemberOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.execute(
            select(ProjectMember, User)
            .join(User, User.id == ProjectMember.user_id)
            .where(ProjectMember.project_id == project_id)
            .order_by(ProjectMember.id.asc())
        ).all()
        return [_to_member_out(m, u) for m, u in rows]

    @staticmethod
    def add_member(
        db: Session, auth: AuthContext, project_id: int, body: ProjectMemberAddRequest
    ) -> ProjectMemberOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        target = db.get(User, body.user_id)
        if target is None or not target.is_active:
            raise AppError(404, "USER_NOT_FOUND", "目标用户不存在或已停用")
        org_member = db.scalar(
            select(OrganizationMember.id).where(
                OrganizationMember.organization_id == org_id,
                OrganizationMember.user_id == body.user_id,
            )
        )
        if org_member is None:
            raise AppError(400, "USER_NOT_IN_ORGANIZATION", "目标用户不属于该项目所在组织，请先将其加入组织")
        exists = db.scalar(
            select(ProjectMember.id).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == body.user_id,
            )
        )
        if exists is not None:
            raise AppError(409, "MEMBER_EXISTS", "该用户已是项目成员")

        member = ProjectMember(project_id=project_id, user_id=body.user_id, role=body.role)
        db.add(member)
        db.flush()
        record_audit(
            db,
            action="project.member.add",
            resource_type="project_member",
            resource_id=member.id,
            summary=f"添加项目成员：{target.username}（{body.role}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(member)
        return _to_member_out(member, target)

    @staticmethod
    def update_member(
        db: Session, auth: AuthContext, project_id: int, user_id: int, body: ProjectMemberUpdateRequest
    ) -> ProjectMemberOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        member = db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
        if member is None:
            raise AppError(404, "MEMBER_NOT_FOUND", "项目成员不存在")
        member.role = body.role
        target = db.get(User, user_id)
        assert target is not None
        record_audit(
            db,
            action="project.member.update",
            resource_type="project_member",
            resource_id=member.id,
            summary=f"更新项目成员角色：{target.username} -> {body.role}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(member)
        return _to_member_out(member, target)

    @staticmethod
    def remove_member(db: Session, auth: AuthContext, project_id: int, user_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        member = db.scalar(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == user_id,
            )
        )
        if member is None:
            raise AppError(404, "MEMBER_NOT_FOUND", "项目成员不存在")
        db.delete(member)
        record_audit(
            db,
            action="project.member.remove",
            resource_type="project_member",
            resource_id=user_id,
            summary=f"移除项目成员 user_id={user_id}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
