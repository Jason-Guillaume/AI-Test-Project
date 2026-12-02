"""Agent 平台统一门面服务（委托各职责模块：ModelCenter / SkillManager / McpManager / ApprovalService）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.approval_service import ApprovalService
from app.modules.agents.mcp_manager import McpManagerService
from app.modules.agents.model_center import ModelCenterService
from app.modules.agents.models import AgentConfig
from app.modules.agents.presets import PRESET_BUSINESS_AGENTS
from app.modules.agents.skill_manager import SkillManagerService
from app.modules.test_management.schemas import TestCaseCreate
from app.modules.test_management.service import TestManagementService


class AgentPlatformService:
    """对外门面：Agent 配置管理与 AI 测试用例生成审核入库闭环，并兼容委托各子领域服务。"""

    # ─── 兼容委托：模型中心 / Skill / MCP / 审批 ─────────────────────────────

    list_models = staticmethod(ModelCenterService.list_models)
    create_model = staticmethod(ModelCenterService.create_model)
    test_model_connectivity = staticmethod(ModelCenterService.test_model_connectivity)
    list_skills = staticmethod(SkillManagerService.list_skills)
    import_local_skills = staticmethod(SkillManagerService.import_local_skills)
    list_mcp_servers = staticmethod(McpManagerService.list_servers)
    create_mcp_server = staticmethod(McpManagerService.create_server)
    decide_and_execute_approval = staticmethod(ApprovalService.decide_and_execute_approval)

    # ─── Agent 配置（8 个业务测试工程 Agent 幂等初始化 + CRUD + 版本管理） ───

    @staticmethod
    def list_agents(db: Session, auth: AuthContext, project_id: int) -> list[AgentConfig]:
        require_project_role(db, auth, project_id, min_role="viewer")
        existing = list(
            db.scalars(
                select(AgentConfig)
                .where(AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None))
                .order_by(AgentConfig.id.asc())
            ).all()
        )
        if not existing:
            any_ever = db.scalar(select(AgentConfig.id).where(AgentConfig.project_id == project_id).limit(1))
            if any_ever is None:
                for item in PRESET_BUSINESS_AGENTS:
                    db.add(
                        AgentConfig(
                            project_id=project_id,
                            slug=str(item["slug"]),
                            name=str(item["name"]),
                            version=str(item["version"]),
                            description=str(item["description"]),
                            system_prompt=str(item["system_prompt"]),
                            allowed_tools=list(item["allowed_tools"]),  # type: ignore[arg-type]
                        )
                    )
                db.commit()
                existing = list(
                    db.scalars(
                        select(AgentConfig)
                        .where(AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None))
                        .order_by(AgentConfig.id.asc())
                    ).all()
                )
        return existing

    @staticmethod
    def create_agent(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> AgentConfig:
        require_project_role(db, auth, project_id, min_role="owner")
        cfg = AgentConfig(project_id=project_id, **data)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def update_agent(
        db: Session, auth: AuthContext, project_id: int, agent_id: int, data: dict[str, Any]
    ) -> AgentConfig:
        require_project_role(db, auth, project_id, min_role="owner")
        cfg = db.scalar(
            select(AgentConfig).where(
                AgentConfig.id == agent_id, AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None)
            )
        )
        if cfg is None:
            raise AppError(404, "AGENT_NOT_FOUND", "Agent 配置不存在")
        for k, v in data.items():
            if v is not None:
                setattr(cfg, k, v)
        db.commit()
        db.refresh(cfg)
        return cfg

    # ─── AI 测试用例生成审核入库闭环 ──────────────────────────────────────────

    @staticmethod
    def generate_case_drafts(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        requirement_text: str,
        api_definition_id: int | None = None,
    ) -> dict[str, Any]:
        """步骤1：根据需求/接口生成测试点与结构化测试用例草稿（绝不未经审核直接入库）。"""
        require_project_role(db, auth, project_id, min_role="tester")
        title_prefix = requirement_text.strip()[:40] or "接口功能"
        test_points = [
            {"dimension": "正常场景", "point": f"{title_prefix} - 合法输入主流程成功"},
            {"dimension": "边界与参数校验", "point": f"{title_prefix} - 必填字段缺失或超长返回 422"},
            {"dimension": "权限隔离", "point": f"{title_prefix} - 跨项目/未授权角色访问被拦截"},
            {"dimension": "幂等与安全", "point": f"{title_prefix} - 重复提交与非法注入防护"},
        ]
        draft_cases = [
            {
                "title": tp["point"],
                "case_type": "api" if api_definition_id else "manual",
                "priority": "P0" if idx == 0 else "P1",
                "api_definition_id": api_definition_id,
                "preconditions": f"测试维度：{tp['dimension']}",
                "expected_result": "返回符合接口契约与安全规范",
                "assertions": [{"type": "status_code", "expected": 200 if idx == 0 else 422}],
            }
            for idx, tp in enumerate(test_points)
        ]
        return {"test_points": test_points, "draft_cases": draft_cases, "persisted": False}

    @staticmethod
    def commit_approved_case_drafts(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        suite_id: int | None,
        approved_cases: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """步骤2：人工审核确认后，正式写入平台统一 test_cases 表（不另建第二套资产体系）。"""
        require_project_role(db, auth, project_id, min_role="tester")
        created: list[dict[str, Any]] = []
        for item in approved_cases:
            c = TestManagementService.create_case(
                db,
                auth,
                project_id,
                TestCaseCreate(
                    suite_id=suite_id,
                    api_definition_id=item.get("api_definition_id"),
                    title=str(item["title"]),
                    case_type=item.get("case_type", "manual"),
                    priority=item.get("priority", "P2"),
                    preconditions=str(item.get("preconditions", "")),
                    expected_result=str(item.get("expected_result", "")),
                    assertions=item.get("assertions") or [],
                ),
            )
            created.append({"id": c.id, "title": c.title, "case_type": c.case_type})
        return created
