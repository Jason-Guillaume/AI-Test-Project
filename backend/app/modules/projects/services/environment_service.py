"""项目测试环境管理服务。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.projects.models import Environment
from app.modules.projects.schemas import (
    EnvironmentCreateRequest,
    EnvironmentOut,
    EnvironmentUpdateRequest,
)
from app.modules.system.service import record_audit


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
