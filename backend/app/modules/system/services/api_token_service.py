"""个人 API Token 签发、列表与吊销服务。"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.auth_deps import AuthContext
from app.core.errors import AppError
from app.core.security import generate_api_token
from app.modules.system.models import ApiToken
from app.modules.system.schemas import (
    ApiTokenCreateRequest,
    ApiTokenCreateResponse,
    ApiTokenOut,
)
from app.modules.system.services.audit_service import record_audit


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
