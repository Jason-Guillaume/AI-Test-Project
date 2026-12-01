"""Playwright Python 唯一浏览器执行内核。

职责：
- 统一管理 Chromium / Firefox / WebKit 隔离浏览器进程与 BrowserContext；
- 基于项目授权目标白名单拦截页面、重定向与子资源请求；
- 优先使用语义化定位器（test_id / role / label / placeholder / text / page_object）；
- 支持完整交互、上传/下载、页面切换、Cookie/LocalStorage、认证状态捕获与复用；
- 支持真实执行取消、总超时控制、失败证据自动采集与强制资源回收。
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import Browser, BrowserContext, FrameLocator, Locator, Page, Route, sync_playwright

MAX_WEB_CONCURRENCY = int(os.getenv("WEB_TESTING_MAX_CONCURRENCY", "2"))
_WEB_SEMAPHORE = threading.BoundedSemaphore(MAX_WEB_CONCURRENCY)
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_CANCEL_EVENTS: dict[int, threading.Event] = {}

ALLOWED_WEB_ACTIONS = {
    "navigate",
    "click",
    "dblclick",
    "hover",
    "fill",
    "clear",
    "press",
    "select",
    "check",
    "uncheck",
    "upload",
    "download",
    "wait",
    "wait_for_selector",
    "wait_for_url",
    "wait_for_load_state",
    "wait_for_text",
    "switch_page",
    "switch_frame",
    "set_cookie",
    "set_local_storage",
    "save_auth_state",
    "assert_visible",
    "assert_hidden",
    "assert_text",
    "assert_value",
    "assert_url",
    "assert_title",
    "assert_count",
    "assert_attribute",
    "screenshot",
    "call_action",
}


class WebExecutionCancelledError(Exception):
    """Web 执行收到用户取消信号时抛出。"""


class WebExecutionTimeoutError(Exception):
    """Web 执行超过最大耗时预算时抛出。"""


@dataclass
class WebArtifactPayload:
    """浏览器执行产生的待归档二进制产物。"""

    kind: str
    filename: str
    content: bytes
    content_type: str


@dataclass
class WebExecutionOutcome:
    """单次浏览器执行的完整结构化结果与证据。"""

    status: str  # passed / failed / cancelled / timeout
    elapsed_ms: int
    step_logs: list[dict[str, Any]] = field(default_factory=list)
    error_message: str = ""
    artifacts: list[WebArtifactPayload] = field(default_factory=list)
    captured_storage_state: dict[str, Any] | None = None
    console_errors: list[str] = field(default_factory=list)
    blocked_requests: list[str] = field(default_factory=list)
    resources_reclaimed: bool = False
    final_url: str = ""
    final_title: str = ""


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


def inspect_browser_availability() -> dict[str, dict[str, Any]]:
    """探测 Playwright 三大浏览器引擎在当前宿主机上的安装状态。"""
    status: dict[str, dict[str, Any]] = {}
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


def _endpoint_tuple(url: str) -> tuple[str, str, int]:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port


def _resolve_locator(
    target: Page | FrameLocator,
    step: dict[str, Any],
    page_objects: dict[str, dict[str, Any]],
) -> Locator:
    """解析语义化定位器，优先 test_id / role / label / placeholder / text / page_object。"""
    loc_cfg = step.get("locator")
    selector = str(step.get("selector") or "").strip()

    if isinstance(loc_cfg, dict) and loc_cfg.get("strategy"):
        strategy = str(loc_cfg["strategy"]).lower()
        value = str(loc_cfg.get("value") or "")
        name = loc_cfg.get("name")
        exact = bool(loc_cfg.get("exact", False))

        if strategy == "page_object":
            po_name = str(loc_cfg.get("page_object") or "")
            po_locators = page_objects.get(po_name)
            if not po_locators or value not in po_locators:
                raise ValueError(f"页面对象定位器不存在：{po_name}.{value}")
            nested = po_locators[value]
            if isinstance(nested, dict):
                return _resolve_locator(target, {"locator": nested}, page_objects)
            return _resolve_locator(target, {"selector": str(nested)}, page_objects)
        if strategy == "test_id":
            return target.get_by_test_id(value)
        if strategy == "role":
            kwargs: dict[str, Any] = {"exact": exact}
            if name is not None:
                kwargs["name"] = str(name)
            return target.get_by_role(value, **kwargs)  # type: ignore[arg-type]
        if strategy == "label":
            return target.get_by_label(value, exact=exact)
        if strategy == "placeholder":
            return target.get_by_placeholder(value, exact=exact)
        if strategy == "text":
            return target.get_by_text(value, exact=exact)
        if strategy == "xpath":
            return target.locator(f"xpath={value}" if not value.startswith("xpath=") else value)
        return target.locator(value)

    # 兼容简写前缀语法（testid= / label= / placeholder= / text= / role=）
    if selector.startswith("testid="):
        return target.get_by_test_id(selector[len("testid="):])
    if selector.startswith("label="):
        return target.get_by_label(selector[len("label="):])
    if selector.startswith("placeholder="):
        return target.get_by_placeholder(selector[len("placeholder="):])
    if selector.startswith("text="):
        return target.get_by_text(selector[len("text="):])
    if selector.startswith("page:"):
        po_ref = selector[len("page:"):]
        if "." not in po_ref:
            raise ValueError(f"无效页面对象引用：{selector}")
        po_name, key = po_ref.split(".", 1)
        return _resolve_locator(
            target,
            {"locator": {"strategy": "page_object", "page_object": po_name, "value": key}},
            page_objects,
        )
    if not selector:
        raise ValueError("当前步骤缺少有效的定位器或选择器")
    return target.locator(selector)


def _check_cancel_and_timeout(cancel_event: threading.Event, deadline: float) -> None:
    if cancel_event.is_set():
        raise WebExecutionCancelledError("Web UI 执行已被人工取消")
    if time.monotonic() > deadline:
        raise WebExecutionTimeoutError("Web UI 执行超过最大耗时限制，已强制终止")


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

    acquired = _WEB_SEMAPHORE.acquire(timeout=min(10.0, float(max_duration_seconds)))
    if not acquired:
        unregister_active_run(run_id)
        outcome.status = "failed"
        outcome.error_message = f"当前并发浏览器实例已达上限（{MAX_WEB_CONCURRENCY}），请稍后重试"
        outcome.resources_reclaimed = True
        return outcome

    browser: Browser | None = None
    context: BrowserContext | None = None
    tracing_started = False
    active_page: Page | None = None

    try:
        with sync_playwright() as p:
            try:
                browser_type = getattr(p, browser_name, None)
                if browser_type is None:
                    raise ValueError(f"不支持的浏览器引擎：{browser_name}")
                if not browser_type.executable_path or not Path(browser_type.executable_path).exists():
                    raise RuntimeError(f"浏览器引擎 {browser_name} 尚未安装，请执行 playwright install {browser_name}")

                _check_cancel_and_timeout(cancel_event, deadline)
                browser = browser_type.launch(headless=headless)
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
                if record_trace:
                    context.tracing.start(screenshots=True, snapshots=True, sources=False)
                    tracing_started = True

                active_page = context.new_page()
                active_page.set_default_timeout(timeout_ms)
                active_page.on("console", lambda msg: outcome.console_errors.append(msg.text) if msg.type == "error" else None)
                active_page.on("pageerror", lambda err: outcome.console_errors.append(str(err)))
                current_frame: FrameLocator | None = None

                _check_cancel_and_timeout(cancel_event, deadline)
                active_page.goto(start_url, wait_until="domcontentloaded", timeout=timeout_ms)
                outcome.step_logs.append({"index": 0, "action": "navigate", "url": start_url, "status": "passed"})

                for idx, step in enumerate(steps, start=1):
                    _check_cancel_and_timeout(cancel_event, deadline)
                    act = str(step.get("action") or "")
                    step_timeout = int(step.get("timeout_ms") or timeout_ms)
                    val = step.get("value", "")
                    sensitive = bool(step.get("sensitive", False))
                    target_ctx: Page | FrameLocator = current_frame if current_frame is not None else active_page
                    step_start = time.perf_counter()

                    if act == "navigate":
                        url = str(val)
                        if _endpoint_tuple(url) not in authorized_endpoints:
                            raise PermissionError(f"目标地址未在项目授权白名单中：{url}")
                        active_page.goto(url, wait_until="domcontentloaded", timeout=step_timeout)
                        current_frame = None
                    elif act == "click":
                        _resolve_locator(target_ctx, step, page_objects).first.click(timeout=step_timeout)
                    elif act == "dblclick":
                        _resolve_locator(target_ctx, step, page_objects).first.dblclick(timeout=step_timeout)
                    elif act == "hover":
                        _resolve_locator(target_ctx, step, page_objects).first.hover(timeout=step_timeout)
                    elif act == "fill":
                        _resolve_locator(target_ctx, step, page_objects).first.fill(str(val), timeout=step_timeout)
                    elif act == "clear":
                        _resolve_locator(target_ctx, step, page_objects).first.clear(timeout=step_timeout)
                    elif act == "press":
                        _resolve_locator(target_ctx, step, page_objects).first.press(str(val), timeout=step_timeout)
                    elif act == "select":
                        _resolve_locator(target_ctx, step, page_objects).first.select_option(str(val), timeout=step_timeout)
                    elif act == "check":
                        _resolve_locator(target_ctx, step, page_objects).first.check(timeout=step_timeout)
                    elif act == "uncheck":
                        _resolve_locator(target_ctx, step, page_objects).first.uncheck(timeout=step_timeout)
                    elif act == "upload":
                        fname = Path(str(step.get("file_name") or "upload.txt")).name.replace("..", "_")
                        upload_path = temp_dir / fname
                        content_text = str(step.get("file_content") if step.get("file_content") is not None else val)
                        upload_path.write_text(content_text, encoding="utf-8")
                        _resolve_locator(target_ctx, step, page_objects).first.set_input_files(str(upload_path), timeout=step_timeout)
                    elif act == "download":
                        with active_page.expect_download(timeout=step_timeout) as dl_info:
                            _resolve_locator(target_ctx, step, page_objects).first.click(timeout=step_timeout)
                        download = dl_info.value
                        dl_name = Path(download.suggested_filename or f"download_{idx}.bin").name
                        dl_target = temp_dir / dl_name
                        download.save_as(str(dl_target))
                        outcome.artifacts.append(
                            WebArtifactPayload(
                                kind="attachment",
                                filename=dl_name,
                                content=dl_target.read_bytes(),
                                content_type="application/octet-stream",
                            )
                        )
                    elif act == "wait":
                        # 严格限制固定等待上限，避免掩盖同步问题
                        ms = min(max(int(val or 200), 50), 2000)
                        active_page.wait_for_timeout(ms)
                    elif act == "wait_for_selector":
                        state = str(step.get("expected") or "visible")
                        _resolve_locator(target_ctx, step, page_objects).first.wait_for(state=state, timeout=step_timeout)  # type: ignore[arg-type]
                    elif act == "wait_for_url":
                        active_page.wait_for_url(str(val), timeout=step_timeout)
                    elif act == "wait_for_load_state":
                        state = str(val or "networkidle")
                        if state not in {"load", "domcontentloaded", "networkidle"}:
                            state = "domcontentloaded"
                        active_page.wait_for_load_state(state, timeout=step_timeout)  # type: ignore[arg-type]
                    elif act == "wait_for_text":
                        active_page.get_by_text(str(val)).first.wait_for(state="visible", timeout=step_timeout)
                    elif act == "switch_page":
                        page_idx = int(step.get("page_index") if step.get("page_index") is not None else (val or 0))
                        pages = context.pages
                        if page_idx < 0 or page_idx >= len(pages):
                            raise IndexError(f"目标页面索引越界：{page_idx}（当前共 {len(pages)} 个页面）")
                        active_page = pages[page_idx]
                        active_page.bring_to_front()
                        active_page.set_default_timeout(timeout_ms)
                        current_frame = None
                    elif act == "switch_frame":
                        fs = str(step.get("frame_selector") or val or "").strip()
                        current_frame = active_page.frame_locator(fs) if fs else None
                    elif act == "set_cookie":
                        cookie_payload = val if isinstance(val, dict) else {}
                        if not cookie_payload.get("name"):
                            raise ValueError("set_cookie 必须提供包含 name/value 的字典")
                        cookie_item = {"url": active_page.url, **cookie_payload}
                        context.add_cookies([cookie_item])  # type: ignore[list-item]
                    elif act == "set_local_storage":
                        if not isinstance(val, dict):
                            raise ValueError("set_local_storage 的 value 必须为键值对字典")
                        for ls_k, ls_v in val.items():
                            active_page.evaluate(
                                "([k, v]) => window.localStorage.setItem(k, v)",
                                [str(ls_k), str(ls_v)],
                            )
                    elif act == "save_auth_state":
                        outcome.captured_storage_state = context.storage_state()
                    elif act == "assert_visible":
                        _resolve_locator(target_ctx, step, page_objects).first.wait_for(state="visible", timeout=step_timeout)
                    elif act == "assert_hidden":
                        _resolve_locator(target_ctx, step, page_objects).first.wait_for(state="hidden", timeout=step_timeout)
                    elif act == "assert_text":
                        expected_text = str(step.get("expected") if step.get("expected") is not None else val)
                        has_loc = bool(step.get("locator") or step.get("selector"))
                        actual_text = (
                            _resolve_locator(target_ctx, step, page_objects).first.inner_text(timeout=step_timeout)
                            if has_loc
                            else active_page.inner_text("body", timeout=step_timeout)
                        )
                        if expected_text not in actual_text:
                            raise AssertionError(f"文本断言失败：期望包含 '{expected_text}'，实际为 '{actual_text[:200]}'")
                    elif act == "assert_value":
                        expected_val = str(step.get("expected") if step.get("expected") is not None else val)
                        actual_val = _resolve_locator(target_ctx, step, page_objects).first.input_value(timeout=step_timeout)
                        if actual_val != expected_val:
                            raise AssertionError(f"输入值断言失败：期望 '{expected_val}'，实际为 '{actual_val}'")
                    elif act == "assert_url":
                        expected_url = str(step.get("expected") if step.get("expected") is not None else val)
                        if expected_url not in active_page.url:
                            raise AssertionError(f"URL 断言失败：期望包含 '{expected_url}'，实际为 '{active_page.url}'")
                    elif act == "assert_title":
                        expected_title = str(step.get("expected") if step.get("expected") is not None else val)
                        actual_title = active_page.title()
                        if expected_title not in actual_title:
                            raise AssertionError(f"页面标题断言失败：期望包含 '{expected_title}'，实际为 '{actual_title}'")
                    elif act == "assert_count":
                        expected_cnt = int(step.get("expected") if step.get("expected") is not None else val)
                        actual_cnt = _resolve_locator(target_ctx, step, page_objects).count()
                        if actual_cnt != expected_cnt:
                            raise AssertionError(f"元素数量断言失败：期望 {expected_cnt}，实际 {actual_cnt}")
                    elif act == "assert_attribute":
                        attr_name = str(step.get("attribute") or "")
                        expected_attr = str(step.get("expected") if step.get("expected") is not None else val)
                        actual_attr = _resolve_locator(target_ctx, step, page_objects).first.get_attribute(attr_name, timeout=step_timeout)
                        if actual_attr != expected_attr:
                            raise AssertionError(f"属性断言失败：{attr_name} 期望 '{expected_attr}'，实际 '{actual_attr}'")
                    elif act == "screenshot":
                        shot = active_page.screenshot(full_page=True)
                        outcome.artifacts.append(
                            WebArtifactPayload(kind="screenshot", filename=f"step_{idx}_screenshot.png", content=shot, content_type="image/png")
                        )
                    else:
                        raise ValueError(f"不支持的 Web UI 动作：{act}")

                    outcome.step_logs.append(
                        {
                            "index": idx,
                            "action": act,
                            "selector": step.get("selector") or step.get("locator") or "",
                            "value": "***" if sensitive else (val if isinstance(val, (str, int, float, bool)) else "<structured>"),
                            "duration_ms": int((time.perf_counter() - step_start) * 1000),
                            "status": "passed",
                        }
                    )

                if capture_auth_state and outcome.captured_storage_state is None:
                    outcome.captured_storage_state = context.storage_state()
                outcome.final_url = active_page.url
                outcome.final_title = active_page.title()
                outcome.artifacts.append(
                    WebArtifactPayload(
                        kind="screenshot",
                        filename="final_screenshot.png",
                        content=active_page.screenshot(full_page=True),
                        content_type="image/png",
                    )
                )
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
                # 在 Playwright 会话关闭前采集失败截图与 Trace 产物，并严格回收上下文与浏览器进程
                if active_page is not None and outcome.status != "passed":
                    try:
                        outcome.final_url = active_page.url
                        outcome.final_title = active_page.title()
                        fail_shot = active_page.screenshot(full_page=True, timeout=3000)
                        outcome.artifacts.append(
                            WebArtifactPayload(
                                kind="screenshot",
                                filename="failure_screenshot.png",
                                content=fail_shot,
                                content_type="image/png",
                            )
                        )
                    except Exception:  # noqa: BLE001
                        pass
                if context is not None and tracing_started:
                    try:
                        trace_path = temp_dir / "playwright_trace.zip"
                        context.tracing.stop(path=str(trace_path))
                        if trace_path.exists():
                            outcome.artifacts.append(
                                WebArtifactPayload(
                                    kind="trace",
                                    filename="playwright_trace.zip",
                                    content=trace_path.read_bytes(),
                                    content_type="application/zip",
                                )
                            )
                    except Exception:  # noqa: BLE001
                        pass
                if context is not None:
                    try:
                        context.close()
                    except Exception:  # noqa: BLE001
                        pass
                if browser is not None:
                    try:
                        browser.close()
                    except Exception:  # noqa: BLE001
                        pass
    finally:
        for item in temp_dir.glob("*"):
            item.unlink(missing_ok=True)
        try:
            temp_dir.rmdir()
        except OSError:
            pass
        outcome.resources_reclaimed = True
        outcome.elapsed_ms = int((time.perf_counter() - start_ts) * 1000)
        unregister_active_run(run_id)
        _WEB_SEMAPHORE.release()

    return outcome
