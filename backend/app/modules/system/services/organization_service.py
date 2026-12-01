"""组织与组织成员管理服务（一级多租户边界，支持软删除与回收站恢复）。"""
from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.auth_deps import AuthContext, require_org_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.core.soft_delete import active_only, restore_entity, soft_delete_entity
from app.modules.system.models import Organization, OrganizationMember, User
from app.modules.system.schemas import (
    OrganizationCreateRequest,
    OrganizationOut,
    OrganizationUpdateRequest,
    OrgMemberAddRequest,
    OrgMemberOut,
    OrgMemberUpdateRequest,
)
from app.modules.system.services.audit_service import record_audit


def _to_org_out(org: Organization, role: str | None) -> OrganizationOut:
    return OrganizationOut(
        id=org.id,
        name=org.name,
        slug=org.slug,
        description=org.description,
        my_role=role,
        created_at=org.created_at,
        updated_at=org.updated_at,
    )


def _to_member_out(member: OrganizationMember, user: User) -> OrgMemberOut:
    return OrgMemberOut(
        id=member.id,
        organization_id=member.organization_id,
        user_id=user.id,
        username=user.username,
        email=user.email,
        full_name=user.full_name,
        role=member.role,
        created_at=member.created_at,
    )


class OrganizationService:
    """组织与组织成员管理服务。"""

    @staticmethod
    def list_organizations(
        db: Session, auth: AuthContext, *, page: int, page_size: int, keyword: str | None = None
    ) -> PaginatedResponse[OrganizationOut]:
        stmt = active_only(select(Organization), Organization)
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

        items = [_to_org_out(o, "owner" if auth.is_admin else role_map.get(o.id)) for o in orgs]
        return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)

    @staticmethod
    def create_organization(
        db: Session, auth: AuthContext, body: OrganizationCreateRequest
    ) -> OrganizationOut:
        slug = body.slug.strip().lower()
        dup = db.scalar(select(Organization.id).where(Organization.slug == slug))
        if dup is not None:
            raise AppError(409, "ORG_SLUG_EXISTS", "组织标识（slug）已存在")
        org = Organization(
            name=body.name.strip(),
            slug=slug,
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
        return _to_org_out(org, "owner")

    @staticmethod
    def get_organization(db: Session, auth: AuthContext, organization_id: int) -> OrganizationOut:
        role = require_org_role(db, auth, organization_id, min_role="member")
        org = db.get(Organization, organization_id)
        assert org is not None
        return _to_org_out(org, role)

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
        return _to_org_out(org, role)

    @staticmethod
    def delete_organization(db: Session, auth: AuthContext, organization_id: int) -> None:
        require_org_role(db, auth, organization_id, min_role="owner")
        org = db.get(Organization, organization_id)
        assert org is not None
        soft_delete_entity(org)
        record_audit(
            db,
            action="organization.delete",
            resource_type="organization",
            resource_id=org.id,
            summary=f"软删除组织：{org.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org.id,
        )
        db.commit()

    @staticmethod
    def restore_organization(db: Session, auth: AuthContext, organization_id: int) -> OrganizationOut:
        """恢复已软删除的组织（仅平台管理员或原组织 owner 可操作）。"""
        org = db.get(Organization, organization_id)
        if org is None or org.deleted_at is None:
            raise AppError(404, "ORGANIZATION_NOT_FOUND", "回收站中未找到该组织")
        if not auth.is_admin:
            role = db.scalar(
                select(OrganizationMember.role).where(
                    OrganizationMember.organization_id == organization_id,
                    OrganizationMember.user_id == auth.user_id,
                )
            )
            if role != "owner":
                raise AppError(403, "FORBIDDEN", "仅平台管理员或组织负责人可恢复组织")
        restore_entity(org)
        record_audit(
            db,
            action="organization.restore",
            resource_type="organization",
            resource_id=org.id,
            summary=f"恢复组织：{org.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org.id,
        )
        db.commit()
        db.refresh(org)
        return _to_org_out(org, "owner")

    @staticmethod
    def list_members(db: Session, auth: AuthContext, organization_id: int) -> list[OrgMemberOut]:
        require_org_role(db, auth, organization_id, min_role="member")
        rows = db.execute(
            select(OrganizationMember, User)
            .join(User, User.id == OrganizationMember.user_id)
            .where(OrganizationMember.organization_id == organization_id)
            .order_by(OrganizationMember.id.asc())
        ).all()
        return [_to_member_out(m, u) for m, u in rows]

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
        return _to_member_out(member, target)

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
        return _to_member_out(member, target)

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
