"""Playwright Python 唯一浏览器执行内核。

职责：
- 统一管理 Chromium / Firefox / WebKit 隔离浏览器进程与 BrowserContext；
- 基于项目授权目标白名单拦截页面、重定向与子资源请求；
- 通过 locator_resolver / action_handlers / evidence_collector 完成定位解析、动作执行与证据回收；
- 支持真实执行取消、总超时控制、失败证据自动采集与强制资源回收。
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Page, Playwright, Route

from app.modules.web_testing.action_handlers import (
    ALLOWED_WEB_ACTIONS,
    BrowserSessionState,
    dispatch_web_action,
)
from app.modules.web_testing.evidence_collector import (
    WebArtifactPayload,
    WebExecutionOutcome,
    capture_failure_evidence,
    capture_final_evidence,
    cleanup_temp_dir,
    close_browser_resources,
    stop_and_collect_trace,
)
from app.modules.web_testing.locator_resolver import (
    endpoint_tuple as _endpoint_tuple,
)
from app.modules.web_testing.locator_resolver import (
    resolve_locator as _resolve_locator,
)

MAX_WEB_CONCURRENCY = int(os.getenv("WEB_TESTING_MAX_CONCURRENCY", "2"))
_WEB_SEMAPHORE = threading.BoundedSemaphore(MAX_WEB_CONCURRENCY)
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_CANCEL_EVENTS: dict[int, threading.Event] = {}

__all__ = [
    "ALLOWED_WEB_ACTIONS",
    "MAX_WEB_CONCURRENCY",
    "WebArtifactPayload",
    "WebExecutionCancelledError",
    "WebExecutionOutcome",
    "WebExecutionTimeoutError",
    "_endpoint_tuple",
    "_resolve_locator",
    "inspect_browser_availability",
    "list_active_run_ids",
    "register_active_run",
    "request_cancel_run",
    "run_browser_session",
    "unregister_active_run",
]


class WebExecutionCancelledError(Exception):
    """Web 执行收到用户取消信号时抛出。"""


class WebExecutionTimeoutError(Exception):
    """Web 执行超过最大耗时预算时抛出。"""


def register_active_run(run_id: int) -> threading.Event:
    """登记运行中的 Web 任务并返回取消事件。"""
    ev = threading.Event()
    with _ACTIVE_LOCK:
        _ACTIVE_CANCEL_EVENTS[run_id] = ev
    return ev


def unregister_active_run(run_id: int) -> None:
    """清理已结束任务的取消事件。"""
    with _ACTIVE_LOCK:
        _ACTIVE_CANCEL_EVENTS.pop(run_id, None)


def request_cancel_run(run_id: int) -> bool:
    """向运行中的浏览器任务发送真实取消信号。"""
    with _ACTIVE_LOCK:
        ev = _ACTIVE_CANCEL_EVENTS.get(run_id)
        if ev is None:
            return False
        ev.set()
        return True


def list_active_run_ids() -> list[int]:
    with _ACTIVE_LOCK:
        return sorted(_ACTIVE_CANCEL_EVENTS.keys())


CHROMIUM_CONTAINER_ARGS = ["--disable-dev-shm-usage"]


def _load_sync_playwright():
    """延迟加载 Playwright，保证未安装浏览器运行时的轻量 API 节点正常启动。"""
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as exc:
        raise RuntimeError("当前运行节点未安装 Playwright 依赖，请将 Web UI 任务路由至测试执行器 Worker") from exc
    return sync_playwright


def _build_launch_kwargs(browser_name: str, headless: bool) -> dict[str, Any]:
    """构造浏览器启动参数，为容器内 Chromium 追加 --disable-dev-shm-usage 防 /dev/shm 崩溃。"""
    kwargs: dict[str, Any] = {"headless": headless}
    if browser_name == "chromium":
        kwargs["args"] = list(CHROMIUM_CONTAINER_ARGS)
    return kwargs


def inspect_browser_availability() -> dict[str, dict[str, Any]]:
    """探测 Playwright 三大浏览器引擎在当前宿主机上的安装状态。"""
    status: dict[str, dict[str, Any]] = {}
    sync_playwright = _load_sync_playwright()
    with sync_playwright() as p:
        for name in ("chromium", "firefox", "webkit"):
            browser_type = getattr(p, name)
            exe_path = browser_type.executable_path
            installed = bool(exe_path and Path(exe_path).exists())
            status[name] = {
                "installed": installed,
                "executable_path": exe_path if installed else "",
            }
    return status


def _check_cancel_and_timeout(cancel_event: threading.Event, deadline: float) -> None:
    if cancel_event.is_set():
        raise WebExecutionCancelledError("Web UI 执行已被人工取消")
    if time.monotonic() > deadline:
        raise WebExecutionTimeoutError("Web UI 执行超过最大耗时限制，已强制终止")


def _launch_browser_context(
    playwright: Playwright,
    *,
    browser_name: str,
    headless: bool,
    viewport: tuple[int, int],
    storage_state: dict[str, Any] | None,
    extra_http_headers: dict[str, str] | None,
    authorized_endpoints: set[tuple[str, str, int]],
    outcome: WebExecutionOutcome,
    timeout_ms: int,
    record_trace: bool,
) -> tuple[Browser, BrowserContext, Page, bool]:
    """校验并启动隔离浏览器上下文，挂载白名单路由守卫与可选 Tracing。"""
    browser_type = getattr(playwright, browser_name, None)
    if browser_type is None:
        raise ValueError(f"不支持的浏览器引擎：{browser_name}")
    if not browser_type.executable_path or not Path(browser_type.executable_path).exists():
        raise RuntimeError(f"浏览器引擎 {browser_name} 尚未安装，请执行 playwright install {browser_name}")

    browser = browser_type.launch(**_build_launch_kwargs(browser_name, headless))
    ctx_kwargs: dict[str, Any] = {
        "viewport": {"width": viewport[0], "height": viewport[1]},
        "accept_downloads": True,
        "service_workers": "block",
    }
    if storage_state:
        ctx_kwargs["storage_state"] = storage_state
    if extra_http_headers:
        ctx_kwargs["extra_http_headers"] = extra_http_headers

    context = browser.new_context(**ctx_kwargs)

    def _route_guard(route: Route) -> None:
        req_url = route.request.url
        if req_url.startswith(("data:", "blob:", "about:")):
            route.continue_()
            return
        if _endpoint_tuple(req_url) not in authorized_endpoints:
            outcome.blocked_requests.append(req_url)
            route.abort("blockedbyclient")
            return
        route.continue_()

    context.route("**/*", _route_guard)
    tracing_started = False
    if record_trace:
        context.tracing.start(screenshots=True, snapshots=True, sources=False)
        tracing_started = True

    page = context.new_page()
    page.set_default_timeout(timeout_ms)
    page.on("console", lambda msg: outcome.console_errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: outcome.console_errors.append(str(err)))
    return browser, context, page, tracing_started


def _execute_steps_loop(
    state: BrowserSessionState,
    steps: list[dict[str, Any]],
    *,
    cancel_event: threading.Event,
    deadline: float,
    timeout_ms: int,
) -> None:
    """按序执行所有结构化步骤并记录耗时与脱敏日志。"""
    for idx, step in enumerate(steps, start=1):
        _check_cancel_and_timeout(cancel_event, deadline)
        act = str(step.get("action") or "")
        step_timeout = int(step.get("timeout_ms") or timeout_ms)
        val = step.get("value", "")
        sensitive = bool(step.get("sensitive", False))
        step_start = time.perf_counter()

        dispatch_web_action(state, step, idx, step_timeout)
        state.outcome.step_logs.append(
            {
                "index": idx,
                "action": act,
                "selector": step.get("selector") or step.get("locator") or "",
                "value": "***" if sensitive else (val if isinstance(val, (str, int, float, bool)) else "<structured>"),
                "duration_ms": int((time.perf_counter() - step_start) * 1000),
                "status": "passed",
            }
        )


def _run_session_body(
    *,
    start_url: str,
    steps: list[dict[str, Any]],
    authorized_endpoints: set[tuple[str, str, int]],
    page_objects: dict[str, dict[str, Any]],
    browser_name: str,
    headless: bool,
    viewport: tuple[int, int],
    storage_state: dict[str, Any] | None,
    extra_http_headers: dict[str, str] | None,
    timeout_ms: int,
    record_trace: bool,
    capture_auth_state: bool,
    cancel_event: threading.Event,
    deadline: float,
    temp_dir: Path,
    outcome: WebExecutionOutcome,
) -> None:
    """在 sync_playwright 上下文中执行会话并保证异常捕获与证据回收。"""
    browser: Browser | None = None
    context: BrowserContext | None = None
    tracing_started = False
    state: BrowserSessionState | None = None
    sync_playwright = _load_sync_playwright()
    with sync_playwright() as p:
        try:
            _check_cancel_and_timeout(cancel_event, deadline)
            browser, context, active_page, tracing_started = _launch_browser_context(
                p,
                browser_name=browser_name,
                headless=headless,
                viewport=viewport,
                storage_state=storage_state,
                extra_http_headers=extra_http_headers,
                authorized_endpoints=authorized_endpoints,
                outcome=outcome,
                timeout_ms=timeout_ms,
                record_trace=record_trace,
            )
            state = BrowserSessionState(
                context=context,
                active_page=active_page,
                authorized_endpoints=authorized_endpoints,
                page_objects=page_objects,
                temp_dir=temp_dir,
                default_timeout_ms=timeout_ms,
                outcome=outcome,
            )
            _check_cancel_and_timeout(cancel_event, deadline)
            state.active_page.goto(start_url, wait_until="domcontentloaded", timeout=timeout_ms)
            outcome.step_logs.append({"index": 0, "action": "navigate", "url": start_url, "status": "passed"})
            _execute_steps_loop(state, steps, cancel_event=cancel_event, deadline=deadline, timeout_ms=timeout_ms)
            capture_final_evidence(context, state.active_page, outcome, capture_auth_state=capture_auth_state)
        except WebExecutionCancelledError as exc:
            outcome.status = "cancelled"
            outcome.error_message = str(exc)
            outcome.step_logs.append({"action": "cancelled", "error": str(exc), "status": "cancelled"})
        except WebExecutionTimeoutError as exc:
            outcome.status = "timeout"
            outcome.error_message = str(exc)
            outcome.step_logs.append({"action": "timeout", "error": str(exc), "status": "failed"})
        except Exception as exc:  # noqa: BLE001
            outcome.status = "failed"
            outcome.error_message = str(exc)
            outcome.step_logs.append({"action": "error", "error": str(exc), "status": "failed"})
        finally:
            capture_failure_evidence(state.active_page if state else None, outcome)
            stop_and_collect_trace(context, tracing_started, temp_dir, outcome)
            close_browser_resources(context, browser)


def run_browser_session(
    *,
    run_id: int,
    start_url: str,
    steps: list[dict[str, Any]],
    authorized_endpoints: set[tuple[str, str, int]],
    page_objects: dict[str, dict[str, Any]],
    browser_name: str = "chromium",
    headless: bool = True,
    viewport: tuple[int, int] = (1280, 720),
    storage_state: dict[str, Any] | None = None,
    extra_http_headers: dict[str, str] | None = None,
    timeout_ms: int = 15000,
    max_duration_seconds: int = 120,
    record_trace: bool = True,
    capture_auth_state: bool = False,
) -> WebExecutionOutcome:
    """在隔离 Playwright 浏览器上下文中执行结构化步骤，并保证资源回收与证据采集。"""
    cancel_event = register_active_run(run_id)
    start_ts = time.perf_counter()
    deadline = time.monotonic() + max_duration_seconds
    outcome = WebExecutionOutcome(status="passed", elapsed_ms=0)
    temp_dir = Path(tempfile.mkdtemp(prefix=f"web_run_{run_id}_"))

    if not _WEB_SEMAPHORE.acquire(timeout=min(10.0, float(max_duration_seconds))):
        unregister_active_run(run_id)
        outcome.status = "failed"
        outcome.error_message = f"当前并发浏览器实例已达上限（{MAX_WEB_CONCURRENCY}），请稍后重试"
        outcome.resources_reclaimed = True
        return outcome

    try:
        _run_session_body(
            start_url=start_url,
            steps=steps,
            authorized_endpoints=authorized_endpoints,
            page_objects=page_objects,
            browser_name=browser_name,
            headless=headless,
            viewport=viewport,
            storage_state=storage_state,
            extra_http_headers=extra_http_headers,
            timeout_ms=timeout_ms,
            record_trace=record_trace,
            capture_auth_state=capture_auth_state,
            cancel_event=cancel_event,
            deadline=deadline,
            temp_dir=temp_dir,
            outcome=outcome,
        )
    finally:
        cleanup_temp_dir(temp_dir)
        outcome.resources_reclaimed = True
        outcome.elapsed_ms = int((time.perf_counter() - start_ts) * 1000)
        unregister_active_run(run_id)
        _WEB_SEMAPHORE.release()

    return outcome
