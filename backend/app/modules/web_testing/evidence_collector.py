"""Playwright 浏览器执行产物数据结构、截图/Trace 采集与资源回收。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Page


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


def capture_final_evidence(
    context: BrowserContext,
    active_page: Page,
    outcome: WebExecutionOutcome,
    *,
    capture_auth_state: bool,
) -> None:
    """在执行通过时采集最终登录态、URL、标题与全页截图。"""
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


def capture_failure_evidence(active_page: Page | None, outcome: WebExecutionOutcome) -> None:
    """在执行失败/取消/超时且页面仍可用时，尽力采集失败现场截图与页面元信息。"""
    if active_page is None or outcome.status == "passed":
        return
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


def stop_and_collect_trace(
    context: BrowserContext | None,
    tracing_started: bool,
    temp_dir: Path,
    outcome: WebExecutionOutcome,
) -> None:
    """停止 Playwright Tracing 并归档为 zip 产物。"""
    if context is None or not tracing_started:
        return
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


def close_browser_resources(context: BrowserContext | None, browser: Browser | None) -> None:
    """强制关闭 BrowserContext 与 Browser 进程，避免僵尸进程泄漏。"""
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


def cleanup_temp_dir(temp_dir: Path) -> None:
    """清理单次执行创建的临时目录。"""
    for item in temp_dir.glob("*"):
        item.unlink(missing_ok=True)
    try:
        temp_dir.rmdir()
    except OSError:
        pass
