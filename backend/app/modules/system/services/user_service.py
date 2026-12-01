"""平台用户管理服务（仅平台管理后台调用）。"""
from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.auth_deps import AuthContext
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.core.security import hash_password
from app.modules.system.models import User
from app.modules.system.schemas import UserCreateRequest, UserOut, UserUpdateRequest
from app.modules.system.services.audit_service import record_audit


class UserService:
    """平台用户管理服务。"""

    @staticmethod
    def list_users(
        db: Session,
        *,
        page: int,
        page_size: int,
        keyword: str | None = None,
        is_active: bool | None = None,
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
