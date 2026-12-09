"""数据工厂资产绑定服务（模板/数据池与测试用例/业务场景双向绑定与查询）。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.data_factory.models import DataAssetBinding, DataPool, DataTemplate
from app.modules.data_factory.schemas import DataAssetBindingCreate, DataAssetBindingOut
from app.modules.system.service import record_audit
from app.modules.test_management.models import BusinessScenario, TestCase


def _resolve_asset_names(
    db: Session, project_id: int, rows: list[DataAssetBinding]
) -> tuple[dict[tuple[str, int], str], dict[tuple[str, int], str]]:
    tpl_ids = {r.asset_id for r in rows if r.asset_kind == "template"}
    pool_ids = {r.asset_id for r in rows if r.asset_kind == "pool"}
    case_ids = {r.target_id for r in rows if r.target_type == "test_case"}
    scen_ids = {r.target_id for r in rows if r.target_type == "business_scenario"}

    asset_names: dict[tuple[str, int], str] = {}
    if tpl_ids:
        for tid, name in db.execute(
            select(DataTemplate.id, DataTemplate.name).where(DataTemplate.project_id == project_id, DataTemplate.id.in_(tpl_ids))
        ).all():
            asset_names[("template", int(tid))] = str(name)
    if pool_ids:
        for pid, name in db.execute(
            select(DataPool.id, DataPool.name).where(DataPool.project_id == project_id, DataPool.id.in_(pool_ids))
        ).all():
            asset_names[("pool", int(pid))] = str(name)

    target_titles: dict[tuple[str, int], str] = {}
    if case_ids:
        for cid, title in db.execute(
            select(TestCase.id, TestCase.title).where(
                TestCase.project_id == project_id, TestCase.id.in_(case_ids), TestCase.deleted_at.is_(None)
            )
        ).all():
            target_titles[("test_case", int(cid))] = str(title)
    if scen_ids:
        for sid, name in db.execute(
            select(BusinessScenario.id, BusinessScenario.name).where(
                BusinessScenario.project_id == project_id,
                BusinessScenario.id.in_(scen_ids),
                BusinessScenario.deleted_at.is_(None),
            )
        ).all():
            target_titles[("business_scenario", int(sid))] = str(name)
    return asset_names, target_titles


def _validate_asset_and_target(db: Session, project_id: int, body: DataAssetBindingCreate) -> tuple[str, str]:
    if body.asset_kind == "template":
        asset = db.scalar(select(DataTemplate).where(DataTemplate.id == body.asset_id, DataTemplate.project_id == project_id))
        if asset is None:
            raise AppError(404, "TEMPLATE_NOT_FOUND", "数据模板不存在或不属于当前项目")
        asset_name = asset.name
    else:
        pool = db.scalar(select(DataPool).where(DataPool.id == body.asset_id, DataPool.project_id == project_id))
        if pool is None:
            raise AppError(404, "POOL_NOT_FOUND", "数据池不存在或不属于当前项目")
        asset_name = pool.name

    if body.target_type == "test_case":
        target = db.scalar(
            select(TestCase).where(
                TestCase.id == body.target_id, TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
            )
        )
        if target is None:
            raise AppError(404, "TEST_CASE_NOT_FOUND", "测试用例不存在或不属于当前项目")
        target_title = target.title
    else:
        scen = db.scalar(
            select(BusinessScenario).where(
                BusinessScenario.id == body.target_id,
                BusinessScenario.project_id == project_id,
                BusinessScenario.deleted_at.is_(None),
            )
        )
        if scen is None:
            raise AppError(404, "SCENARIO_NOT_FOUND", "业务场景不存在或不属于当前项目")
        target_title = scen.name
    return asset_name, target_title


def list_bindings(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    asset_kind: str | None = None,
    asset_id: int | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
) -> list[DataAssetBindingOut]:
    require_project_role(db, auth, project_id, min_role="viewer")
    stmt = select(DataAssetBinding).where(DataAssetBinding.project_id == project_id)
    if asset_kind:
        stmt = stmt.where(DataAssetBinding.asset_kind == asset_kind)
    if asset_id is not None:
        stmt = stmt.where(DataAssetBinding.asset_id == asset_id)
    if target_type:
        stmt = stmt.where(DataAssetBinding.target_type == target_type)
    if target_id is not None:
        stmt = stmt.where(DataAssetBinding.target_id == target_id)
    rows = list(db.scalars(stmt.order_by(DataAssetBinding.id.desc())).all())
    asset_names, target_titles = _resolve_asset_names(db, project_id, rows)
    return [
        DataAssetBindingOut(
            id=r.id,
            project_id=r.project_id,
            asset_kind=r.asset_kind,
            asset_id=r.asset_id,
            asset_name=asset_names.get((r.asset_kind, r.asset_id), "（资产已不存在）"),
            target_type=r.target_type,
            target_id=r.target_id,
            target_title=target_titles.get((r.target_type, r.target_id), "（目标已不存在）"),
            param_alias=r.param_alias,
            note=r.note,
            created_at=r.created_at,
        )
        for r in rows
    ]


def create_binding(
    db: Session, auth: AuthContext, project_id: int, body: DataAssetBindingCreate
) -> DataAssetBindingOut:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    asset_name, target_title = _validate_asset_and_target(db, project_id, body)
    dup = db.scalar(
        select(DataAssetBinding.id).where(
            DataAssetBinding.project_id == project_id,
            DataAssetBinding.asset_kind == body.asset_kind,
            DataAssetBinding.asset_id == body.asset_id,
            DataAssetBinding.target_type == body.target_type,
            DataAssetBinding.target_id == body.target_id,
        )
    )
    if dup is not None:
        raise AppError(409, "DATA_BINDING_EXISTS", "该数据资产与目标用例/场景已完成绑定")
    row = DataAssetBinding(
        project_id=project_id,
        asset_kind=body.asset_kind,
        asset_id=body.asset_id,
        target_type=body.target_type,
        target_id=body.target_id,
        param_alias=body.param_alias.strip(),
        note=body.note.strip(),
        created_by=auth.user_id,
    )
    db.add(row)
    db.flush()
    record_audit(
        db,
        action="data_factory.binding.create",
        resource_type="data_asset_binding",
        resource_id=row.id,
        summary=f"绑定数据资产 {body.asset_kind}#{body.asset_id} -> {body.target_type}#{body.target_id}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    db.refresh(row)
    return DataAssetBindingOut(
        id=row.id,
        project_id=row.project_id,
        asset_kind=row.asset_kind,
        asset_id=row.asset_id,
        asset_name=asset_name,
        target_type=row.target_type,
        target_id=row.target_id,
        target_title=target_title,
        param_alias=row.param_alias,
        note=row.note,
        created_at=row.created_at,
    )


def delete_binding(db: Session, auth: AuthContext, project_id: int, binding_id: int) -> None:
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    row = db.scalar(
        select(DataAssetBinding).where(
            DataAssetBinding.id == binding_id, DataAssetBinding.project_id == project_id
        )
    )
    if row is None:
        raise AppError(404, "DATA_BINDING_NOT_FOUND", "数据资产绑定不存在")
    record_audit(
        db,
        action="data_factory.binding.delete",
        resource_type="data_asset_binding",
        resource_id=row.id,
        summary=f"解绑数据资产 {row.asset_kind}#{row.asset_id} -> {row.target_type}#{row.target_id}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.delete(row)
    db.commit()
