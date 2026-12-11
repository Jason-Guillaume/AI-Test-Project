"""Agent 受控业务页面探索与可审核 UI 自动化草稿生成器。

安全与工程约束：
- 仅允许探索项目 authorized_targets 中已授权的页面；
- 定位器严格优先提取 data-testid、ARIA role + accessible name、label、placeholder 与稳定文本；
- 生成的 UI 自动化用例草稿只写入测试管理模块 TestCase（review_status="draft"），
  必须经过人工审核确认后才可正式发布与执行。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import Route

from app.modules.web_testing.browser_runtime import (
    _build_launch_kwargs,
    _endpoint_tuple,
    _load_sync_playwright,
)

_EXTRACT_INTERACTIVE_JS = """
(maxElements) => {
  const candidates = document.querySelectorAll(
    'a, button, input:not([type="hidden"]), textarea, select, [role="button"], [role="link"], [role="textbox"], [data-testid]'
  );
  const results = [];
  for (const el of candidates) {
    if (results.length >= maxElements) break;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) continue;
    const tag = el.tagName.toLowerCase();
    const testId = el.getAttribute('data-testid') || '';
    const ariaLabel = el.getAttribute('aria-label') || '';
    const roleAttr = el.getAttribute('role') || '';
    const placeholder = el.getAttribute('placeholder') || '';
    const inputType = (el.getAttribute('type') || '').toLowerCase();
    let labelText = '';
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) labelText = (lbl.innerText || '').trim();
    }
    const text = (el.innerText || el.value || '').trim().slice(0, 80);
    let implicitRole = roleAttr;
    if (!implicitRole) {
      if (tag === 'button' || (tag === 'input' && ['submit', 'button'].includes(inputType))) implicitRole = 'button';
      else if (tag === 'a' && el.getAttribute('href')) implicitRole = 'link';
      else if (tag === 'select') implicitRole = 'combobox';
      else if (tag === 'textarea' || (tag === 'input' && !['checkbox', 'radio', 'file'].includes(inputType))) implicitRole = 'textbox';
      else if (tag === 'input' && inputType === 'checkbox') implicitRole = 'checkbox';
    }
    const firstOption = tag === 'select' && el.options && el.options.length > 0 ? (el.options[0].value || '') : '';
    results.push({
      tag,
      input_type: inputType,
      test_id: testId,
      role: implicitRole,
      aria_label: ariaLabel,
      label: labelText,
      placeholder,
      text,
      name_attr: el.getAttribute('name') || '',
      first_option: firstOption,
    });
  }
  return {
    title: document.title || '',
    url: window.location.href,
    elements: results,
  };
}
"""


@dataclass
class ExploreResult:
    """页面探索结果（含语义化定位器、步骤草稿与证据截图）。"""

    page_title: str
    final_url: str
    discovered_elements: list[dict[str, Any]] = field(default_factory=list)
    page_locators: dict[str, dict[str, Any]] = field(default_factory=dict)
    draft_steps: list[dict[str, Any]] = field(default_factory=list)
    screenshot_bytes: bytes | None = None
    blocked_requests: list[str] = field(default_factory=list)


def _choose_semantic_locator(item: dict[str, Any]) -> dict[str, Any] | None:
    """按稳定性优先级选择语义化定位器，避免动态 class 与深层 DOM 路径。"""
    if item.get("test_id"):
        return {"strategy": "test_id", "value": item["test_id"]}
    if item.get("label"):
        return {"strategy": "label", "value": item["label"]}
    if item.get("role") and (item.get("aria_label") or item.get("text")):
        return {
            "strategy": "role",
            "value": item["role"],
            "name": item.get("aria_label") or item.get("text"),
        }
    if item.get("placeholder"):
        return {"strategy": "placeholder", "value": item["placeholder"]}
    if item.get("text"):
        return {"strategy": "text", "value": item["text"]}
    return None


def _build_element_key(item: dict[str, Any], idx: int) -> str:
    raw = item.get("test_id") or item.get("name_attr") or item.get("role") or item.get("tag") or "el"
    safe = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in str(raw).lower()).strip("_")
    return f"{safe or 'el'}_{idx}"


def _capture_page_snapshot(
    *,
    target_url: str,
    authorized_endpoints: set[tuple[str, str, int]],
    browser_name: str,
    storage_state: dict[str, Any] | None,
    max_elements: int,
    timeout_ms: int,
) -> tuple[dict[str, Any], bytes, list[str]]:
    """启动隔离 Playwright 实例抓取页面语义化元素快照与全页截图。"""
    blocked: list[str] = []
    sync_playwright = _load_sync_playwright()
    with sync_playwright() as p:
        browser_type = getattr(p, browser_name, None)
        if browser_type is None or not browser_type.executable_path or not Path(browser_type.executable_path).exists():
            raise RuntimeError(f"浏览器引擎 {browser_name} 不可用，请先安装对应 Playwright 浏览器")
        browser = browser_type.launch(**_build_launch_kwargs(browser_name, headless=True))
        try:
            ctx_kwargs: dict[str, Any] = {"service_workers": "block", "viewport": {"width": 1280, "height": 720}}
            if storage_state:
                ctx_kwargs["storage_state"] = storage_state
            context = browser.new_context(**ctx_kwargs)

            def _route_guard(route: Route) -> None:
                req_url = route.request.url
                if req_url.startswith(("data:", "blob:", "about:")):
                    route.continue_()
                    return
                if _endpoint_tuple(req_url) not in authorized_endpoints:
                    blocked.append(req_url)
                    route.abort("blockedbyclient")
                    return
                route.continue_()

            context.route("**/*", _route_guard)
            page = context.new_page()
            page.set_default_timeout(timeout_ms)
            page.goto(target_url, wait_until="domcontentloaded", timeout=timeout_ms)
            snapshot = page.evaluate(_EXTRACT_INTERACTIVE_JS, max_elements)
            shot = page.screenshot(full_page=True)
            context.close()
        finally:
            browser.close()
    return snapshot, shot, blocked


def _build_draft_step(item: dict[str, Any], el_key: str, loc: dict[str, Any]) -> dict[str, Any] | None:
    """根据元素标签与角色生成单条草稿测试步骤。"""
    tag = item["tag"]
    input_type = item.get("input_type", "")
    if tag in {"input", "textarea"} and input_type not in {"submit", "button", "checkbox", "radio", "file"}:
        is_pwd = input_type == "password"
        return {
            "action": "fill",
            "locator": loc,
            "value": "${data.password}" if is_pwd else f"${{data.{el_key}}}",
            "sensitive": is_pwd,
            "description": f"填写输入框 {el_key}",
        }
    if tag == "select":
        return {
            "action": "select",
            "locator": loc,
            "value": item.get("first_option") or f"${{data.{el_key}}}",
            "description": f"选择下拉选项 {el_key}",
        }
    if item["role"] in {"button", "link"}:
        return {
            "action": "assert_visible",
            "locator": loc,
            "description": f"验证交互控件 {el_key} 可见",
        }
    return None


def explore_authorized_page(
    *,
    target_url: str,
    authorized_endpoints: set[tuple[str, str, int]],
    browser_name: str = "chromium",
    storage_state: dict[str, Any] | None = None,
    max_elements: int = 12,
    timeout_ms: int = 15000,
) -> ExploreResult:
    """使用隔离 Playwright 实例探索已授权页面，输出语义化元素与可审核草稿步骤。"""
    snapshot, shot, blocked = _capture_page_snapshot(
        target_url=target_url,
        authorized_endpoints=authorized_endpoints,
        browser_name=browser_name,
        storage_state=storage_state,
        max_elements=max_elements,
        timeout_ms=timeout_ms,
    )

    elements_out: list[dict[str, Any]] = []
    page_locators: dict[str, dict[str, Any]] = {}
    draft_steps: list[dict[str, Any]] = [
        {"action": "navigate", "value": target_url, "description": "打开已授权被测页面"},
    ]
    if snapshot.get("title"):
        draft_steps.append(
            {"action": "assert_title", "expected": snapshot["title"], "description": "校验页面标题加载完成"}
        )

    for idx, item in enumerate(snapshot.get("elements", []), start=1):
        loc = _choose_semantic_locator(item)
        if loc is None:
            continue
        el_key = _build_element_key(item, idx)
        page_locators[el_key] = loc
        elements_out.append({"key": el_key, "tag": item["tag"], "role": item["role"], "locator": loc})
        step = _build_draft_step(item, el_key, loc)
        if step is not None:
            draft_steps.append(step)

    return ExploreResult(
        page_title=str(snapshot.get("title") or ""),
        final_url=str(snapshot.get("url") or target_url),
        discovered_elements=elements_out,
        page_locators=page_locators,
        draft_steps=draft_steps,
        screenshot_bytes=shot,
        blocked_requests=blocked,
    )
