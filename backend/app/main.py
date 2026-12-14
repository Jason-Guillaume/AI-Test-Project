"""AI-Test-Project V2 FastAPI 应用唯一入口。"""
from __future__ import annotations

import logging
import time
import uuid

from fastapi import Depends, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from redis.retry import Retry
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import check_database_ready, get_db
from app.core.errors import AppError, register_exception_handlers
from app.core.logging import configure_logging, request_id_ctx
from app.core.redaction import redact_request_path
from app.modules.agents.router import router as agents_router
from app.modules.api_testing.router import router as api_testing_router
from app.modules.automation.router import router as automation_router
from app.modules.data_factory.router import router as data_factory_router
from app.modules.defects.router import router as defects_router
from app.modules.execution.router import router as execution_router
from app.modules.knowledge.router import router as knowledge_router
from app.modules.mocking.router import router as mocking_router
from app.modules.notifications.router import router as notifications_router
from app.modules.projects.router import router as projects_router
from app.modules.recycle_bin.router import router as recycle_bin_router
from app.modules.reports.router import router as reports_router
from app.modules.security_testing.router import router as security_testing_router
from app.modules.system.router import router as system_router
from app.modules.test_management.router import router as test_management_router
from app.modules.web_testing.router import router as web_testing_router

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
            safe_path = redact_request_path(request.url.path)
            logger.info("%s %s -> %s (%.1fms)", request.method, safe_path, response.status_code, elapsed_ms)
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
        """检查数据库及生产任务队列是否可用。"""
        check_database_ready(db)
        if settings.ENVIRONMENT == "production":
            try:
                with Redis.from_url(
                    settings.REDIS_URL, socket_timeout=1, socket_connect_timeout=1, retry=Retry(NoBackoff(), 0),
                ) as connection:
                    if not connection.ping():
                        raise RedisError()
            except RedisError:
                raise AppError(503, "QUEUE_UNAVAILABLE", "任务队列暂不可用") from None
        return {"status": "ready"}

    # 统一挂载 /api/v1 业务路由
    for mod_router in (
        system_router,
        projects_router,
        execution_router,
        api_testing_router,
        test_management_router,
        defects_router,
        reports_router,
        notifications_router,
        recycle_bin_router,
        data_factory_router,
        web_testing_router,
        mocking_router,
        automation_router,
        security_testing_router,
        agents_router,
        knowledge_router,
    ):
        application.include_router(mod_router, prefix=settings.API_V1_PREFIX)
    return application


app = create_app()
