"""项目模块核心业务逻辑（项目、成员 RBAC、环境、加密凭据、授权出站目标）。"""
from __future__ import annotations

from datetime import UTC, datetime
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_secret, mask_secret
from app.core.deps import AuthContext, require_org_role, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.projects.models import (
    AuthorizedTarget,
    Credential,
    Environment,
    Project,
    ProjectMember,
)
from app.modules.projects.schemas import (
    AuthorizedTargetCreateRequest,
    AuthorizedTargetOut,
    CredentialCreateRequest,
    CredentialOut,
    CredentialUpdateRequest,
    EnvironmentCreateRequest,
    EnvironmentOut,
    EnvironmentUpdateRequest,
    ProjectCreateRequest,
    ProjectMemberAddRequest,
    ProjectMemberOut,
    ProjectMemberUpdateRequest,
    ProjectOut,
    ProjectUpdateRequest,
)
from app.modules.system.models import OrganizationMember, User
from app.modules.system.service import record_audit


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
        stmt = select(Project).where(Project.deleted_at.is_(None))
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
        projects = db.scalars(
            stmt.order_by(Project.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()

        items: list[ProjectOut] = []
        for p in projects:
            _, role = require_project_role(db, auth, p.id, min_role="viewer")
            items.append(
                ProjectOut(
                    id=p.id,
                    organization_id=p.organization_id,
                    name=p.name,
                    key=p.key,
                    description=p.description,
                    my_role=role,
                    archived_at=p.archived_at,
                    created_at=p.created_at,
                    updated_at=p.updated_at,
                )
            )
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
        db.flush()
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
        return ProjectOut(
            id=project.id,
            organization_id=project.organization_id,
            name=project.name,
            key=project.key,
            description=project.description,
            my_role="owner",
            archived_at=project.archived_at,
            created_at=project.created_at,
            updated_at=project.updated_at,
        )

    @staticmethod
    def get_project(db: Session, auth: AuthContext, project_id: int) -> ProjectOut:
        _, role = require_project_role(db, auth, project_id, min_role="viewer")
        project = db.get(Project, project_id)
        assert project is not None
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

    @staticmethod
    def archive_project(db: Session, auth: AuthContext, project_id: int, *, restore: bool = False) -> ProjectOut:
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

    @staticmethod
    def delete_project(db: Session, auth: AuthContext, project_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        project = db.get(Project, project_id)
        assert project is not None
        project.deleted_at = datetime.now(UTC)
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
    def list_members(db: Session, auth: AuthContext, project_id: int) -> list[ProjectMemberOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.execute(
            select(ProjectMember, User)
            .join(User, User.id == ProjectMember.user_id)
            .where(ProjectMember.project_id == project_id)
            .order_by(ProjectMember.id.asc())
        ).all()
        return [
            ProjectMemberOut(
                id=m.id,
                project_id=m.project_id,
                user_id=u.id,
                username=u.username,
                email=u.email,
                full_name=u.full_name,
                role=m.role,
                created_at=m.created_at,
            )
            for m, u in rows
        ]

    @staticmethod
    def add_member(
        db: Session, auth: AuthContext, project_id: int, body: ProjectMemberAddRequest
    ) -> ProjectMemberOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        target = db.get(User, body.user_id)
        if target is None or not target.is_active:
            raise AppError(404, "USER_NOT_FOUND", "目标用户不存在或已停用")
        # 强制组织边界：只有所属组织成员才能加入该项目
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
        return ProjectMemberOut(
            id=member.id,
            project_id=member.project_id,
            user_id=target.id,
            username=target.username,
            email=target.email,
            full_name=target.full_name,
            role=member.role,
            created_at=member.created_at,
        )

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
        return ProjectMemberOut(
            id=member.id,
            project_id=member.project_id,
            user_id=target.id,
            username=target.username,
            email=target.email,
            full_name=target.full_name,
            role=member.role,
            created_at=member.created_at,
        )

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


class EnvironmentService:
    """项目环境管理服务。"""

    @staticmethod
    def list_environments(db: Session, auth: AuthContext, project_id: int) -> list[EnvironmentOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(Environment)
            .where(Environment.project_id == project_id)
            .order_by(Environment.is_default.desc(), Environment.id.asc())
        ).all()
        return [EnvironmentOut.model_validate(e) for e in rows]

    @staticmethod
    def create_environment(
        db: Session, auth: AuthContext, project_id: int, body: EnvironmentCreateRequest
    ) -> EnvironmentOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        dup = db.scalar(
            select(Environment.id).where(
                Environment.project_id == project_id, Environment.name == body.name.strip()
            )
        )
        if dup is not None:
            raise AppError(409, "ENV_NAME_EXISTS", "该项目下已存在同名环境")

        if body.is_default:
            for existing in db.scalars(select(Environment).where(Environment.project_id == project_id)).all():
                existing.is_default = False

        env = Environment(
            project_id=project_id,
            name=body.name.strip(),
            base_url=body.base_url.strip(),
            headers=body.headers,
            variables=body.variables,
            is_default=body.is_default,
            is_production=body.is_production,
        )
        db.add(env)
        db.flush()
        record_audit(
            db,
            action="environment.create",
            resource_type="environment",
            resource_id=env.id,
            summary=f"创建环境：{env.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(env)
        return EnvironmentOut.model_validate(env)

    @staticmethod
    def update_environment(
        db: Session, auth: AuthContext, project_id: int, env_id: int, body: EnvironmentUpdateRequest
    ) -> EnvironmentOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        env = db.scalar(
            select(Environment).where(Environment.id == env_id, Environment.project_id == project_id)
        )
        if env is None:
            raise AppError(404, "ENV_NOT_FOUND", "环境不存在")
        if body.name is not None and body.name.strip() != env.name:
            dup = db.scalar(
                select(Environment.id).where(
                    Environment.project_id == project_id,
                    Environment.name == body.name.strip(),
                    Environment.id != env_id,
                )
            )
            if dup is not None:
                raise AppError(409, "ENV_NAME_EXISTS", "该项目下已存在同名环境")
            env.name = body.name.strip()
        if body.base_url is not None:
            env.base_url = body.base_url.strip()
        if body.headers is not None:
            env.headers = body.headers
        if body.variables is not None:
            env.variables = body.variables
        if body.is_production is not None:
            env.is_production = body.is_production
        if body.is_default is True:
            for existing in db.scalars(select(Environment).where(Environment.project_id == project_id)).all():
                existing.is_default = existing.id == env.id
        elif body.is_default is False:
            env.is_default = False

        record_audit(
            db,
            action="environment.update",
            resource_type="environment",
            resource_id=env.id,
            summary=f"更新环境：{env.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(env)
        return EnvironmentOut.model_validate(env)

    @staticmethod
    def delete_environment(db: Session, auth: AuthContext, project_id: int, env_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        env = db.scalar(
            select(Environment).where(Environment.id == env_id, Environment.project_id == project_id)
        )
        if env is None:
            raise AppError(404, "ENV_NOT_FOUND", "环境不存在")
        if env.is_default:
            raise AppError(400, "CANNOT_DELETE_DEFAULT_ENV", "不能直接删除默认环境，请先切换默认环境")
        db.delete(env)
        record_audit(
            db,
            action="environment.delete",
            resource_type="environment",
            resource_id=env.id,
            summary=f"删除环境：{env.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()


class CredentialService:
    """项目加密凭据管理服务（严禁在响应与审计中泄露明文）。"""

    @staticmethod
    def list_credentials(db: Session, auth: AuthContext, project_id: int) -> list[CredentialOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(Credential).where(Credential.project_id == project_id).order_by(Credential.id.desc())
        ).all()
        return [CredentialOut.model_validate(c) for c in rows]

    @staticmethod
    def create_credential(
        db: Session, auth: AuthContext, project_id: int, body: CredentialCreateRequest
    ) -> CredentialOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        dup = db.scalar(
            select(Credential.id).where(
                Credential.project_id == project_id, Credential.name == body.name.strip()
            )
        )
        if dup is not None:
            raise AppError(409, "CREDENTIAL_EXISTS", "该项目下已存在同名凭据")
        cred = Credential(
            project_id=project_id,
            name=body.name.strip(),
            kind=body.kind,
            encrypted_value=encrypt_secret(body.secret_value),
            masked_value=mask_secret(body.secret_value),
            description=body.description.strip(),
            created_by=auth.user_id,
        )
        db.add(cred)
        db.flush()
        record_audit(
            db,
            action="credential.create",
            resource_type="credential",
            resource_id=cred.id,
            summary=f"创建加密凭据：{cred.name}（{cred.kind}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(cred)
        return CredentialOut.model_validate(cred)

    @staticmethod
    def update_credential(
        db: Session, auth: AuthContext, project_id: int, credential_id: int, body: CredentialUpdateRequest
    ) -> CredentialOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        cred = db.scalar(
            select(Credential).where(Credential.id == credential_id, Credential.project_id == project_id)
        )
        if cred is None:
            raise AppError(404, "CREDENTIAL_NOT_FOUND", "凭据不存在")
        if body.kind is not None:
            cred.kind = body.kind
        if body.secret_value is not None:
            cred.encrypted_value = encrypt_secret(body.secret_value)
            cred.masked_value = mask_secret(body.secret_value)
        if body.description is not None:
            cred.description = body.description.strip()
        record_audit(
            db,
            action="credential.update",
            resource_type="credential",
            resource_id=cred.id,
            summary=f"更新加密凭据：{cred.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(cred)
        return CredentialOut.model_validate(cred)

    @staticmethod
    def delete_credential(db: Session, auth: AuthContext, project_id: int, credential_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        cred = db.scalar(
            select(Credential).where(Credential.id == credential_id, Credential.project_id == project_id)
        )
        if cred is None:
            raise AppError(404, "CREDENTIAL_NOT_FOUND", "凭据不存在")
        db.delete(cred)
        record_audit(
            db,
            action="credential.delete",
            resource_type="credential",
            resource_id=cred.id,
            summary=f"删除加密凭据：{cred.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()


class AuthorizedTargetService:
    """项目授权出站目标白名单管理服务。"""

    @staticmethod
    def list_targets(db: Session, auth: AuthContext, project_id: int) -> list[AuthorizedTargetOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(AuthorizedTarget)
            .where(AuthorizedTarget.project_id == project_id)
            .order_by(AuthorizedTarget.id.desc())
        ).all()
        return [AuthorizedTargetOut.model_validate(t) for t in rows]

    @staticmethod
    def create_target(
        db: Session, auth: AuthContext, project_id: int, body: AuthorizedTargetCreateRequest
    ) -> AuthorizedTargetOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        host = body.host.strip().lower()
        dup = db.scalar(
            select(AuthorizedTarget.id).where(
                AuthorizedTarget.project_id == project_id,
                AuthorizedTarget.scheme == body.scheme,
                AuthorizedTarget.host == host,
                AuthorizedTarget.port == body.port,
            )
        )
        if dup is not None:
            raise AppError(409, "TARGET_EXISTS", "该授权目标已存在")
        target = AuthorizedTarget(
            project_id=project_id,
            scheme=body.scheme,
            host=host,
            port=body.port,
            allow_active_scan=body.allow_active_scan,
            note=body.note.strip(),
        )
        db.add(target)
        db.flush()
        record_audit(
            db,
            action="authorized_target.create",
            resource_type="authorized_target",
            resource_id=target.id,
            summary=f"添加授权目标：{target.scheme}://{target.host}:{target.port}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(target)
        return AuthorizedTargetOut.model_validate(target)

    @staticmethod
    def delete_target(db: Session, auth: AuthContext, project_id: int, target_id: int) -> None:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        target = db.scalar(
            select(AuthorizedTarget).where(
                AuthorizedTarget.id == target_id, AuthorizedTarget.project_id == project_id
            )
        )
        if target is None:
            raise AppError(404, "TARGET_NOT_FOUND", "授权目标不存在")
        db.delete(target)
        record_audit(
            db,
            action="authorized_target.delete",
            resource_type="authorized_target",
            resource_id=target.id,
            summary=f"移除授权目标：{target.scheme}://{target.host}:{target.port}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
