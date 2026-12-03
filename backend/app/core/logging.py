"""统一结构化日志与 X-Request-ID 上下文传递。"""
from __future__ import annotations

import contextvars
import logging
import sys

from app.core.redaction import redact_request_path

request_id_ctx: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


class RequestIdFilter(logging.Filter):
    """将当前请求 request_id 注入日志记录，并自动脱敏公开报告/缺陷分享令牌路径。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx.get()
        if isinstance(record.msg, str) and "/public/" in record.msg:
            record.msg = redact_request_path(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_request_path(arg) if isinstance(arg, str) and "/public/" in arg else arg
                    for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_request_path(v) if isinstance(v, str) and "/public/" in v else v
                    for k, v in record.args.items()
                }
        return True


def configure_logging() -> None:
    """初始化全局结构化文本日志格式，并同步为 uvicorn.access 安装公开令牌脱敏过滤器。"""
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
    uvicorn_access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RequestIdFilter) for f in uvicorn_access.filters):
        uvicorn_access.addFilter(redaction_filter)
