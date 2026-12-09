"""可复用 Web UI 步骤资产 CRUD、服务端分页搜索、乐观锁编辑、复制与归档服务。"""
from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.modules.system.service import record_audit
from app.modules.web_testing.browser_runtime import ALLOWED_WEB_ACTIONS
from app.modules.web_testing.models import WebAuthProfile, WebPageObject, WebUiAsset
from app.modules.web_testing.schemas import WebUiAssetCreate, WebUiAssetOut, WebUiAssetUpdate


def _escape_like(keyword: str) -> str:
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _validate_asset_refs(
    db: Session,
    project_id: int,
    *,
    steps_json: list[dict[str, Any]] | None,
    page_object_ids: list[int] | None,
    auth_profile_id: int | None,
) -> list[int]:
    if steps_json is not None:
        for idx, step in enumerate(steps_json):
            if not isinstance(step, dict):
                raise AppError(422, "INVALID_WEB_STEP", f"第 {idx + 1} 步格式必须为对象")
            action = step.get("action")
            if action not in ALLOWED_WEB_ACTIONS:
                raise AppError(400, "UNSUPPORTED_WEB_ACTION", f"不允许的 Web 动作：{action}")
    clean_po_ids: list[int] = []
    if page_object_ids:
        clean_po_ids = list(dict.fromkeys(int(pid) for pid in page_object_ids))
        found = set(
            db.scalars(
                select(WebPageObject.id).where(WebPageObject.project_id == project_id, WebPageObject.id.in_(clean_po_ids))
            ).all()
        )
        if len(found) != len(clean_po_ids):
            raise AppError(404, "WEB_PAGE_NOT_FOUND", "引用的页面对象不存在或不属于当前项目")
    if auth_profile_id is not None:
        exists = db.scalar(
            select(WebAuthProfile.id).where(
                WebAuthProfile.id == auth_profile_id, WebAuthProfile.project_id == project_id
            )
        )
        if exists is None:
            raise AppError(404, "AUTH_PROFILE_NOT_FOUND", "关联的 Web 登录态配置不存在")
    return clean_po_ids


def load_web_asset(db: Session, project_id: int, asset_id: int, *, lock: bool = False) -> WebUiAsset:
    """加载同项目 Web UI 步骤资产（可选行锁），不存在或跨项目统一返回 404。"""
    stmt = select(WebUiAsset).where(WebUiAsset.id == asset_id, WebUiAsset.project_id == project_id)
    asset = db.scalar(stmt.with_for_update() if lock else stmt)
    if asset is None:
        raise AppError(404, "WEB_ASSET_NOT_FOUND", "Web UI 步骤资产不存在")
    return asset


def list_web_assets(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    page: int = 1,
    page_size: int = 20,
    keyword: str | None = None,
    include_archived: bool = False,
    is_archived: bool | None = None,
) -> PaginatedResponse[WebUiAssetOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(WebUiAsset).where(WebUiAsset.project_id == project_id)
    if is_archived is not None:
        stmt = stmt.where(WebUiAsset.is_archived.is_(is_archived))
    elif not include_archived:
        stmt = stmt.where(WebUiAsset.is_archived.is_(False))
    if keyword and keyword.strip():
        pattern = _escape_like(keyword.strip())
        stmt = stmt.where(
            or_(
                WebUiAsset.name.ilike(pattern, escape="\\"),
                WebUiAsset.description.ilike(pattern, escape="\\"),
            )
        )
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    rows = db.scalars(
        stmt.order_by(WebUiAsset.updated_at.desc(), WebUiAsset.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return PaginatedResponse(
        items=[WebUiAssetOut.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def get_web_asset(db: Session, auth: AuthContext, project_id: int, asset_id: int) -> WebUiAsset:
    require_project_role(db, auth, project_id, min_role="viewer")
    return load_web_asset(db, project_id, asset_id)


def create_web_asset(db: Session, auth: AuthContext, project_id: int, body: WebUiAssetCreate) -> WebUiAsset:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    clean_name = body.name.strip()
    dup = db.scalar(select(WebUiAsset.id).where(WebUiAsset.project_id == project_id, WebUiAsset.name == clean_name))
    if dup is not None:
        raise AppError(409, "WEB_ASSET_NAME_EXISTS", f"Web UI 资产名称「{clean_name}」已存在")
    po_ids = _validate_asset_refs(
        db, project_id, steps_json=body.steps_json, page_object_ids=body.page_object_ids, auth_profile_id=body.auth_profile_id
    )
    asset = WebUiAsset(
        project_id=project_id,
        name=clean_name,
        description=body.description.strip(),
        start_url=body.start_url.strip(),
        steps_json=copy.deepcopy(body.steps_json),
        page_object_ids=po_ids,
        auth_profile_id=body.auth_profile_id,
        version=1,
        is_archived=False,
        created_by=auth.user_id,
    )
    db.add(asset)
    db.flush()
    record_audit(
        db,
        action="web_ui_asset.create",
        resource_type="web_ui_asset",
        resource_id=asset.id,
        summary=f"创建 Web UI 步骤资产：{asset.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(asset)
    return asset


def update_web_asset(
    db: Session, auth: AuthContext, project_id: int, asset_id: int, body: WebUiAssetUpdate
) -> WebUiAsset:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    asset = load_web_asset(db, project_id, asset_id, lock=True)
    if asset.is_archived:
        raise AppError(409, "WEB_ASSET_ARCHIVED", "已归档 Web UI 资产不可直接编辑，请先恢复")
    expected_ver = body.expected_version if body.expected_version is not None else body.version
    if expected_ver is not None and asset.version != expected_ver:
        raise AppError(409, "WEB_ASSET_VERSION_CONFLICT", f"Web UI 资产已被他人更新至 v{asset.version}，请刷新后重试")
    updates = body.model_dump(exclude_unset=True)
    updates.pop("expected_version", None)
    updates.pop("version", None)
    if "name" in updates and updates["name"] is not None:
        clean_name = updates["name"].strip()
        dup = db.scalar(
            select(WebUiAsset.id).where(
                WebUiAsset.project_id == project_id, WebUiAsset.name == clean_name, WebUiAsset.id != asset.id
            )
        )
        if dup is not None:
            raise AppError(409, "WEB_ASSET_NAME_EXISTS", f"Web UI 资产名称「{clean_name}」已存在")
        updates["name"] = clean_name
    po_ids = _validate_asset_refs(
        db,
        project_id,
        steps_json=updates.get("steps_json"),
        page_object_ids=updates.get("page_object_ids"),
        auth_profile_id=updates.get("auth_profile_id"),
    )
    if "page_object_ids" in updates:
        updates["page_object_ids"] = po_ids
    for field_name, val in updates.items():
        if field_name in {"description", "start_url"} and isinstance(val, str):
            val = val.strip()
        setattr(asset, field_name, val)
    asset.version = (asset.version or 1) + 1
    record_audit(
        db,
        action="web_ui_asset.update",
        resource_type="web_ui_asset",
        resource_id=asset.id,
        summary=f"更新 Web UI 步骤资产：{asset.name} (v{asset.version})",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(asset)
    return asset


def clone_web_asset(
    db: Session, auth: AuthContext, project_id: int, asset_id: int, new_name: str | None = None
) -> WebUiAsset:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    src = load_web_asset(db, project_id, asset_id)
    if new_name is not None:
        candidate = new_name.strip()
        dup = db.scalar(select(WebUiAsset.id).where(WebUiAsset.project_id == project_id, WebUiAsset.name == candidate))
        if dup is not None:
            raise AppError(409, "WEB_ASSET_NAME_EXISTS", f"Web UI 资产名称「{candidate}」已存在")
    else:
        existing_names = set(db.scalars(select(WebUiAsset.name).where(WebUiAsset.project_id == project_id)).all())
        candidate = f"{src.name} 副本"[:160]
        idx = 2
        while candidate in existing_names:
            candidate = f"{src.name[:140]} 副本 ({idx})"
            idx += 1
    cloned = WebUiAsset(
        project_id=project_id,
        name=candidate,
        description=src.description,
        start_url=src.start_url,
        steps_json=copy.deepcopy(src.steps_json or []),
        page_object_ids=list(src.page_object_ids or []),
        auth_profile_id=src.auth_profile_id,
        version=1,
        is_archived=False,
        created_by=auth.user_id,
    )
    db.add(cloned)
    db.flush()
    record_audit(
        db,
        action="web_ui_asset.clone",
        resource_type="web_ui_asset",
        resource_id=cloned.id,
        summary=f"复制 Web UI 步骤资产：{src.name} -> {cloned.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(cloned)
    return cloned


def set_web_asset_archive_state(
    db: Session, auth: AuthContext, project_id: int, asset_id: int, *, archive: bool
) -> WebUiAsset:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    asset = load_web_asset(db, project_id, asset_id, lock=True)
    if archive and asset.is_archived:
        raise AppError(409, "WEB_ASSET_ALREADY_ARCHIVED", "Web UI 资产已归档")
    if not archive and not asset.is_archived:
        raise AppError(409, "WEB_ASSET_NOT_ARCHIVED", "Web UI 资产未处于归档状态")
    asset.is_archived = archive
    asset.archived_at = datetime.now(UTC) if archive else None
    asset.version = (asset.version or 1) + 1
    record_audit(
        db,
        action="web_ui_asset.archive" if archive else "web_ui_asset.restore",
        resource_type="web_ui_asset",
        resource_id=asset.id,
        summary=f"{'归档' if archive else '恢复'} Web UI 步骤资产：{asset.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(asset)
    return asset
