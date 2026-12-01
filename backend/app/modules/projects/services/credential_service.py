"""项目加密凭据管理服务（严禁在响应与审计中泄露明文）。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_secret, mask_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.projects.models import Credential
from app.modules.projects.schemas import (
    CredentialCreateRequest,
    CredentialOut,
    CredentialUpdateRequest,
)
from app.modules.system.service import record_audit


class CredentialService:
    """项目加密凭据管理服务。"""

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
