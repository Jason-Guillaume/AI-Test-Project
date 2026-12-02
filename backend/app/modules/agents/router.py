"""Agent、LLM 模型中心、Skill、Tool、MCP、实时 SSE 会话与人工审批 REST API 路由聚合入口。"""
from __future__ import annotations

from fastapi import APIRouter

from app.modules.agents.governance_router import governance_router
from app.modules.agents.models_router import models_router
from app.modules.agents.sessions_router import sessions_router
from app.modules.agents.superagent_router import superagent_router

router = APIRouter(tags=["agents"])
router.include_router(models_router)
router.include_router(governance_router)
router.include_router(sessions_router)
router.include_router(superagent_router)
