"""Playwright 语义化定位器解析与端点白名单工具。

定位器优先级：page_object / test_id / role / label / placeholder / text / xpath / css。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

if TYPE_CHECKING:
    from playwright.sync_api import FrameLocator, Locator, Page

    _StrategyResolver = Callable[[Page | FrameLocator, dict[str, Any]], Locator]
    _PrefixResolver = Callable[[Page | FrameLocator, str], Locator]


def endpoint_tuple(url: str) -> tuple[str, str, int]:
    """解析 URL 为 (scheme, host, port) 三元组用于授权白名单比对。"""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    host = (parsed.hostname or "").lower()
    port = parsed.port or (443 if scheme == "https" else 80)
    return scheme, host, port


def _resolve_role_locator(target: Page | FrameLocator, loc_cfg: dict[str, Any]) -> Locator:
    value = str(loc_cfg.get("value") or "")
    kwargs: dict[str, Any] = {"exact": bool(loc_cfg.get("exact", False))}
    if loc_cfg.get("name") is not None:
        kwargs["name"] = str(loc_cfg["name"])
    return target.get_by_role(value, **kwargs)  # type: ignore[arg-type]


def _resolve_xpath_locator(target: Page | FrameLocator, loc_cfg: dict[str, Any]) -> Locator:
    value = str(loc_cfg.get("value") or "")
    return target.locator(value if value.startswith("xpath=") else f"xpath={value}")


_STRATEGY_HANDLERS: dict[str, _StrategyResolver] = {
    "test_id": lambda target, cfg: target.get_by_test_id(str(cfg.get("value") or "")),
    "role": _resolve_role_locator,
    "label": lambda target, cfg: target.get_by_label(
        str(cfg.get("value") or ""), exact=bool(cfg.get("exact", False))
    ),
    "placeholder": lambda target, cfg: target.get_by_placeholder(
        str(cfg.get("value") or ""), exact=bool(cfg.get("exact", False))
    ),
    "text": lambda target, cfg: target.get_by_text(
        str(cfg.get("value") or ""), exact=bool(cfg.get("exact", False))
    ),
    "xpath": _resolve_xpath_locator,
}

_PREFIX_HANDLERS: tuple[tuple[str, _PrefixResolver], ...] = (
    ("testid=", lambda target, val: target.get_by_test_id(val)),
    ("label=", lambda target, val: target.get_by_label(val)),
    ("placeholder=", lambda target, val: target.get_by_placeholder(val)),
    ("text=", lambda target, val: target.get_by_text(val)),
)


def _resolve_page_object_locator(
    target: Page | FrameLocator,
    po_name: str,
    key: str,
    page_objects: dict[str, dict[str, Any]],
) -> Locator:
    po_locators = page_objects.get(po_name)
    if not po_locators or key not in po_locators:
        raise ValueError(f"页面对象定位器不存在：{po_name}.{key}")
    nested = po_locators[key]
    if isinstance(nested, dict):
        return resolve_locator(target, {"locator": nested}, page_objects)
    return resolve_locator(target, {"selector": str(nested)}, page_objects)


def resolve_locator(
    target: Page | FrameLocator,
    step: dict[str, Any],
    page_objects: dict[str, dict[str, Any]],
) -> Locator:
    """解析语义化定位器，优先 test_id / role / label / placeholder / text / page_object。"""
    loc_cfg = step.get("locator")
    if isinstance(loc_cfg, dict) and loc_cfg.get("strategy"):
        strategy = str(loc_cfg["strategy"]).lower()
        if strategy == "page_object":
            return _resolve_page_object_locator(
                target,
                str(loc_cfg.get("page_object") or ""),
                str(loc_cfg.get("value") or ""),
                page_objects,
            )
        handler = _STRATEGY_HANDLERS.get(strategy)
        if handler is not None:
            return handler(target, loc_cfg)
        return target.locator(str(loc_cfg.get("value") or ""))

    selector = str(step.get("selector") or "").strip()
    for prefix, prefix_handler in _PREFIX_HANDLERS:
        if selector.startswith(prefix):
            return prefix_handler(target, selector[len(prefix) :])
    if selector.startswith("page:"):
        po_ref = selector[len("page:") :]
        if "." not in po_ref:
            raise ValueError(f"无效页面对象引用：{selector}")
        po_name, key = po_ref.split(".", 1)
        return _resolve_page_object_locator(target, po_name, key, page_objects)
    if not selector:
        raise ValueError("当前步骤缺少有效的定位器或选择器")
    return target.locator(selector)
