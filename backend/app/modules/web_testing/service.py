"""Web UI 自动化服务（Playwright Python 受控结构化步骤执行器）。

安全红线：
- 仅允许白名单结构化动作（navigate/click/fill/select/wait/assert_text/assert_visible）；
- 禁止执行任意 Python/JS 脚本；
- 登录态 storage_state 经 Fernet 加密存储；
- 每次执行使用独立 BrowserContext，自动保存截图与 Trace 产物至受控文件存储（不入 PG）。
"""
from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.projects.models import AuthorizedTarget
from app.modules.reports.models import Report
from app.modules.system.service import record_audit
from app.modules.web_testing.models import WebAuthProfile, WebPageObject

ALLOWED_WEB_ACTIONS = {"navigate", "click", "fill", "select", "wait", "assert_text", "assert_visible"}


def _check_web_target_authorized(db: Session, project_id: int, url: str) -> None:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    ok = db.scalar(
        select(AuthorizedTarget.id).where(
            AuthorizedTarget.project_id == project_id,
            AuthorizedTarget.scheme == scheme,
            AuthorizedTarget.host == host,
            AuthorizedTarget.port == port,
        )
    )
    if ok is None:
        raise AppError(403, "TARGET_NOT_AUTHORIZED", f"Web 目标 {scheme}://{host}:{port} 未在项目授权目标白名单中")


class WebTestingService:
    """页面定位器、加密登录态与 Playwright 结构化执行服务。"""

    @staticmethod
    def list_page_objects(db: Session, auth: AuthContext, project_id: int) -> list[WebPageObject]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(WebPageObject).where(WebPageObject.project_id == project_id).order_by(WebPageObject.id.desc())).all())

    @staticmethod
    def create_page_object(
        db: Session, auth: AuthContext, project_id: int, *, name: str, url_path: str, locators: dict, description: str
    ) -> WebPageObject:
        require_project_role(db, auth, project_id, min_role="tester")
        po = WebPageObject(project_id=project_id, name=name.strip(), url_path=url_path, locators=locators, description=description)
        db.add(po)
        db.commit()
        db.refresh(po)
        return po

    @staticmethod
    def list_auth_profiles(db: Session, auth: AuthContext, project_id: int) -> list[WebAuthProfile]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(WebAuthProfile).where(WebAuthProfile.project_id == project_id).order_by(WebAuthProfile.id.desc())).all())

    @staticmethod
    def create_auth_profile(db: Session, auth: AuthContext, project_id: int, *, name: str, storage_state: dict) -> WebAuthProfile:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        raw = json.dumps(storage_state, ensure_ascii=False)
        prof = WebAuthProfile(
            project_id=project_id,
            name=name.strip(),
            encrypted_storage_state=encrypt_secret(raw),
            masked_summary=f"cookies={len(storage_state.get('cookies', []))}, origins={len(storage_state.get('origins', []))}",
        )
        db.add(prof)
        db.flush()
        record_audit(
            db,
            action="web_auth_profile.create",
            resource_type="web_auth_profile",
            resource_id=prof.id,
            summary=f"创建加密 Web 登录态：{prof.name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(prof)
        return prof

    @staticmethod
    def execute_web_steps(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        name: str,
        start_url: str,
        steps: list[dict[str, Any]],
        auth_profile_id: int | None = None,
        timeout_ms: int = 10000,
    ) -> TestRunOut:
        """使用 Playwright Python 启动隔离 Chromium 执行结构化步骤，保存截图与 Trace 产物。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        _check_web_target_authorized(db, project_id, start_url)

        for st in steps:
            if st.get("action") not in ALLOWED_WEB_ACTIONS:
                raise AppError(400, "UNSUPPORTED_WEB_ACTION", f"不允许的 Web 动作：{st.get('action')}")

        storage_state_dict: dict | None = None
        if auth_profile_id:
            prof = db.scalar(select(WebAuthProfile).where(WebAuthProfile.id == auth_profile_id, WebAuthProfile.project_id == project_id))
            if prof is None:
                raise AppError(404, "AUTH_PROFILE_NOT_FOUND", "Web 登录态配置不存在")
            storage_state_dict = json.loads(decrypt_secret(prof.encrypted_storage_state))

        job = ExecutionService.create_job(db, org_id=org_id, project_id=project_id, job_type="web", user_id=auth.user_id, payload={"start_url": start_url})
        run = ExecutionService.create_run(db, org_id=org_id, project_id=project_id, run_type="web", name=f"Web UI：{name}", user_id=auth.user_id, job_id=job.id)

        step_logs: list[dict[str, Any]] = []
        passed = True
        err_msg = ""
        start_t = time.perf_counter()
        screenshot_bytes: bytes | None = None
        trace_bytes: bytes | None = None

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                ctx_kwargs: dict[str, Any] = {}
                if storage_state_dict:
                    ctx_kwargs["storage_state"] = storage_state_dict
                context = browser.new_context(**ctx_kwargs)
                context.tracing.start(screenshots=True, snapshots=True)
                page = context.new_page()
                page.set_default_timeout(timeout_ms)
                page.goto(start_url, wait_until="domcontentloaded")
                step_logs.append({"action": "goto", "url": start_url, "status": "passed"})

                for st in steps:
                    act = st["action"]
                    selector = st.get("selector", "")
                    val = st.get("value", "")
                    if act == "navigate":
                        _check_web_target_authorized(db, project_id, str(val))
                        page.goto(str(val), wait_until="domcontentloaded")
                    elif act == "click":
                        page.locator(selector).first.click()
                    elif act == "fill":
                        page.locator(selector).first.fill(str(val))
                    elif act == "select":
                        page.locator(selector).first.select_option(str(val))
                    elif act == "wait":
                        page.wait_for_timeout(min(int(val or 300), 10000))
                    elif act == "assert_text":
                        text = page.locator(selector).first.inner_text() if selector else page.content()
                        if str(val) not in text:
                            raise AssertionError(f"页面未包含预期文本：{val}")
                    elif act == "assert_visible":
                        if not page.locator(selector).first.is_visible():
                            raise AssertionError(f"元素不可见：{selector}")
                    step_logs.append({"action": act, "selector": selector, "status": "passed"})

                screenshot_bytes = page.screenshot(full_page=True)
                with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tf:
                    trace_path = Path(tf.name)
                context.tracing.stop(path=str(trace_path))
                trace_bytes = trace_path.read_bytes()
                trace_path.unlink(missing_ok=True)
                browser.close()
        except Exception as exc:  # noqa: BLE001
            passed = False
            err_msg = str(exc)
            step_logs.append({"action": "error", "error": err_msg, "status": "failed"})

        elapsed = int((time.perf_counter() - start_t) * 1000)
        res = ExecutionService.add_result(
            db,
            run=run,
            case_title=name,
            status="passed" if passed else "failed",
            duration_ms=elapsed,
            actual_result=f"共执行 {len(step_logs)} 步",
            error_message=err_msg,
            step_logs=step_logs,
        )
        artifact_ids: list[int] = []
        if screenshot_bytes:
            a1 = ExecutionService.save_artifact(
                db, project_id=project_id, run_id=run.id, result_id=res.id, kind="screenshot", filename="final_screenshot.png", content=screenshot_bytes, content_type="image/png"
            )
            artifact_ids.append(a1.id)
        if trace_bytes:
            a2 = ExecutionService.save_artifact(
                db, project_id=project_id, run_id=run.id, result_id=res.id, kind="trace", filename="playwright_trace.zip", content=trace_bytes, content_type="application/zip"
            )
            artifact_ids.append(a2.id)

        ExecutionService.finalize_run(db, run, summary_extra={"artifact_ids": artifact_ids})
        ExecutionService.finish_job(db, job, status="succeeded" if passed else "failed", error_message=err_msg)
        db.add(Report(project_id=project_id, run_id=run.id, report_type="ui", title=run.name, summary_json=run.summary_json, created_by=auth.user_id))
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)
