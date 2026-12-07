"""统一结构化日志、X-Request-ID 上下文传递与全链路敏感信息脱敏过滤。"""
from __future__ import annotations

import contextvars
import logging
import sys
from typing import Any

from app.core.redaction import redact_sensitive_text

request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


def _sanitize_log_arg(arg: Any) -> Any:
    if isinstance(arg, str):
        return redact_sensitive_text(arg)
    # httpx.URL 等对象在格式化时会被转成字符串，提前转并脱敏以防敏感 query/userinfo 入日志
    type_name = type(arg).__name__
    if type_name in {"URL", "Request"}:
        return redact_sensitive_text(str(arg))
    return arg


class RequestIdFilter(logging.Filter):
    """将当前请求 request_id 注入日志记录，并自动脱敏分享令牌、URL 凭据与敏感查询参数。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx.get()
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_text(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(_sanitize_log_arg(arg) for arg in record.args)
            elif isinstance(record.args, dict):
                record.args = {k: _sanitize_log_arg(v) for k, v in record.args.items()}
        return True


def configure_logging() -> None:
    """初始化全局结构化文本日志格式，并为 root、httpx 与 uvicorn.access 安装脱敏过滤器。"""
    redaction_filter = RequestIdFilter()
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(redaction_filter)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s %(levelname)s [req=%(request_id)s] %(name)s: %(message)s"
        )
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for logger_name in ("uvicorn.access", "httpx", "httpcore"):
        target = logging.getLogger(logger_name)
        if not any(isinstance(f, RequestIdFilter) for f in target.filters):
            target.addFilter(redaction_filter)
