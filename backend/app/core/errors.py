"""平台统一业务异常与全局异常处理器（错误信封：{code, message, request_id}）。"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.logging import request_id_ctx

logger = logging.getLogger(__name__)


class ErrorEnvelope(BaseModel):
    """统一错误响应结构。"""

    code: str
    message: str
    request_id: str


class AppError(Exception):
    """业务层统一异常。"""

    def __init__(
        self, status_code: int, code: str, message: str, *, details: dict[str, object] | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details


def _envelope(
    status_code: int, code: str, message: str, *, details: dict[str, object] | None = None
) -> JSONResponse:
    rid = request_id_ctx.get()
    payload: dict[str, object] = {"code": code, "message": message, "request_id": rid}
    if details is not None:
        payload["details"] = details
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers={"X-Request-ID": rid},
    )


def register_exception_handlers(app: FastAPI) -> None:
    """在 FastAPI 实例上注册全局统一异常处理。"""

    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return _envelope(exc.status_code, exc.code, exc.message, details=exc.details)

    @app.exception_handler(HTTPException)
    async def handle_http_error(_: Request, exc: HTTPException) -> JSONResponse:
        code = f"HTTP_{exc.status_code}"
        detail = exc.detail if isinstance(exc.detail, str) else "请求处理失败"
        return _envelope(exc.status_code, code, detail)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(x) for x in first.get("loc", []))
        msg = first.get("msg", "参数校验失败")
        return _envelope(422, "VALIDATION_ERROR", f"参数校验失败（{loc}）：{msg}" if loc else msg)

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("未捕获的系统异常: %s", exc)
        return _envelope(500, "INTERNAL_SERVER_ERROR", "系统内部错误，请联系管理员")
