"""AI-Test-Project V2 FastAPI 应用唯一入口。"""
from __future__ import annotations

import logging
import time
import uuid

from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import check_database_ready, get_db
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, request_id_ctx
from app.modules.projects.router import router as projects_router
from app.modules.system.router import router as system_router

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    """构造并装配 V2 FastAPI 应用实例。"""
    configure_logging()
    application = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        openapi_url=f"{settings.API_V1_PREFIX}/openapi.json",
        docs_url="/docs",
        redoc_url="/redoc",
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def request_context_middleware(request: Request, call_next) -> Response:
        rid = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        token = request_id_ctx.set(rid)
        start = time.perf_counter()
        try:
            response: Response = await call_next(request)
            response.headers["X-Request-ID"] = rid
            elapsed_ms = (time.perf_counter() - start) * 1000
            logger.info("%s %s -> %s (%.1fms)", request.method, request.url.path, response.status_code, elapsed_ms)
            return response
        finally:
            request_id_ctx.reset(token)

    register_exception_handlers(application)

    @application.get("/healthz", tags=["health"])
    def healthz() -> dict[str, str]:
        """进程存活探针。"""
        return {"status": "ok", "version": settings.APP_VERSION}

    @application.get("/readyz", tags=["health"])
    def readyz(db: Session = Depends(get_db)) -> dict[str, str]:
        """数据库就绪探针。"""
        check_database_ready(db)
        return {"status": "ready"}

    # 统一挂载 /api/v1 业务路由
    application.include_router(system_router, prefix=settings.API_V1_PREFIX)
    application.include_router(projects_router, prefix=settings.API_V1_PREFIX)
    return application


app = create_app()
