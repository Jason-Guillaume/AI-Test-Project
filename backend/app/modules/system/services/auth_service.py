"""用户认证、登录失败锁定、登出令牌吊销与改密全端失效服务。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.auth_deps import AuthContext
from app.core.config import settings
from app.core.errors import AppError
from app.core.security import create_access_token, hash_password, verify_password
from app.modules.system.models import RevokedToken, User
from app.modules.system.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    RegisterRequest,
    TokenResponse,
    UserOut,
)
from app.modules.system.services.audit_service import record_audit


class AuthService:
    """认证、锁定、登出吊销与改密服务。"""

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
        """吊销当前 JWT，使其立即在服务端失效。"""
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
        user.token_version += 1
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
