"""Web UI 自动化业务编排服务入口（向后兼容外观）。

实际职责拆分如下：
- asset_service.py：页面对象（WebPageObject）、加密登录态（WebAuthProfile）与白名单/变量解析；
- execution_service.py：步骤执行编排、证据持久化与取消控制；
- explore_service.py：受控页面探索草稿生成与人工审核。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.execution.schemas import TestRunOut
from app.modules.web_testing import asset_service, execution_service, explore_service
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
    def list_auth_profiles(db: Session, auth: AuthContext, project_id: int) -> list[WebAuthProfile]:
        return asset_service.list_auth_profiles(db, auth, project_id)

    @staticmethod
    def create_auth_profile(
        db: Session, auth: AuthContext, project_id: int, *, name: str, storage_state: dict[str, Any]
    ) -> WebAuthProfile:
        return asset_service.create_auth_profile(db, auth, project_id, name=name, storage_state=storage_state)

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
