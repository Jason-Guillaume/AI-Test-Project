"""Playwright 结构化 Web UI 动作处理器映射表与分发器。

保持 Playwright 原生定位器与自动等待机制，按动作类型解耦为独立处理函数。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, FrameLocator, Locator, Page

from app.modules.web_testing.evidence_collector import WebArtifactPayload, WebExecutionOutcome
from app.modules.web_testing.locator_resolver import endpoint_tuple, resolve_locator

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


@dataclass
class BrowserSessionState:
    """单次浏览器会话的可变运行时上下文。"""

    context: BrowserContext
    active_page: Page
    authorized_endpoints: set[tuple[str, str, int]]
    page_objects: dict[str, dict[str, Any]]
    temp_dir: Path
    default_timeout_ms: int
    outcome: WebExecutionOutcome
    current_frame: FrameLocator | None = None

    @property
    def target_ctx(self) -> Page | FrameLocator:
        return self.current_frame if self.current_frame is not None else self.active_page

    def locate(self, step: dict[str, Any]) -> Locator:
        return resolve_locator(self.target_ctx, step, self.page_objects)


ActionHandler = Callable[[BrowserSessionState, dict[str, Any], int, int], None]


def _step_expected(step: dict[str, Any]) -> Any:
    return step.get("expected") if step.get("expected") is not None else step.get("value", "")


def _act_navigate(state: BrowserSessionState, step: dict[str, Any], _idx: int, timeout: int) -> None:
    url = str(step.get("value", ""))
    if endpoint_tuple(url) not in state.authorized_endpoints:
        raise PermissionError(f"目标地址未在项目授权白名单中：{url}")
    state.active_page.goto(url, wait_until="domcontentloaded", timeout=timeout)
    state.current_frame = None


def _act_upload(state: BrowserSessionState, step: dict[str, Any], _idx: int, timeout: int) -> None:
    fname = Path(str(step.get("file_name") or "upload.txt")).name.replace("..", "_")
    upload_path = state.temp_dir / fname
    content_text = str(step.get("file_content") if step.get("file_content") is not None else step.get("value", ""))
    upload_path.write_text(content_text, encoding="utf-8")
    state.locate(step).first.set_input_files(str(upload_path), timeout=timeout)


def _act_download(state: BrowserSessionState, step: dict[str, Any], idx: int, timeout: int) -> None:
    with state.active_page.expect_download(timeout=timeout) as dl_info:
        state.locate(step).first.click(timeout=timeout)
    download = dl_info.value
    dl_name = Path(download.suggested_filename or f"download_{idx}.bin").name
    dl_target = state.temp_dir / dl_name
    download.save_as(str(dl_target))
    state.outcome.artifacts.append(
        WebArtifactPayload(
            kind="attachment",
            filename=dl_name,
            content=dl_target.read_bytes(),
            content_type="application/octet-stream",
        )
    )


def _act_wait(state: BrowserSessionState, step: dict[str, Any], _idx: int, _timeout: int) -> None:
    # 严格限制固定等待上限，避免掩盖同步问题
    ms = min(max(int(step.get("value") or 200), 50), 2000)
    state.active_page.wait_for_timeout(ms)


def _act_wait_for_load_state(state: BrowserSessionState, step: dict[str, Any], _idx: int, timeout: int) -> None:
    load_state = str(step.get("value") or "networkidle")
    if load_state not in {"load", "domcontentloaded", "networkidle"}:
        load_state = "domcontentloaded"
    state.active_page.wait_for_load_state(load_state, timeout=timeout)  # type: ignore[arg-type]


def _act_switch_page(state: BrowserSessionState, step: dict[str, Any], _idx: int, _timeout: int) -> None:
    raw_idx = step.get("page_index") if step.get("page_index") is not None else (step.get("value") or 0)
    page_idx = int(raw_idx)
    pages = state.context.pages
    if page_idx < 0 or page_idx >= len(pages):
        raise IndexError(f"目标页面索引越界：{page_idx}（当前共 {len(pages)} 个页面）")
    state.active_page = pages[page_idx]
    state.active_page.bring_to_front()
    state.active_page.set_default_timeout(state.default_timeout_ms)
    state.current_frame = None


def _act_switch_frame(state: BrowserSessionState, step: dict[str, Any], _idx: int, _timeout: int) -> None:
    fs = str(step.get("frame_selector") or step.get("value") or "").strip()
    state.current_frame = state.active_page.frame_locator(fs) if fs else None


def _act_set_cookie(state: BrowserSessionState, step: dict[str, Any], _idx: int, _timeout: int) -> None:
    val = step.get("value", "")
    cookie_payload = val if isinstance(val, dict) else {}
    if not cookie_payload.get("name"):
        raise ValueError("set_cookie 必须提供包含 name/value 的字典")
    cookie_item = {"url": state.active_page.url, **cookie_payload}
    state.context.add_cookies([cookie_item])  # type: ignore[list-item]


def _act_set_local_storage(state: BrowserSessionState, step: dict[str, Any], _idx: int, _timeout: int) -> None:
    val = step.get("value", "")
    if not isinstance(val, dict):
        raise ValueError("set_local_storage 的 value 必须为键值对字典")
    for ls_k, ls_v in val.items():
        state.active_page.evaluate(
            "([k, v]) => window.localStorage.setItem(k, v)",
            [str(ls_k), str(ls_v)],
        )


def _act_save_auth_state(state: BrowserSessionState, _step: dict[str, Any], _idx: int, _timeout: int) -> None:
    state.outcome.captured_storage_state = state.context.storage_state()


def _act_assert_text(state: BrowserSessionState, step: dict[str, Any], _idx: int, timeout: int) -> None:
    expected_text = str(_step_expected(step))
    has_loc = bool(step.get("locator") or step.get("selector"))
    actual_text = (
        state.locate(step).first.inner_text(timeout=timeout)
        if has_loc
        else state.active_page.inner_text("body", timeout=timeout)
    )
    if expected_text not in actual_text:
        raise AssertionError(f"文本断言失败：期望包含 '{expected_text}'，实际为 '{actual_text[:200]}'")


def _act_assert_value(state: BrowserSessionState, step: dict[str, Any], _idx: int, timeout: int) -> None:
    expected_val = str(_step_expected(step))
    actual_val = state.locate(step).first.input_value(timeout=timeout)
    if actual_val != expected_val:
        raise AssertionError(f"输入值断言失败：期望 '{expected_val}'，实际为 '{actual_val}'")


def _act_assert_url(state: BrowserSessionState, step: dict[str, Any], _idx: int, _timeout: int) -> None:
    expected_url = str(_step_expected(step))
    if expected_url not in state.active_page.url:
        raise AssertionError(f"URL 断言失败：期望包含 '{expected_url}'，实际为 '{state.active_page.url}'")


def _act_assert_title(state: BrowserSessionState, step: dict[str, Any], _idx: int, _timeout: int) -> None:
    expected_title = str(_step_expected(step))
    actual_title = state.active_page.title()
    if expected_title not in actual_title:
        raise AssertionError(f"页面标题断言失败：期望包含 '{expected_title}'，实际为 '{actual_title}'")


def _act_assert_count(state: BrowserSessionState, step: dict[str, Any], _idx: int, _timeout: int) -> None:
    expected_cnt = int(_step_expected(step))
    actual_cnt = state.locate(step).count()
    if actual_cnt != expected_cnt:
        raise AssertionError(f"元素数量断言失败：期望 {expected_cnt}，实际 {actual_cnt}")


def _act_assert_attribute(state: BrowserSessionState, step: dict[str, Any], _idx: int, timeout: int) -> None:
    attr_name = str(step.get("attribute") or "")
    expected_attr = str(_step_expected(step))
    actual_attr = state.locate(step).first.get_attribute(attr_name, timeout=timeout)
    if actual_attr != expected_attr:
        raise AssertionError(f"属性断言失败：{attr_name} 期望 '{expected_attr}'，实际 '{actual_attr}'")


def _act_screenshot(state: BrowserSessionState, _step: dict[str, Any], idx: int, _timeout: int) -> None:
    shot = state.active_page.screenshot(full_page=True)
    state.outcome.artifacts.append(
        WebArtifactPayload(
            kind="screenshot",
            filename=f"step_{idx}_screenshot.png",
            content=shot,
            content_type="image/png",
        )
    )


ACTION_DISPATCHERS: dict[str, ActionHandler] = {
    "navigate": _act_navigate,
    "click": lambda s, st, _i, t: s.locate(st).first.click(timeout=t),
    "dblclick": lambda s, st, _i, t: s.locate(st).first.dblclick(timeout=t),
    "hover": lambda s, st, _i, t: s.locate(st).first.hover(timeout=t),
    "fill": lambda s, st, _i, t: s.locate(st).first.fill(str(st.get("value", "")), timeout=t),
    "clear": lambda s, st, _i, t: s.locate(st).first.clear(timeout=t),
    "press": lambda s, st, _i, t: s.locate(st).first.press(str(st.get("value", "")), timeout=t),
    "select": lambda s, st, _i, t: s.locate(st).first.select_option(str(st.get("value", "")), timeout=t),
    "check": lambda s, st, _i, t: s.locate(st).first.check(timeout=t),
    "uncheck": lambda s, st, _i, t: s.locate(st).first.uncheck(timeout=t),
    "upload": _act_upload,
    "download": _act_download,
    "wait": _act_wait,
    "wait_for_selector": lambda s, st, _i, t: s.locate(st).first.wait_for(
        state=str(st.get("expected") or "visible"), timeout=t  # type: ignore[arg-type]
    ),
    "wait_for_url": lambda s, st, _i, t: s.active_page.wait_for_url(str(st.get("value", "")), timeout=t),
    "wait_for_load_state": _act_wait_for_load_state,
    "wait_for_text": lambda s, st, _i, t: s.active_page.get_by_text(str(st.get("value", ""))).first.wait_for(
        state="visible", timeout=t
    ),
    "switch_page": _act_switch_page,
    "switch_frame": _act_switch_frame,
    "set_cookie": _act_set_cookie,
    "set_local_storage": _act_set_local_storage,
    "save_auth_state": _act_save_auth_state,
    "assert_visible": lambda s, st, _i, t: s.locate(st).first.wait_for(state="visible", timeout=t),
    "assert_hidden": lambda s, st, _i, t: s.locate(st).first.wait_for(state="hidden", timeout=t),
    "assert_text": _act_assert_text,
    "assert_value": _act_assert_value,
    "assert_url": _act_assert_url,
    "assert_title": _act_assert_title,
    "assert_count": _act_assert_count,
    "assert_attribute": _act_assert_attribute,
    "screenshot": _act_screenshot,
}


def dispatch_web_action(
    state: BrowserSessionState,
    step: dict[str, Any],
    step_idx: int,
    step_timeout: int,
) -> None:
    """按动作名称分发到对应的 Playwright 处理器。"""
    action = str(step.get("action") or "")
    handler = ACTION_DISPATCHERS.get(action)
    if handler is None:
        raise ValueError(f"不支持的 Web UI 动作：{action}")
    handler(state, step, step_idx, step_timeout)
