"""测试管理与业务场景总路由装配入口。"""
from __future__ import annotations

from fastapi import APIRouter

from app.modules.test_management.routers.cases import router as cases_router
from app.modules.test_management.routers.execution_assets import router as execution_assets_router
from app.modules.test_management.routers.generation import router as generation_router
from app.modules.test_management.routers.points import router as points_router
from app.modules.test_management.routers.recycle_bin import router as recycle_bin_router
from app.modules.test_management.routers.requirements import router as requirements_router
from app.modules.test_management.routers.runs import router as runs_router
from app.modules.test_management.routers.scenarios import router as scenarios_router
from app.modules.test_management.routers.suites import router as suites_router

router = APIRouter(tags=["test_management"])

for _sub in (
    requirements_router,
    points_router,
    cases_router,
    generation_router,
    scenarios_router,
    suites_router,
    runs_router,
    execution_assets_router,
    recycle_bin_router,
):
    router.include_router(_sub)
