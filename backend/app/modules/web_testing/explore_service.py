"""Web UI 受控页面探索、草稿用例生成与人工审核编排。"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.models import Job, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase, TestCaseRevision
from app.modules.web_testing.asset_service import (
    check_web_target_authorized,
    load_auth_storage_state,
    upsert_explored_page_object,
)
from app.modules.web_testing.explorer import ExploreResult, explore_authorized_page
from app.modules.web_testing.schemas import WebDraftReviewRequest, WebExploreDraftOut, WebExploreRequest


def _build_draft_case(
    project_id: int, user_id: int, body: WebExploreRequest, explored: ExploreResult
) -> TestCase:
    """严格写入测试管理模块正式表，状态锁定为 draft，需人工审核才能正式发布。"""
    return TestCase(
        project_id=project_id,
        suite_id=body.suite_id,
        title=(body.draft_title or f"[探索草稿] {explored.page_title or body.target_url}")[:255],
        case_type="web",
        priority="P2",
        review_status="draft",
        preconditions=f"需授权访问目标：{body.target_url}",
        steps=explored.draft_steps,
        test_data={},
        expected_result="页面关键交互元素均可见且语义化定位器有效",
        tags=["web_ui", "agent_explored", "pending_review"],
        created_by=user_id,
    )


def _save_draft_and_finalize(
    db: Session,
    auth: AuthContext,
    org_id: int,
    project_id: int,
    *,
    body: WebExploreRequest,
    job: Job,
    run: TestRun,
    explored: ExploreResult,
    po_id: int | None,
) -> WebExploreDraftOut:
    draft_case = _build_draft_case(project_id, auth.user_id, body, explored)
    db.add(draft_case)
    db.flush()

    res = ExecutionService.add_result(
        db,
        run=run,
        case_id=draft_case.id,
        case_title=draft_case.title,
        status="passed",
        actual_result=f"探索识别 {len(explored.discovered_elements)} 个语义化元素，生成 {len(explored.draft_steps)} 条草稿步骤",
        metrics_json={"discovered_elements": len(explored.discovered_elements), "case_id": draft_case.id},
    )

    shot_art_id: int | None = None
    if explored.screenshot_bytes:
        art = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run.id,
            result_id=res.id,
            kind="screenshot",
            filename="explore_snapshot.png",
            content=explored.screenshot_bytes,
            content_type="image/png",
        )
        shot_art_id = art.id

    ExecutionService.finalize_run(
        db, run, summary_extra={"draft_case_id": draft_case.id, "screenshot_artifact_id": shot_art_id}
    )
    ExecutionService.finish_job(db, job, status="succeeded")
    record_audit(
        db,
        action="web_draft.generate",
        resource_type="test_case",
        resource_id=draft_case.id,
        summary=f"探索页面并生成待审核 Web UI 草稿：{draft_case.title}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()

    return WebExploreDraftOut(
        case_id=draft_case.id,
        title=draft_case.title,
        review_status=draft_case.review_status,
        page_object_id=po_id,
        run_id=run.id,
        screenshot_artifact_id=shot_art_id,
        discovered_elements=explored.discovered_elements,
        generated_steps=explored.draft_steps,
    )


def explore_and_generate_draft(
    db: Session, auth: AuthContext, project_id: int, body: WebExploreRequest
) -> WebExploreDraftOut:
    """受控探索已授权业务页面，在测试管理模块生成 review_status=draft 的 UI 用例草稿。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    authorized_endpoints = check_web_target_authorized(db, project_id, body.target_url)
    storage_state = load_auth_storage_state(db, project_id, body.auth_profile_id)

    job = ExecutionService.create_job(
        db,
        org_id=org_id,
        project_id=project_id,
        job_type="web",
        user_id=auth.user_id,
        payload={"mode": "explore", "target_url": body.target_url, "browser": body.browser},
    )
    run = ExecutionService.create_run(
        db,
        org_id=org_id,
        project_id=project_id,
        run_type="web",
        name=f"Web 页面探索：{body.draft_title or body.target_url}",
        user_id=auth.user_id,
        job_id=job.id,
        environment_id=body.environment_id,
    )

    explored = explore_authorized_page(
        target_url=body.target_url,
        authorized_endpoints=authorized_endpoints,
        browser_name=body.browser,
        storage_state=storage_state,
        max_elements=body.max_elements,
        timeout_ms=body.timeout_ms,
    )

    po_id: int | None = None
    if body.page_object_name:
        po_id = upsert_explored_page_object(
            db,
            project_id,
            name=body.page_object_name,
            url_path=urlparse(explored.final_url).path or "/",
            locators=explored.page_locators,
            page_title=explored.page_title,
        )

    return _save_draft_and_finalize(
        db, auth, org_id, project_id, body=body, job=job, run=run, explored=explored, po_id=po_id
    )


def review_draft_case(
    db: Session, auth: AuthContext, project_id: int, case_id: int, body: WebDraftReviewRequest
) -> dict[str, Any]:
    """人工审核 Web UI 草稿用例，仅审核通过（approved）后允许正式发布执行。"""
    org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
    case = db.scalar(
        select(TestCase).where(
            TestCase.id == case_id,
            TestCase.project_id == project_id,
            TestCase.case_type == "web",
            TestCase.deleted_at.is_(None),
        )
    )
    if case is None:
        raise AppError(404, "TEST_CASE_NOT_FOUND", "Web 用例草稿不存在")
    case.review_status = body.decision
    case.version += 1
    db.add(
        TestCaseRevision(
            case_id=case.id,
            version=case.version,
            snapshot={"title": case.title, "steps": case.steps, "review_status": case.review_status},
            changed_by=auth.user_id,
            change_note=body.note or f"人工审核 Web UI 草稿：{body.decision}",
        )
    )
    record_audit(
        db,
        action="web_draft.review",
        resource_type="test_case",
        resource_id=case.id,
        summary=f"人工审核 Web UI 草稿 #{case.id} -> {body.decision}",
        actor_user_id=auth.user_id,
        actor_username=auth.username,
        organization_id=org_id,
        project_id=project_id,
    )
    db.commit()
    return {"case_id": case.id, "review_status": case.review_status, "version": case.version}
