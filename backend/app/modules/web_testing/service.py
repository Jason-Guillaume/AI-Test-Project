"""Web UI 自动化业务编排服务。

职责边界：
- 管理页面对象（WebPageObject）与加密登录态（WebAuthProfile）；
- 复用测试管理模块（TestCase / BusinessScenario）作为正式用例与公共操作资产源，不另建重复用例表；
- 复用环境变量（Environment）与授权目标白名单（AuthorizedTarget）；
- 统一调用 browser_runtime 执行 Playwright 受控步骤，并经 ExecutionService 写入 Job/TestRun/TestResult/Artifact/Report。
"""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.service import render_template
from app.modules.execution.models import Job, TestRun
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import AuthorizedTarget, Environment
from app.modules.reports.models import Report
from app.modules.system.service import record_audit
from app.modules.test_management.models import BusinessScenario, TestCase, TestCaseRevision
from app.modules.web_testing.browser_runtime import (
    ALLOWED_WEB_ACTIONS,
    MAX_WEB_CONCURRENCY,
    inspect_browser_availability,
    list_active_run_ids,
    request_cancel_run,
    run_browser_session,
)
from app.modules.web_testing.explorer import explore_authorized_page
from app.modules.web_testing.models import WebAuthProfile, WebPageObject
from app.modules.web_testing.schemas import (
    WebBrowserStatusOut,
    WebDraftReviewRequest,
    WebExploreDraftOut,
    WebExploreRequest,
    WebPageObjectUpdate,
)


def _list_authorized_endpoints(db: Session, project_id: int) -> set[tuple[str, str, int]]:
    rows = db.scalars(select(AuthorizedTarget).where(AuthorizedTarget.project_id == project_id)).all()
    return {(r.scheme.lower(), r.host.lower(), int(r.port)) for r in rows}


def _check_web_target_authorized(db: Session, project_id: int, url: str) -> set[tuple[str, str, int]]:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    endpoints = _list_authorized_endpoints(db, project_id)
    if (scheme, host, port) not in endpoints:
        raise AppError(403, "TARGET_NOT_AUTHORIZED", f"Web 目标 {scheme}://{host}:{port} 未在项目授权目标白名单中")
    return endpoints


def _mask_storage_state(storage_state: dict[str, Any]) -> str:
    cookies = storage_state.get("cookies") if isinstance(storage_state.get("cookies"), list) else []
    origins = storage_state.get("origins") if isinstance(storage_state.get("origins"), list) else []
    ls_count = sum(len(o.get("localStorage", [])) for o in origins if isinstance(o, dict))
    return f"cookies={len(cookies)}, origins={len(origins)}, localStorage={ls_count}"


def _build_variables(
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


def _expand_common_actions(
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
            expanded.extend(_expand_common_actions(db, project_id, sub_steps, depth=depth + 1))
        else:
            expanded.append(st)
    return expanded


def _upsert_auth_profile(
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
    summary = _mask_storage_state(storage_state)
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
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(
                select(WebPageObject).where(WebPageObject.project_id == project_id).order_by(WebPageObject.id.desc())
            ).all()
        )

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

    @staticmethod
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

    @staticmethod
    def delete_page_object(db: Session, auth: AuthContext, project_id: int, page_id: int) -> None:
        require_project_role(db, auth, project_id, min_role="tester")
        po = db.scalar(select(WebPageObject).where(WebPageObject.id == page_id, WebPageObject.project_id == project_id))
        if po is None:
            raise AppError(404, "WEB_PAGE_NOT_FOUND", "页面对象不存在")
        db.delete(po)
        db.commit()

    @staticmethod
    def list_auth_profiles(db: Session, auth: AuthContext, project_id: int) -> list[WebAuthProfile]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(
                select(WebAuthProfile)
                .where(WebAuthProfile.project_id == project_id)
                .order_by(WebAuthProfile.id.desc())
            ).all()
        )

    @staticmethod
    def create_auth_profile(
        db: Session, auth: AuthContext, project_id: int, *, name: str, storage_state: dict[str, Any]
    ) -> WebAuthProfile:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        prof = _upsert_auth_profile(db, auth, org_id, project_id, name=name, storage_state=storage_state)
        db.commit()
        db.refresh(prof)
        return prof

    @staticmethod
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
        """通过唯一 Playwright 执行内核运行受控 UI 步骤或已审核正式 Web 用例。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        merged_data = dict(test_data or {})
        raw_steps = list(steps or [])
        run_title = name.strip()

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
            if not run_title:
                run_title = case.title
            merged_data = {**(case.test_data or {}), **merged_data}
            if not raw_steps:
                raw_steps = list(case.steps or [])

        if not run_title:
            run_title = "Web UI 执行"

        base_url, env_headers, variables = _build_variables(db, project_id, environment_id, merged_data)
        resolved_steps = _expand_common_actions(db, project_id, raw_steps)
        rendered_steps = [render_template(st, variables) for st in resolved_steps]

        effective_start_url = str(render_template(start_url, variables)).strip()
        if not effective_start_url and rendered_steps and rendered_steps[0].get("action") == "navigate":
            effective_start_url = str(rendered_steps[0].get("value") or "").strip()
            rendered_steps = rendered_steps[1:]
        if effective_start_url.startswith("/") and base_url:
            effective_start_url = f"{base_url.rstrip('/')}/{effective_start_url.lstrip('/')}"
        if not effective_start_url:
            raise AppError(400, "MISSING_START_URL", "缺少有效的起始页面 URL")

        authorized_endpoints = _check_web_target_authorized(db, project_id, effective_start_url)
        for st in rendered_steps:
            if st.get("action") == "navigate" and st.get("value"):
                nav_url = str(st["value"])
                if nav_url.startswith("/") and base_url:
                    nav_url = f"{base_url.rstrip('/')}/{nav_url.lstrip('/')}"
                    st["value"] = nav_url
                _check_web_target_authorized(db, project_id, nav_url)

        storage_state_dict: dict[str, Any] | None = None
        if auth_profile_id:
            prof = db.scalar(
                select(WebAuthProfile).where(WebAuthProfile.id == auth_profile_id, WebAuthProfile.project_id == project_id)
            )
            if prof is None:
                raise AppError(404, "AUTH_PROFILE_NOT_FOUND", "Web 登录态配置不存在")
            storage_state_dict = json.loads(decrypt_secret(prof.encrypted_storage_state))

        page_objects_map = {
            po.name: (po.locators or {})
            for po in db.scalars(select(WebPageObject).where(WebPageObject.project_id == project_id)).all()
        }

        job = ExecutionService.create_job(
            db,
            org_id=org_id,
            project_id=project_id,
            job_type="web",
            user_id=auth.user_id,
            payload={"start_url": effective_start_url, "browser": browser, "case_id": case_id},
            timeout_seconds=max_duration_seconds,
        )
        run = ExecutionService.create_run(
            db,
            org_id=org_id,
            project_id=project_id,
            run_type="web",
            name=f"Web UI：{run_title}",
            user_id=auth.user_id,
            job_id=job.id,
            environment_id=environment_id,
        )
        db.commit()

        should_capture_auth = bool(save_auth_profile_name) or any(
            st.get("action") == "save_auth_state" for st in rendered_steps
        )
        outcome = run_browser_session(
            run_id=run.id,
            start_url=effective_start_url,
            steps=rendered_steps,
            authorized_endpoints=authorized_endpoints,
            page_objects=page_objects_map,
            browser_name=browser,
            headless=headless,
            viewport=(viewport_width, viewport_height),
            storage_state=storage_state_dict,
            extra_http_headers=env_headers or None,
            timeout_ms=timeout_ms,
            max_duration_seconds=max_duration_seconds,
            record_trace=record_trace,
            capture_auth_state=should_capture_auth,
        )

        saved_auth_profile_id: int | None = None
        if outcome.captured_storage_state is not None:
            target_profile_name = save_auth_profile_name
            if not target_profile_name:
                for st in rendered_steps:
                    if st.get("action") == "save_auth_state" and st.get("auth_profile_name"):
                        target_profile_name = str(st["auth_profile_name"])
                        break
            if target_profile_name:
                saved_prof = _upsert_auth_profile(
                    db,
                    auth,
                    org_id,
                    project_id,
                    name=target_profile_name,
                    storage_state=outcome.captured_storage_state,
                )
                saved_auth_profile_id = saved_prof.id

        result_status = "passed" if outcome.status == "passed" else ("blocked" if outcome.status == "cancelled" else "failed")
        res = ExecutionService.add_result(
            db,
            run=run,
            case_id=case_id,
            case_title=run_title,
            status=result_status,
            duration_ms=outcome.elapsed_ms,
            actual_result=f"浏览器={browser}，执行 {len(outcome.step_logs)} 步，状态={outcome.status}",
            error_message=outcome.error_message,
            step_logs=outcome.step_logs,
            metrics_json={
                "browser": browser,
                "final_url": outcome.final_url,
                "final_title": outcome.final_title,
                "console_error_count": len(outcome.console_errors),
                "blocked_request_count": len(outcome.blocked_requests),
                "resources_reclaimed": outcome.resources_reclaimed,
            },
        )

        artifact_ids: list[int] = []
        for art in outcome.artifacts:
            saved = ExecutionService.save_artifact(
                db,
                project_id=project_id,
                run_id=run.id,
                result_id=res.id,
                kind=art.kind,
                filename=art.filename,
                content=art.content,
                content_type=art.content_type,
            )
            artifact_ids.append(saved.id)

        if outcome.console_errors or outcome.blocked_requests:
            diag_bytes = json.dumps(
                {
                    "console_errors": outcome.console_errors,
                    "blocked_requests": outcome.blocked_requests,
                    "final_url": outcome.final_url,
                },
                ensure_ascii=False,
                indent=2,
            ).encode("utf-8")
            diag_art = ExecutionService.save_artifact(
                db,
                project_id=project_id,
                run_id=run.id,
                result_id=res.id,
                kind="log",
                filename="browser_diagnostics.json",
                content=diag_bytes,
                content_type="application/json",
            )
            artifact_ids.append(diag_art.id)

        ExecutionService.finalize_run(
            db,
            run,
            summary_extra={
                "browser": browser,
                "artifact_ids": artifact_ids,
                "saved_auth_profile_id": saved_auth_profile_id,
                "resources_reclaimed": outcome.resources_reclaimed,
                "blocked_requests_count": len(outcome.blocked_requests),
                "execution_outcome": outcome.status,
            },
        )
        if outcome.status == "cancelled":
            run.status = "cancelled"
        elif outcome.status == "timeout":
            run.status = "failed"

        job_status = {"passed": "succeeded", "cancelled": "cancelled", "timeout": "timeout"}.get(outcome.status, "failed")
        ExecutionService.finish_job(db, job, status=job_status, error_message=outcome.error_message)
        db.add(
            Report(
                project_id=project_id,
                run_id=run.id,
                report_type="ui",
                title=run.name,
                summary_json=run.summary_json,
                created_by=auth.user_id,
            )
        )
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def cancel_run(db: Session, auth: AuthContext, project_id: int, run_id: int) -> dict[str, Any]:
        """向运行中的浏览器执行发送真实取消信号并记录审计。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        run = db.scalar(select(TestRun).where(TestRun.id == run_id, TestRun.project_id == project_id, TestRun.run_type == "web"))
        if run is None:
            raise AppError(404, "RUN_NOT_FOUND", "Web 执行记录不存在")
        signalled = request_cancel_run(run_id)
        if run.job_id:
            job = db.get(Job, run.job_id)
            if job and job.status in {"queued", "running"}:
                job.status = "cancelled"
        record_audit(
            db,
            action="web_run.cancel",
            resource_type="test_run",
            resource_id=run_id,
            summary=f"请求取消 Web 执行 #{run_id}（signalled={signalled}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return {"run_id": run_id, "cancel_signalled": signalled, "status": "cancelling" if signalled else run.status}

    @staticmethod
    def explore_and_generate_draft(
        db: Session, auth: AuthContext, project_id: int, body: WebExploreRequest
    ) -> WebExploreDraftOut:
        """受控探索已授权业务页面，在测试管理模块生成 review_status=draft 的 UI 用例草稿。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        authorized_endpoints = _check_web_target_authorized(db, project_id, body.target_url)

        storage_state_dict: dict[str, Any] | None = None
        if body.auth_profile_id:
            prof = db.scalar(
                select(WebAuthProfile).where(
                    WebAuthProfile.id == body.auth_profile_id, WebAuthProfile.project_id == project_id
                )
            )
            if prof is None:
                raise AppError(404, "AUTH_PROFILE_NOT_FOUND", "Web 登录态配置不存在")
            storage_state_dict = json.loads(decrypt_secret(prof.encrypted_storage_state))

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
            storage_state=storage_state_dict,
            max_elements=body.max_elements,
            timeout_ms=body.timeout_ms,
        )

        po_id: int | None = None
        if body.page_object_name:
            existing_po = db.scalar(
                select(WebPageObject).where(
                    WebPageObject.project_id == project_id, WebPageObject.name == body.page_object_name.strip()
                )
            )
            parsed_path = urlparse(explored.final_url).path or "/"
            if existing_po is None:
                po = WebPageObject(
                    project_id=project_id,
                    name=body.page_object_name.strip(),
                    url_path=parsed_path,
                    locators=explored.page_locators,
                    description=f"探索生成页面对象：{explored.page_title}",
                )
                db.add(po)
                db.flush()
                po_id = po.id
            else:
                existing_po.locators = {**(existing_po.locators or {}), **explored.page_locators}
                existing_po.url_path = parsed_path
                db.flush()
                po_id = existing_po.id

        # 严格写入测试管理模块正式表，状态锁定为 draft，需人工审核才能正式发布
        draft_case = TestCase(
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
            created_by=auth.user_id,
        )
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
            db,
            run,
            summary_extra={"draft_case_id": draft_case.id, "screenshot_artifact_id": shot_art_id},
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

    @staticmethod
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
