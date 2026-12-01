"""系统模块核心业务逻辑（认证、锁定、吊销、用户、组织、Token、操作审计）。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import AuthContext, require_org_role
from app.core.errors import AppError
from app.core.logging import request_id_ctx
from app.core.pagination import PaginatedResponse
from app.core.security import (
    create_access_token,
    generate_api_token,
    hash_password,
    verify_password,
)
from app.modules.system.models import (
    ApiToken,
    AuditLog,
    Organization,
    OrganizationMember,
    RevokedToken,
    User,
)
from app.modules.system.schemas import (
    ApiTokenCreateRequest,
    ApiTokenCreateResponse,
    ApiTokenOut,
    AuditLogOut,
    ChangePasswordRequest,
    DashboardOverviewOut,
    LoginRequest,
    OrgMemberAddRequest,
    OrgMemberOut,
    OrgMemberUpdateRequest,
    OrganizationCreateRequest,
    OrganizationOut,
    OrganizationUpdateRequest,
    RegisterRequest,
    TokenResponse,
    UserCreateRequest,
    UserOut,
    UserUpdateRequest,
)


def record_audit(
    db: Session,
    *,
    action: str,
    resource_type: str,
    resource_id: str | int = "",
    summary: str = "",
    actor_user_id: int | None = None,
    actor_username: str = "system",
    organization_id: int | None = None,
    project_id: int | None = None,
    detail: dict | None = None,
) -> AuditLog:
    """记录关键业务操作审计日志（调用方统一 commit，保证业务与审计原子落库）。"""
    log = AuditLog(
        actor_user_id=actor_user_id,
        actor_username=actor_username,
        organization_id=organization_id,
        project_id=project_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id),
        summary=summary,
        detail=detail,
        request_id=request_id_ctx.get(),
    )
    db.add(log)
    return log


class AuthService:
    """认证、登录锁定、登出吊销与改密全端失效服务。"""

    @staticmethod
    def register(db: Session, body: RegisterRequest) -> UserOut:
        if not settings.ALLOW_SELF_REGISTER:
            raise AppError(403, "REGISTRATION_DISABLED", "当前平台已关闭自助注册")
        exists = db.scalar(
            select(User.id).where(or_(User.username == body.username, User.email == body.email))
        )
        if exists is not None:
            raise AppError(409, "USER_ALREADY_EXISTS", "用户名或邮箱已被占用")

        user = User(
            username=body.username,
            email=str(body.email),
            full_name=body.full_name.strip() or body.username,
            password_hash=hash_password(body.password),
            is_active=True,
            is_admin=False,
        )
        db.add(user)
        db.flush()
        record_audit(
            db,
            action="auth.register",
            resource_type="user",
            resource_id=user.id,
            summary=f"用户注册：{user.username}",
            actor_user_id=user.id,
            actor_username=user.username,
        )
        db.commit()
        db.refresh(user)
        return UserOut.model_validate(user)

    @staticmethod
    def login(db: Session, body: LoginRequest) -> TokenResponse:
        now = datetime.now(UTC)
        user = db.scalar(
            select(User).where(or_(User.username == body.username, User.email == body.username))
        )
        if user is None:
            raise AppError(401, "INVALID_CREDENTIALS", "用户名或密码错误")
        if not user.is_active:
            raise AppError(403, "USER_INACTIVE", "账号已被停用，请联系管理员")
        if user.locked_until and user.locked_until > now:
            raise AppError(423, "ACCOUNT_LOCKED", "密码连续错误次数过多，账号已暂时锁定，请稍后再试")

        if not verify_password(body.password, user.password_hash):
            user.failed_login_attempts += 1
            if user.failed_login_attempts >= settings.MAX_LOGIN_ATTEMPTS:
                user.locked_until = now + timedelta(minutes=settings.LOCKOUT_MINUTES)
            db.commit()
            raise AppError(401, "INVALID_CREDENTIALS", "用户名或密码错误")

        user.failed_login_attempts = 0
        user.locked_until = None
        user.last_login_at = now
        token, _, expires_at = create_access_token(user_id=user.id, token_version=user.token_version)
        record_audit(
            db,
            action="auth.login",
            resource_type="user",
            resource_id=user.id,
            summary=f"用户登录：{user.username}",
            actor_user_id=user.id,
            actor_username=user.username,
        )
        db.commit()
        db.refresh(user)
        return TokenResponse(
            access_token=token,
            expires_at=expires_at,
            user=UserOut.model_validate(user),
        )

    @staticmethod
    def logout(db: Session, auth: AuthContext) -> None:
        """吊销当前 JWT，使其立即可在服务端失效。"""
        if auth.token_jti:
            exists = db.scalar(select(RevokedToken.id).where(RevokedToken.jti == auth.token_jti))
            if exists is None:
                db.add(
                    RevokedToken(
                        jti=auth.token_jti,
                        user_id=auth.user_id,
                        expires_at=auth.token_expires_at or (datetime.now(UTC) + timedelta(days=1)),
                    )
                )
        record_audit(
            db,
            action="auth.logout",
            resource_type="user",
            resource_id=auth.user_id,
            summary=f"用户退出登录：{auth.username}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
        )
        db.commit()

    @staticmethod
    def change_password(db: Session, auth: AuthContext, body: ChangePasswordRequest) -> None:
        user = db.get(User, auth.user_id)
        if user is None:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")
        if not verify_password(body.old_password, user.password_hash):
            raise AppError(400, "INVALID_OLD_PASSWORD", "原密码不正确")
        user.password_hash = hash_password(body.new_password)
        user.token_version += 1  # 使该用户所有历史 JWT 全部失效
        record_audit(
            db,
            action="auth.change_password",
            resource_type="user",
            resource_id=user.id,
            summary=f"用户修改密码并失效历史令牌：{user.username}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
        )
        db.commit()


class UserService:
    """平台用户管理服务（平台管理员操作）。"""

    @staticmethod
    def list_users(
        db: Session, *, page: int, page_size: int, keyword: str | None = None, is_active: bool | None = None
    ) -> PaginatedResponse[UserOut]:
        stmt = select(User)
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(
                or_(User.username.ilike(pattern), User.email.ilike(pattern), User.full_name.ilike(pattern))
            )
        if is_active is not None:
            stmt = stmt.where(User.is_active == is_active)

        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(User.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return PaginatedResponse(
            items=[UserOut.model_validate(u) for u in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    @staticmethod
    def create_user(db: Session, auth: AuthContext, body: UserCreateRequest) -> UserOut:
        exists = db.scalar(
            select(User.id).where(or_(User.username == body.username, User.email == body.email))
        )
        if exists is not None:
            raise AppError(409, "USER_ALREADY_EXISTS", "用户名或邮箱已存在")
        user = User(
            username=body.username,
            email=str(body.email),
            full_name=body.full_name.strip() or body.username,
            password_hash=hash_password(body.password),
            is_admin=body.is_admin,
            is_active=True,
        )
        db.add(user)
        db.flush()
        record_audit(
            db,
            action="user.create",
            resource_type="user",
            resource_id=user.id,
            summary=f"创建用户：{user.username}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
        )
        db.commit()
        db.refresh(user)
        return UserOut.model_validate(user)

    @staticmethod
    def update_user(db: Session, auth: AuthContext, user_id: int, body: UserUpdateRequest) -> UserOut:
        user = db.get(User, user_id)
        if user is None:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")
        if user.id == auth.user_id and body.is_active is False:
            raise AppError(400, "CANNOT_DISABLE_SELF", "不能停用当前登录账号")
        if body.email is not None and str(body.email) != user.email:
            dup = db.scalar(select(User.id).where(User.email == str(body.email), User.id != user_id))
            if dup is not None:
                raise AppError(409, "EMAIL_CONFLICT", "邮箱已被其他用户使用")
            user.email = str(body.email)
        if body.full_name is not None:
            user.full_name = body.full_name.strip()
        if body.is_active is not None:
            user.is_active = body.is_active
            if not body.is_active:
                user.token_version += 1
        if body.is_admin is not None:
            user.is_admin = body.is_admin

        record_audit(
            db,
            action="user.update",
            resource_type="user",
            resource_id=user.id,
            summary=f"更新用户：{user.username}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
        )
        db.commit()
        db.refresh(user)
        return UserOut.model_validate(user)

    @staticmethod
    def reset_password(db: Session, auth: AuthContext, user_id: int, new_password: str) -> None:
        user = db.get(User, user_id)
        if user is None:
            raise AppError(404, "USER_NOT_FOUND", "用户不存在")
        user.password_hash = hash_password(new_password)
        user.token_version += 1
        user.failed_login_attempts = 0
        user.locked_until = None
        record_audit(
            db,
            action="user.reset_password",
            resource_type="user",
            resource_id=user.id,
            summary=f"管理员重置用户密码：{user.username}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
        )
        db.commit()


class OrganizationService:
    """组织与组织成员管理服务（一级多租户边界）。"""

    @staticmethod
    def list_organizations(
        db: Session, auth: AuthContext, *, page: int, page_size: int, keyword: str | None = None
    ) -> PaginatedResponse[OrganizationOut]:
        stmt = select(Organization).where(Organization.deleted_at.is_(None))
        if not auth.is_admin:
            org_ids_subq = select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == auth.user_id
            )
            stmt = stmt.where(Organization.id.in_(org_ids_subq))
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(Organization.name.ilike(pattern), Organization.slug.ilike(pattern)))

        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        orgs = db.scalars(
            stmt.order_by(Organization.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()

        role_map: dict[int, str] = {}
        if orgs and not auth.is_admin:
            rows = db.execute(
                select(OrganizationMember.organization_id, OrganizationMember.role).where(
                    OrganizationMember.user_id == auth.user_id,
                    OrganizationMember.organization_id.in_([o.id for o in orgs]),
                )
            ).all()
            role_map = {r[0]: r[1] for r in rows}

        items = [
            OrganizationOut(
                id=o.id,
                name=o.name,
                slug=o.slug,
                description=o.description,
                my_role="owner" if auth.is_admin else role_map.get(o.id),
                created_at=o.created_at,
                updated_at=o.updated_at,
            )
            for o in orgs
        ]
        return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)

    @staticmethod
    def create_organization(
        db: Session, auth: AuthContext, body: OrganizationCreateRequest
    ) -> OrganizationOut:
        dup = db.scalar(select(Organization.id).where(Organization.slug == body.slug))
        if dup is not None:
            raise AppError(409, "ORG_SLUG_EXISTS", "组织标识（slug）已存在")
        org = Organization(
            name=body.name.strip(),
            slug=body.slug.strip().lower(),
            description=body.description.strip(),
            created_by=auth.user_id,
        )
        db.add(org)
        db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=auth.user_id, role="owner"))
        record_audit(
            db,
            action="organization.create",
            resource_type="organization",
            resource_id=org.id,
            summary=f"创建组织：{org.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org.id,
        )
        db.commit()
        db.refresh(org)
        return OrganizationOut(
            id=org.id,
            name=org.name,
            slug=org.slug,
            description=org.description,
            my_role="owner",
            created_at=org.created_at,
            updated_at=org.updated_at,
        )

    @staticmethod
    def get_organization(db: Session, auth: AuthContext, organization_id: int) -> OrganizationOut:
        role = require_org_role(db, auth, organization_id, min_role="member")
        org = db.get(Organization, organization_id)
        assert org is not None
        return OrganizationOut(
            id=org.id,
            name=org.name,
            slug=org.slug,
            description=org.description,
            my_role=role,
            created_at=org.created_at,
            updated_at=org.updated_at,
        )

    @staticmethod
    def update_organization(
        db: Session, auth: AuthContext, organization_id: int, body: OrganizationUpdateRequest
    ) -> OrganizationOut:
        role = require_org_role(db, auth, organization_id, min_role="admin")
        org = db.get(Organization, organization_id)
        assert org is not None
        if body.name is not None:
            org.name = body.name.strip()
        if body.description is not None:
            org.description = body.description.strip()
        record_audit(
            db,
            action="organization.update",
            resource_type="organization",
            resource_id=org.id,
            summary=f"更新组织：{org.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org.id,
        )
        db.commit()
        db.refresh(org)
        return OrganizationOut(
            id=org.id,
            name=org.name,
            slug=org.slug,
            description=org.description,
            my_role=role,
            created_at=org.created_at,
            updated_at=org.updated_at,
        )

    @staticmethod
    def delete_organization(db: Session, auth: AuthContext, organization_id: int) -> None:
        require_org_role(db, auth, organization_id, min_role="owner")
        org = db.get(Organization, organization_id)
        assert org is not None
        org.deleted_at = datetime.now(UTC)
        record_audit(
            db,
            action="organization.delete",
            resource_type="organization",
            resource_id=org.id,
            summary=f"归档删除组织：{org.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org.id,
        )
        db.commit()

    @staticmethod
    def list_members(db: Session, auth: AuthContext, organization_id: int) -> list[OrgMemberOut]:
        require_org_role(db, auth, organization_id, min_role="member")
        rows = db.execute(
            select(OrganizationMember, User)
            .join(User, User.id == OrganizationMember.user_id)
            .where(OrganizationMember.organization_id == organization_id)
            .order_by(OrganizationMember.id.asc())
        ).all()
        return [
            OrgMemberOut(
                id=m.id,
                organization_id=m.organization_id,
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
        db: Session, auth: AuthContext, organization_id: int, body: OrgMemberAddRequest
    ) -> OrgMemberOut:
        require_org_role(db, auth, organization_id, min_role="admin")
        target = db.get(User, body.user_id)
        if target is None or not target.is_active:
            raise AppError(404, "USER_NOT_FOUND", "目标用户不存在或已停用")
        exists = db.scalar(
            select(OrganizationMember.id).where(
                OrganizationMember.organization_id == organization_id,
                OrganizationMember.user_id == body.user_id,
            )
        )
        if exists is not None:
            raise AppError(409, "MEMBER_EXISTS", "该用户已是组织成员")
        member = OrganizationMember(organization_id=organization_id, user_id=body.user_id, role=body.role)
        db.add(member)
        db.flush()
        record_audit(
            db,
            action="organization.member.add",
            resource_type="organization_member",
            resource_id=member.id,
            summary=f"添加组织成员：{target.username}（{body.role}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=organization_id,
        )
        db.commit()
        db.refresh(member)
        return OrgMemberOut(
            id=member.id,
            organization_id=member.organization_id,
            user_id=target.id,
            username=target.username,
            email=target.email,
            full_name=target.full_name,
            role=member.role,
            created_at=member.created_at,
        )

    @staticmethod
    def update_member(
        db: Session, auth: AuthContext, organization_id: int, user_id: int, body: OrgMemberUpdateRequest
    ) -> OrgMemberOut:
        require_org_role(db, auth, organization_id, min_role="admin")
        member = db.scalar(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == organization_id,
                OrganizationMember.user_id == user_id,
            )
        )
        if member is None:
            raise AppError(404, "MEMBER_NOT_FOUND", "组织成员不存在")
        member.role = body.role
        target = db.get(User, user_id)
        assert target is not None
        record_audit(
            db,
            action="organization.member.update",
            resource_type="organization_member",
            resource_id=member.id,
            summary=f"变更组织成员角色：{target.username} -> {body.role}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=organization_id,
        )
        db.commit()
        db.refresh(member)
        return OrgMemberOut(
            id=member.id,
            organization_id=member.organization_id,
            user_id=target.id,
            username=target.username,
            email=target.email,
            full_name=target.full_name,
            role=member.role,
            created_at=member.created_at,
        )

    @staticmethod
    def remove_member(db: Session, auth: AuthContext, organization_id: int, user_id: int) -> None:
        require_org_role(db, auth, organization_id, min_role="admin")
        member = db.scalar(
            select(OrganizationMember).where(
                OrganizationMember.organization_id == organization_id,
                OrganizationMember.user_id == user_id,
            )
        )
        if member is None:
            raise AppError(404, "MEMBER_NOT_FOUND", "组织成员不存在")
        if member.role == "owner":
            owner_count = db.scalar(
                select(func.count()).where(
                    OrganizationMember.organization_id == organization_id,
                    OrganizationMember.role == "owner",
                )
            ) or 0
            if owner_count <= 1:
                raise AppError(400, "LAST_OWNER", "不能移除组织最后一个负责人")
        db.delete(member)
        record_audit(
            db,
            action="organization.member.remove",
            resource_type="organization_member",
            resource_id=user_id,
            summary=f"移除组织成员 user_id={user_id}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=organization_id,
        )
        db.commit()


class ApiTokenService:
    """个人 API Token 管理服务。"""

    @staticmethod
    def list_tokens(db: Session, auth: AuthContext) -> list[ApiTokenOut]:
        rows = db.scalars(
            select(ApiToken).where(ApiToken.user_id == auth.user_id).order_by(ApiToken.id.desc())
        ).all()
        return [ApiTokenOut.model_validate(t) for t in rows]

    @staticmethod
    def create_token(db: Session, auth: AuthContext, body: ApiTokenCreateRequest) -> ApiTokenCreateResponse:
        raw, prefix, digest = generate_api_token()
        expires_at = datetime.now(UTC) + timedelta(days=body.expires_days) if body.expires_days else None
        token = ApiToken(
            user_id=auth.user_id,
            name=body.name.strip(),
            token_prefix=prefix,
            token_hash=digest,
            expires_at=expires_at,
        )
        db.add(token)
        db.flush()
        record_audit(
            db,
            action="api_token.create",
            resource_type="api_token",
            resource_id=token.id,
            summary=f"创建 API 令牌：{token.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
        )
        db.commit()
        db.refresh(token)
        return ApiTokenCreateResponse(
            **ApiTokenOut.model_validate(token).model_dump(),
            plain_token=raw,
        )

    @staticmethod
    def revoke_token(db: Session, auth: AuthContext, token_id: int) -> None:
        token = db.get(ApiToken, token_id)
        if token is None or token.user_id != auth.user_id:
            raise AppError(404, "TOKEN_NOT_FOUND", "API 令牌不存在")
        token.revoked_at = datetime.now(UTC)
        record_audit(
            db,
            action="api_token.revoke",
            resource_type="api_token",
            resource_id=token.id,
            summary=f"吊销 API 令牌：{token.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
        )
        db.commit()


class AuditService:
    """操作审计查询与工作台概览服务。"""

    @staticmethod
    def list_audits(
        db: Session,
        auth: AuthContext,
        *,
        page: int,
        page_size: int,
        organization_id: int | None = None,
        action: str | None = None,
        keyword: str | None = None,
    ) -> PaginatedResponse[AuditLogOut]:
        stmt = select(AuditLog)
        if not auth.is_admin:
            my_org_ids = select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == auth.user_id
            )
            stmt = stmt.where(
                or_(
                    AuditLog.actor_user_id == auth.user_id,
                    AuditLog.organization_id.in_(my_org_ids),
                )
            )
        if organization_id is not None:
            require_org_role(db, auth, organization_id, min_role="member")
            stmt = stmt.where(AuditLog.organization_id == organization_id)
        if action:
            stmt = stmt.where(AuditLog.action == action.strip())
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(
                or_(AuditLog.summary.ilike(pattern), AuditLog.actor_username.ilike(pattern))
            )

        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(
            stmt.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size)
        ).all()
        return PaginatedResponse(
            items=[AuditLogOut.model_validate(r) for r in rows],
            total=total,
            page=page,
            page_size=page_size,
        )

    @staticmethod
    def get_overview(db: Session, auth: AuthContext) -> DashboardOverviewOut:
        from app.modules.projects.models import Project, ProjectMember

        if auth.is_admin:
            org_count = db.scalar(
                select(func.count()).select_from(Organization).where(Organization.deleted_at.is_(None))
            ) or 0
            project_count = db.scalar(
                select(func.count()).select_from(Project).where(Project.deleted_at.is_(None))
            ) or 0
            active_users = db.scalar(
                select(func.count()).select_from(User).where(User.is_active.is_(True))
            ) or 0
        else:
            my_org_ids = select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == auth.user_id
            )
            org_count = db.scalar(
                select(func.count())
                .select_from(Organization)
                .where(Organization.deleted_at.is_(None), Organization.id.in_(my_org_ids))
            ) or 0
            admin_org_ids = select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == auth.user_id,
                OrganizationMember.role.in_(["owner", "admin"]),
            )
            member_proj_ids = select(ProjectMember.project_id).where(
                ProjectMember.user_id == auth.user_id
            )
            project_count = db.scalar(
                select(func.count())
                .select_from(Project)
                .where(
                    Project.deleted_at.is_(None),
                    Project.organization_id.in_(my_org_ids),
                    or_(Project.organization_id.in_(admin_org_ids), Project.id.in_(member_proj_ids)),
                )
            ) or 0
            active_users = None

        recent = AuditService.list_audits(db, auth, page=1, page_size=10).items
        return DashboardOverviewOut(
            organization_count=org_count,
            project_count=project_count,
            active_user_count=active_users,
            recent_audits=recent,
        )
