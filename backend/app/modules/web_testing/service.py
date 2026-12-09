"""Web UI 自动化业务编排服务入口（向后兼容外观）。

实际职责拆分如下：
- asset_service.py：页面对象（WebPageObject）、加密登录态（WebAuthProfile）与白名单/变量解析；
- execution_service.py：步骤执行编排、证据持久化与取消控制；
- explore_service.py：受控页面探索草稿生成与人工审核。
"""
from __future__ import annotations

import copy
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import encrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.schemas import TestRunOut
from app.modules.system.service import record_audit
from app.modules.web_testing import (
    asset_service,
    execution_service,
    explore_service,
    step_asset_links,
    step_asset_service,
)
from app.modules.web_testing.asset_service import (
    build_variables as _build_variables,
)
from app.modules.web_testing.asset_service import (
    check_web_target_authorized as _check_web_target_authorized,
)
from app.modules.web_testing.asset_service import (
    expand_common_actions as _expand_common_actions,
)
from app.modules.web_testing.asset_service import (
    list_authorized_endpoints as _list_authorized_endpoints,
)
from app.modules.web_testing.asset_service import (
    mask_storage_state as _mask_storage_state,
)
from app.modules.web_testing.asset_service import (
    upsert_auth_profile as _upsert_auth_profile,
)
from app.modules.web_testing.browser_runtime import (
    MAX_WEB_CONCURRENCY,
    inspect_browser_availability,
    list_active_run_ids,
)
from app.modules.web_testing.models import WebAuthProfile, WebPageObject
from app.modules.web_testing.schemas import (
    WebAuthProfileUpdate,
    WebBrowserStatusOut,
    WebDraftReviewRequest,
    WebExploreDraftOut,
    WebExploreRequest,
    WebPageObjectUpdate,
)

__all__ = [
    "WebTestingService",
    "_build_variables",
    "_check_web_target_authorized",
    "_expand_common_actions",
    "_list_authorized_endpoints",
    "_mask_storage_state",
    "_upsert_auth_profile",
]


class WebTestingService:
    """页面对象、加密认证态、Playwright 执行、探索草稿与取消控制服务。"""

    @staticmethod
    def get_runtime_status(db: Session, auth: AuthContext, project_id: int) -> WebBrowserStatusOut:
        require_project_role(db, auth, project_id, min_role="viewer")
        return WebBrowserStatusOut(
            browsers=inspect_browser_availability(),
            active_runs=list_active_run_ids(),
            max_concurrency=MAX_WEB_CONCURRENCY,
        )

    @staticmethod
    def list_page_objects(db: Session, auth: AuthContext, project_id: int) -> list[WebPageObject]:
        return asset_service.list_page_objects(db, auth, project_id)

    @staticmethod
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
        return asset_service.create_page_object(
            db, auth, project_id, name=name, url_path=url_path, locators=locators, description=description
        )

    @staticmethod
    def update_page_object(
        db: Session,
        auth: AuthContext,
        project_id: int,
        page_id: int,
        body: WebPageObjectUpdate,
    ) -> WebPageObject:
        return asset_service.update_page_object(db, auth, project_id, page_id, body)

    @staticmethod
    def delete_page_object(db: Session, auth: AuthContext, project_id: int, page_id: int) -> None:
        asset_service.delete_page_object(db, auth, project_id, page_id)

    @staticmethod
    def clone_page_object(
        db: Session, auth: AuthContext, project_id: int, page_id: int, new_name: str | None = None
    ) -> WebPageObject:
        require_project_role(db, auth, project_id, min_role="tester")
        src = db.scalar(select(WebPageObject).where(WebPageObject.id == page_id, WebPageObject.project_id == project_id))
        if src is None:
            raise AppError(404, "WEB_PAGE_NOT_FOUND", "页面对象不存在")
        if new_name is not None:
            candidate = new_name.strip()
            dup = db.scalar(select(WebPageObject.id).where(WebPageObject.project_id == project_id, WebPageObject.name == candidate))
            if dup is not None:
                raise AppError(409, "WEB_PAGE_NAME_EXISTS", f"页面对象名称「{candidate}」已存在")
        else:
            existing_names = set(db.scalars(select(WebPageObject.name).where(WebPageObject.project_id == project_id)).all())
            candidate = f"{src.name} 副本"[:160]
            idx = 2
            while candidate in existing_names:
                candidate = f"{src.name[:140]} 副本 ({idx})"
                idx += 1
        cloned = WebPageObject(
            project_id=project_id,
            name=candidate,
            url_path=src.url_path,
            locators=copy.deepcopy(src.locators or {}),
            description=src.description,
        )
        db.add(cloned)
        db.commit()
        db.refresh(cloned)
        return cloned

    @staticmethod
    def list_auth_profiles(db: Session, auth: AuthContext, project_id: int) -> list[WebAuthProfile]:
        return asset_service.list_auth_profiles(db, auth, project_id)

    @staticmethod
    def create_auth_profile(
        db: Session, auth: AuthContext, project_id: int, *, name: str, storage_state: dict[str, Any]
    ) -> WebAuthProfile:
        return asset_service.create_auth_profile(db, auth, project_id, name=name, storage_state=storage_state)

    @staticmethod
    def update_auth_profile(
        db: Session, auth: AuthContext, project_id: int, profile_id: int, body: WebAuthProfileUpdate
    ) -> WebAuthProfile:
        """安全更新加密 Web 登录态配置（留空 storage_state 保留原密文，绝不回显或写入明文日志）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        prof = db.scalar(select(WebAuthProfile).where(WebAuthProfile.id == profile_id, WebAuthProfile.project_id == project_id))
        if prof is None:
            raise AppError(404, "AUTH_PROFILE_NOT_FOUND", "Web 登录态配置不存在")
        if body.name is not None:
            clean_name = body.name.strip()
            dup = db.scalar(select(WebAuthProfile.id).where(WebAuthProfile.project_id == project_id, WebAuthProfile.name == clean_name, WebAuthProfile.id != prof.id))
            if dup is not None:
                raise AppError(409, "AUTH_PROFILE_NAME_EXISTS", f"Web 登录态名称「{clean_name}」已存在")
            prof.name = clean_name
        if body.storage_state is not None:
            raw = json.dumps(body.storage_state, ensure_ascii=False)
            prof.encrypted_storage_state = encrypt_secret(raw)
            prof.masked_summary = _mask_storage_state(body.storage_state)
        record_audit(
            db, action="web_auth_profile.update", resource_type="web_auth_profile", resource_id=prof.id,
            summary=f"更新加密 Web 登录态：{prof.name}（{prof.masked_summary}）",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(prof)
        return prof

    @staticmethod
    def delete_auth_profile(db: Session, auth: AuthContext, project_id: int, profile_id: int) -> None:
        asset_service.delete_auth_profile(db, auth, project_id, profile_id)

    @staticmethod
    def execute_web_steps(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        name: str = "",
        start_url: str = "",
        steps: list[dict[str, Any]] | None = None,
        case_id: int | None = None,
        asset_id: int | None = None,
        browser: str = "chromium",
        headless: bool = True,
        viewport_width: int = 1280,
        viewport_height: int = 720,
        environment_id: int | None = None,
        auth_profile_id: int | None = None,
        save_auth_profile_name: str | None = None,
        test_data: dict[str, Any] | None = None,
        timeout_ms: int = 15000,
        max_duration_seconds: int = 120,
        record_trace: bool = True,
        allow_draft_debug: bool = False,
    ) -> TestRunOut:
        return execution_service.execute_web_steps(
            db,
            auth,
            project_id,
            name=name,
            start_url=start_url,
            steps=steps,
            case_id=case_id,
            asset_id=asset_id,
            browser=browser,
            headless=headless,
            viewport_width=viewport_width,
            viewport_height=viewport_height,
            environment_id=environment_id,
            auth_profile_id=auth_profile_id,
            save_auth_profile_name=save_auth_profile_name,
            test_data=test_data,
            timeout_ms=timeout_ms,
            max_duration_seconds=max_duration_seconds,
            record_trace=record_trace,
            allow_draft_debug=allow_draft_debug,
        )

    @staticmethod
    def cancel_run(db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]:
        return execution_service.cancel_run(db, auth, project_id, run_id)

    @staticmethod
    def explore_and_generate_draft(
        db: Session, auth: AuthContext, project_id: int, body: WebExploreRequest
    ) -> WebExploreDraftOut:
        return explore_service.explore_and_generate_draft(db, auth, project_id, body)

    @staticmethod
    def review_draft_case(
        db: Session, auth: AuthContext, project_id: int, case_id: int, body: WebDraftReviewRequest
    ) -> dict[str, Any]:
        return explore_service.review_draft_case(db, auth, project_id, case_id, body)

    list_web_assets = staticmethod(step_asset_service.list_web_assets)
    get_web_asset = staticmethod(step_asset_service.get_web_asset)
    create_web_asset = staticmethod(step_asset_service.create_web_asset)
    update_web_asset = staticmethod(step_asset_service.update_web_asset)
    clone_web_asset = staticmethod(step_asset_service.clone_web_asset)
    set_web_asset_archive_state = staticmethod(step_asset_service.set_web_asset_archive_state)
    get_web_asset_references = staticmethod(step_asset_links.get_web_asset_references)
    list_web_asset_runs = staticmethod(step_asset_links.list_web_asset_runs)
    list_web_asset_links = staticmethod(step_asset_links.list_web_asset_links)
    bind_web_asset_to_case = staticmethod(step_asset_links.bind_web_asset_to_case)
    unbind_web_asset_from_case = staticmethod(step_asset_links.unbind_web_asset_from_case)
