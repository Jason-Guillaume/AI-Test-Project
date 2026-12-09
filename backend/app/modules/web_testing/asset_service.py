"""Web UI 资产管理：页面对象、加密登录态、授权目标白名单与变量/公共操作解析。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data
from app.modules.projects.models import AuthorizedTarget, Environment
from app.modules.system.service import record_audit
from app.modules.test_management.models import BusinessScenario, TestCase
from app.modules.web_testing.browser_runtime import ALLOWED_WEB_ACTIONS
from app.modules.web_testing.models import WebAuthProfile, WebPageObject, WebUiAsset
from app.modules.web_testing.schemas import WebPageObjectUpdate


def list_authorized_endpoints(db: Session, project_id: int) -> set[tuple[str, str, int]]:
    rows = db.scalars(select(AuthorizedTarget).where(AuthorizedTarget.project_id == project_id)).all()
    return {(r.scheme.lower(), r.host.lower(), int(r.port)) for r in rows}


def check_web_target_authorized(db: Session, project_id: int, url: str) -> set[tuple[str, str, int]]:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    endpoints = list_authorized_endpoints(db, project_id)
    if (scheme, host, port) not in endpoints:
        raise AppError(403, "TARGET_NOT_AUTHORIZED", f"Web 目标 {scheme}://{host}:{port} 未在项目授权目标白名单中")
    return endpoints


def mask_storage_state(storage_state: dict[str, Any]) -> str:
    cookies = storage_state.get("cookies") if isinstance(storage_state.get("cookies"), list) else []
    origins = storage_state.get("origins") if isinstance(storage_state.get("origins"), list) else []
    ls_count = sum(len(o.get("localStorage", [])) for o in origins if isinstance(o, dict))
    return f"cookies={len(cookies)}, origins={len(origins)}, localStorage={ls_count}"


def build_variables(
    db: Session,
    project_id: int,
    environment_id: int | None,
    test_data: dict[str, Any],
) -> tuple[str, dict[str, str], dict[str, Any]]:
    base_url = ""
    env_headers: dict[str, str] = {}
    variables: dict[str, Any] = {}
    if environment_id:
        env = db.scalar(select(Environment).where(Environment.id == environment_id, Environment.project_id == project_id))
        if env is None:
            raise AppError(404, "ENVIRONMENT_NOT_FOUND", "指定测试环境不存在")
        base_url = env.base_url or ""
        env_headers.update(env.headers or {})
        for k, v in (env.variables or {}).items():
            variables[k] = v
            variables[f"env.{k}"] = v
    for k, v in (test_data or {}).items():
        variables[k] = v
        variables[f"data.{k}"] = v
    return base_url, env_headers, variables


def expand_common_actions(
    db: Session,
    project_id: int,
    steps: list[dict[str, Any]],
    *,
    depth: int = 0,
) -> list[dict[str, Any]]:
    """展开步骤中的公共操作引用（call_action -> test_management.BusinessScenario），防止循环引用。"""
    if depth > 3:
        raise AppError(400, "COMMON_ACTION_DEPTH_EXCEEDED", "公共操作嵌套深度超过上限（3 层）")
    expanded: list[dict[str, Any]] = []
    for st in steps:
        action = st.get("action")
        if action not in ALLOWED_WEB_ACTIONS:
            raise AppError(400, "UNSUPPORTED_WEB_ACTION", f"不允许的 Web 动作：{action}")
        if action == "call_action":
            scenario_id = st.get("scenario_id")
            if not scenario_id:
                raise AppError(400, "MISSING_SCENARIO_ID", "call_action 步骤必须指定 scenario_id")
            scenario = db.scalar(
                select(BusinessScenario).where(
                    BusinessScenario.id == int(scenario_id),
                    BusinessScenario.project_id == project_id,
                )
            )
            if scenario is None:
                raise AppError(404, "COMMON_ACTION_NOT_FOUND", f"公共操作场景 #{scenario_id} 不存在")
            sub_steps = scenario.steps if isinstance(scenario.steps, list) else []
            expanded.extend(expand_common_actions(db, project_id, sub_steps, depth=depth + 1))
        else:
            expanded.append(st)
    return expanded


def load_auth_storage_state(db: Session, project_id: int, auth_profile_id: int | None) -> dict[str, Any] | None:
    if not auth_profile_id:
        return None
    prof = db.scalar(
        select(WebAuthProfile).where(WebAuthProfile.id == auth_profile_id, WebAuthProfile.project_id == project_id)
    )
    if prof is None:
        raise AppError(404, "AUTH_PROFILE_NOT_FOUND", "Web 登录态配置不存在")
    return json.loads(decrypt_secret(prof.encrypted_storage_state))


def upsert_auth_profile(
    db: Session,
    auth: AuthContext,
    org_id: int,
    project_id: int,
    *,
    name: str,
    storage_state: dict[str, Any],
) -> WebAuthProfile:
    clean_name = name.strip()
    prof = db.scalar(
        select(WebAuthProfile).where(WebAuthProfile.project_id == project_id, WebAuthProfile.name == clean_name)
    )
    raw = json.dumps(storage_state, ensure_ascii=False)
    encrypted = encrypt_secret(raw)
    summary = mask_storage_state(storage_state)
    if prof is None:
        prof = WebAuthProfile(
            project_id=project_id,
            name=clean_name,
            encrypted_storage_state=encrypted,
            masked_summary=summary,
        )
        db.add(prof)
        action_name = "web_auth_profile.create"
    else:
        prof.encrypted_storage_state = encrypted
        prof.masked_summary = summary
        action_name = "web_auth_profile.update"
    db.flush()
    record_audit(
        db,
        action=action_name,
        resource_type="web_auth_profile",
        resource_id=prof.id,
        summary=f"保存加密 Web 登录态：{prof.name}（{summary}）",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    return prof


def upsert_explored_page_object(
    db: Session,
    project_id: int,
    *,
    name: str,
    url_path: str,
    locators: dict[str, Any],
    page_title: str,
) -> int:
    clean_name = name.strip()
    existing_po = db.scalar(
        select(WebPageObject).where(WebPageObject.project_id == project_id, WebPageObject.name == clean_name)
    )
    if existing_po is None:
        po = WebPageObject(
            project_id=project_id,
            name=clean_name,
            url_path=url_path,
            locators=locators,
            description=f"探索生成页面对象：{page_title}",
        )
        db.add(po)
        db.flush()
        return po.id
    existing_po.locators = {**(existing_po.locators or {}), **locators}
    existing_po.url_path = url_path
    db.flush()
    return existing_po.id


def list_page_objects(db: Session, auth: AuthContext, project_id: int) -> list[WebPageObject]:
    require_project_role(db, auth, project_id, min_role="viewer")
    return list(
        db.scalars(
            select(WebPageObject).where(WebPageObject.project_id == project_id).order_by(WebPageObject.id.desc())
        ).all()
    )


def create_page_object(
    db: Session,
    auth: AuthContext,
    project_id: int,
    *,
    name: str,
    url_path: str,
    locators: dict[str, Any],
    description: str,
) -> WebPageObject:
    require_project_role(db, auth, project_id, min_role="tester")
    po = WebPageObject(
        project_id=project_id,
        name=name.strip(),
        url_path=url_path,
        locators=locators,
        description=description,
    )
    db.add(po)
    db.commit()
    db.refresh(po)
    return po


def update_page_object(
    db: Session,
    auth: AuthContext,
    project_id: int,
    page_id: int,
    body: WebPageObjectUpdate,
) -> WebPageObject:
    require_project_role(db, auth, project_id, min_role="tester")
    po = db.scalar(select(WebPageObject).where(WebPageObject.id == page_id, WebPageObject.project_id == project_id))
    if po is None:
        raise AppError(404, "WEB_PAGE_NOT_FOUND", "页面对象不存在")
    for field_name, val in body.model_dump(exclude_unset=True).items():
        setattr(po, field_name, val.strip() if field_name == "name" and isinstance(val, str) else val)
    db.commit()
    db.refresh(po)
    return po


def delete_page_object(db: Session, auth: AuthContext, project_id: int, page_id: int) -> None:
    require_project_role(db, auth, project_id, min_role="tester")
    po = db.scalar(select(WebPageObject).where(WebPageObject.id == page_id, WebPageObject.project_id == project_id))
    if po is None:
        raise AppError(404, "WEB_PAGE_NOT_FOUND", "页面对象不存在")
    db.delete(po)
    db.commit()


def list_auth_profiles(db: Session, auth: AuthContext, project_id: int) -> list[WebAuthProfile]:
    require_project_role(db, auth, project_id, min_role="viewer")
    return list(
        db.scalars(
            select(WebAuthProfile)
            .where(WebAuthProfile.project_id == project_id)
            .order_by(WebAuthProfile.id.desc())
        ).all()
    )


def create_auth_profile(
    db: Session, auth: AuthContext, project_id: int, *, name: str, storage_state: dict[str, Any]
) -> WebAuthProfile:
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    prof = upsert_auth_profile(db, auth, org_id, project_id, name=name, storage_state=storage_state)
    db.commit()
    db.refresh(prof)
    return prof


def delete_auth_profile(db: Session, auth: AuthContext, project_id: int, profile_id: int) -> None:
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    prof = db.scalar(
        select(WebAuthProfile).where(WebAuthProfile.id == profile_id, WebAuthProfile.project_id == project_id)
    )
    if prof is None:
        raise AppError(404, "AUTH_PROFILE_NOT_FOUND", "Web 登录态配置不存在")
    record_audit(
        db,
        action="web_auth_profile.delete",
        resource_type="web_auth_profile",
        resource_id=prof.id,
        summary=f"删除加密 Web 登录态：{prof.name}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.delete(prof)
    db.commit()


@dataclass
class ExecutionSource:
    """Web UI 执行输入上下文（兼容正式用例、可复用步骤资产与调试步骤）。"""

    run_title: str
    start_url: str
    raw_steps: list[dict[str, Any]]
    merged_data: dict[str, Any]
    auth_profile_id: int | None
    case_version: int | None
    asset_version: int | None


def sanitize_steps_snapshot(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """对运行快照中的敏感步骤值与凭据字段脱敏，防明文密码落库。"""
    sanitized: list[dict[str, Any]] = []
    for st in steps:
        row = dict(st)
        if row.get("sensitive"):
            row["value"] = "******"
        sanitized.append(redact_sensitive_data(row, strict_header_mode=True))
    return sanitized


def resolve_execution_source(
    db: Session,
    project_id: int,
    *,
    case_id: int | None,
    asset_id: int | None,
    name: str,
    start_url: str,
    steps: list[dict[str, Any]] | None,
    auth_profile_id: int | None,
    test_data: dict[str, Any] | None,
    allow_draft_debug: bool,
) -> ExecutionSource:
    merged_data = dict(test_data or {})
    raw_steps = list(steps or [])
    run_title = name.strip()
    eff_start_url = start_url
    eff_auth_id = auth_profile_id
    case_version: int | None = None
    asset_version: int | None = None
    if asset_id is not None:
        asset = db.scalar(select(WebUiAsset).where(WebUiAsset.id == asset_id, WebUiAsset.project_id == project_id))
        if asset is None:
            raise AppError(404, "WEB_ASSET_NOT_FOUND", "Web UI 步骤资产不存在")
        if asset.is_archived and not allow_draft_debug:
            raise AppError(409, "WEB_ASSET_ARCHIVED", "已归档 Web UI 资产禁止直接正式执行")
        run_title = run_title or asset.name
        asset_version = asset.version
        eff_start_url = eff_start_url or asset.start_url
        if eff_auth_id is None:
            eff_auth_id = asset.auth_profile_id
        if not raw_steps:
            raw_steps = list(asset.steps_json or [])
    if case_id is not None:
        case = db.scalar(
            select(TestCase).where(
                TestCase.id == case_id,
                TestCase.project_id == project_id,
                TestCase.deleted_at.is_(None),
            )
        )
        if case is None:
            raise AppError(404, "TEST_CASE_NOT_FOUND", "关联 Web 测试用例不存在")
        if case.case_type != "web":
            raise AppError(400, "INVALID_CASE_TYPE", "仅支持执行 case_type=web 的测试用例")
        if case.review_status != "approved" and not allow_draft_debug:
            raise AppError(403, "DRAFT_CASE_NOT_APPROVED", "草稿用例未经人工审核通过，禁止作为正式用例执行")
        run_title = run_title or case.title
        case_version = case.version
        merged_data = {**(case.test_data or {}), **merged_data}
        if not raw_steps:
            raw_steps = list(case.steps or [])
    return ExecutionSource(
        run_title=run_title or "Web UI 执行",
        start_url=eff_start_url,
        raw_steps=raw_steps,
        merged_data=merged_data,
        auth_profile_id=eff_auth_id,
        case_version=case_version,
        asset_version=asset_version,
    )
