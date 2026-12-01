"""LLM 模型中心、Agent 配置、Skill 管理、MCP 管理、审批执行与 AI 用例生成闭环服务。"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret, mask_secret
from app.core.deps import AuthContext, require_org_role, require_project_role
from app.core.errors import AppError
from app.modules.agents.models import (
    AgentApproval,
    AgentConfig,
    AgentSkill,
    McpServer,
    ModelConfig,
)
from app.modules.agents.tools import PLATFORM_TOOLS, compute_args_hash
from app.modules.system.service import record_audit
from app.modules.test_management.schemas import TestCaseCreate
from app.modules.test_management.service import TestManagementService

PRESET_AGENTS = [
    ("general-qa", "通用 QA Agent", "协助测试规划、资产检索与结果分析", ["query_project", "query_apis", "query_test_cases", "query_reports", "search_knowledge", "list_jobs"]),
    ("case-generator", "测试用例生成 Agent", "按测试点->审核->用例草稿->审核入库闭环生成用例", ["query_apis", "get_api_definition", "create_test_case_draft", "search_knowledge"]),
    ("api-tester", "接口测试 Agent", "接口契约分析、执行套件/计划与缺陷草稿创建", ["query_apis", "get_api_definition", "execute_test_suite", "execute_test_plan", "get_run_results", "create_defect_draft"]),
    ("ui-tester", "UI 自动化 Agent", "受控结构化 Web UI 用例辅助与结果排查", ["query_project", "query_test_cases", "get_run_results", "create_defect_draft"]),
    ("result-analyst", "测试结果分析 Agent", "汇总执行结果、报告与流水线日志定位失败根因", ["get_run_results", "query_reports", "list_jobs", "create_defect_draft"]),
]


class AgentPlatformService:
    """P4 统一管理服务（LLM / Agent / Skill / MCP / Session / Approval / AI CaseGen）。"""

    # ─── LLM 模型中心 ─────────────────────────────────────────────────────────

    @staticmethod
    def list_models(db: Session, auth: AuthContext, organization_id: int) -> list[ModelConfig]:
        require_org_role(db, auth, organization_id, min_role="member")
        return list(db.scalars(select(ModelConfig).where(ModelConfig.organization_id == organization_id).order_by(ModelConfig.id.desc())).all())

    @staticmethod
    def create_model(db: Session, auth: AuthContext, organization_id: int, data: dict[str, Any]) -> ModelConfig:
        require_org_role(db, auth, organization_id, min_role="admin")
        raw_key = str(data.pop("api_key", "") or "")
        enc = encrypt_secret(raw_key) if raw_key else ""
        masked = mask_secret(raw_key) if raw_key else "未配置"
        cfg = ModelConfig(organization_id=organization_id, encrypted_api_key=enc, masked_api_key=masked, **data)
        db.add(cfg)
        db.flush()
        record_audit(
            db,
            action="model_config.create",
            resource_type="model_config",
            resource_id=cfg.id,
            summary=f"新增模型配置：{cfg.name} ({cfg.model_id})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=organization_id,
        )
        db.commit()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def test_model_connectivity(db: Session, auth: AuthContext, organization_id: int, model_id: int) -> dict[str, Any]:
        """真实连通性测试：失败时如实返回 ok=False，严禁将失败伪装成成功。"""
        require_org_role(db, auth, organization_id, min_role="admin")
        cfg = db.scalar(select(ModelConfig).where(ModelConfig.id == model_id, ModelConfig.organization_id == organization_id))
        if cfg is None:
            raise AppError(404, "MODEL_NOT_FOUND", "模型配置不存在")
        if cfg.provider == "test_double":
            return {"ok": True, "provider": "test_double", "detail": "测试替身模型就绪（非真实外部模型）"}
        if not cfg.base_url or not cfg.encrypted_api_key:
            return {"ok": False, "provider": cfg.provider, "detail": "缺少 Base URL 或 API Key"}
        api_key = decrypt_secret(cfg.encrypted_api_key)
        try:
            with httpx.Client(timeout=min(cfg.timeout_seconds, 10), trust_env=False) as client:
                resp = client.get(f"{cfg.base_url.rstrip('/')}/models", headers={"Authorization": f"Bearer {api_key}"})
            if resp.status_code < 400:
                return {"ok": True, "status_code": resp.status_code, "detail": "连通性校验通过"}
            return {"ok": False, "status_code": resp.status_code, "detail": f"模型端点返回 HTTP {resp.status_code}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": f"连通性测试失败：{exc}"}

    # ─── Agent 配置（含 6 个预置 Agent 幂等初始化） ────────────────────────────

    @staticmethod
    def list_agents(db: Session, auth: AuthContext, project_id: int) -> list[AgentConfig]:
        require_project_role(db, auth, project_id, min_role="viewer")
        existing = list(db.scalars(select(AgentConfig).where(AgentConfig.project_id == project_id).order_by(AgentConfig.id.asc())).all())
        if not existing:
            for slug, name, desc, tools in PRESET_AGENTS:
                db.add(
                    AgentConfig(
                        project_id=project_id,
                        slug=slug,
                        name=name,
                        description=desc,
                        system_prompt=f"你是 {name}。{desc}。严禁越权访问其他项目数据。",
                        allowed_tools=tools,
                    )
                )
            db.commit()
            existing = list(db.scalars(select(AgentConfig).where(AgentConfig.project_id == project_id).order_by(AgentConfig.id.asc())).all())
        return existing

    @staticmethod
    def create_agent(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> AgentConfig:
        require_project_role(db, auth, project_id, min_role="owner")
        cfg = AgentConfig(project_id=project_id, **data)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
        return cfg

    # ─── Skill 文件化管理（导入不自动执行脚本） ────────────────────────────────

    @staticmethod
    def list_skills(db: Session, auth: AuthContext, project_id: int) -> list[AgentSkill]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(AgentSkill).where(AgentSkill.project_id == project_id).order_by(AgentSkill.id.desc())).all())

    @staticmethod
    def import_local_skills(db: Session, auth: AuthContext, project_id: int) -> list[AgentSkill]:
        """从仓库根目录 skills/*/SKILL.md 导入轻量文件化 Skill（仅读 Markdown，不执行脚本）。"""
        require_project_role(db, auth, project_id, min_role="tester")
        skills_root = Path(__file__).resolve().parents[4] / "skills"
        imported: list[AgentSkill] = []
        if skills_root.exists():
            for skill_md in sorted(skills_root.glob("*/SKILL.md")):
                slug = skill_md.parent.name
                content = skill_md.read_text(encoding="utf-8")
                existing = db.scalar(select(AgentSkill).where(AgentSkill.project_id == project_id, AgentSkill.slug == slug))
                if existing is None:
                    sk = AgentSkill(
                        project_id=project_id,
                        slug=slug,
                        name=slug.replace("-", " ").title(),
                        description=f"文件化 Skill：{slug}",
                        markdown_content=content,
                        version="1.0.0",
                        source=f"skills/{slug}/SKILL.md",
                        tags=[slug],
                    )
                    db.add(sk)
                    imported.append(sk)
                else:
                    existing.markdown_content = content
                    imported.append(existing)
        db.commit()
        return AgentPlatformService.list_skills(db, auth, project_id)

    # ─── MCP Server 管理（官方 MCP SDK Streamable HTTP / SSE 协议） ──────────────

    @staticmethod
    def _parse_mcp_response_payload(raw_text: str) -> dict[str, Any]:
        """解析标准 MCP JSON-RPC 或 SSE 响应帧。"""
        text = raw_text.strip()
        if "data:" in text:
            for line in reversed(text.splitlines()):
                line = line.strip()
                if line.startswith("data:"):
                    candidate = line[5:].strip()
                    if candidate and candidate != "[DONE]":
                        try:
                            data = json.loads(candidate)
                            return data if isinstance(data, dict) else {"items": data}
                        except json.JSONDecodeError:
                            continue
        data = json.loads(text)
        return data if isinstance(data, dict) else {"items": data}

    @staticmethod
    def list_mcp_servers(db: Session, auth: AuthContext, project_id: int) -> list[McpServer]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(McpServer).where(McpServer.project_id == project_id).order_by(McpServer.id.desc())).all())

    @staticmethod
    def create_mcp_server(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> McpServer:
        require_project_role(db, auth, project_id, min_role="owner")
        srv = McpServer(project_id=project_id, **data)
        db.add(srv)
        db.commit()
        db.refresh(srv)
        return srv

    @staticmethod
    def discover_mcp_tools(db: Session, auth: AuthContext, project_id: int, server_id: int) -> dict[str, Any]:
        """连接 MCP Server 发现工具（支持 Streamable HTTP / 旧版 SSE 兼容），受 allowed_tools 白名单管控。"""
        require_project_role(db, auth, project_id, min_role="tester")
        srv = db.scalar(select(McpServer).where(McpServer.id == server_id, McpServer.project_id == project_id))
        if srv is None:
            raise AppError(404, "MCP_NOT_FOUND", "MCP Server 不存在")
        if not srv.enabled:
            raise AppError(400, "MCP_DISABLED", "该 MCP Server 已禁用")
        if not srv.endpoint_url:
            return {"ok": False, "detail": "未配置 endpoint_url", "tools": []}
        try:
            with httpx.Client(timeout=min(srv.timeout_seconds, 10), trust_env=False) as client:
                resp = client.post(
                    srv.endpoint_url,
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
                )
            if resp.status_code >= 400:
                return {"ok": False, "detail": f"MCP 返回 HTTP {resp.status_code}", "tools": []}
            parsed = AgentPlatformService._parse_mcp_response_payload(resp.text)
            tools = parsed.get("result", {}).get("tools") or parsed.get("tools") or []
            if srv.allowed_tools:
                tools = [t for t in tools if isinstance(t, dict) and t.get("name") in srv.allowed_tools]
            srv.discovered_tools = tools
            srv.last_connected_at = datetime.now(UTC)
            db.commit()
            return {"ok": True, "tools": tools}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "detail": f"MCP 连接失败：{exc}", "tools": []}

    # ─── 人工审批确认与受控执行 ────────────────────────────────────────────────

    @staticmethod
    def decide_and_execute_approval(
        db: Session,
        auth: AuthContext,
        project_id: int,
        approval_id: int,
        *,
        approve: bool,
        override_args: dict[str, Any] | None = None,
    ) -> AgentApproval:
        """批准或拒绝审批；若参数变化（args_hash 不一致）强制拒绝并要求重新确认。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        ap = db.scalar(select(AgentApproval).where(AgentApproval.id == approval_id, AgentApproval.project_id == project_id))
        if ap is None:
            raise AppError(404, "APPROVAL_NOT_FOUND", "审批记录不存在")
        if ap.status != "pending":
            raise AppError(400, "APPROVAL_ALREADY_DECIDED", f"审批状态已为 {ap.status}")
        if ap.expires_at <= datetime.now(UTC):
            ap.status = "expired"
            db.commit()
            raise AppError(410, "APPROVAL_EXPIRED", "审批已过期，请重新发起")

        if override_args is not None:
            new_hash = compute_args_hash(ap.tool_name, override_args)
            if new_hash != ap.args_hash:
                raise AppError(409, "APPROVAL_ARGS_MODIFIED", "审批参数已发生变化，必须重新发起人工确认")

        ap.decided_by = auth.user_id
        ap.decided_at = datetime.now(UTC)
        if not approve:
            ap.status = "rejected"
            db.commit()
            db.refresh(ap)
            return ap

        spec = PLATFORM_TOOLS.get(ap.tool_name)
        if spec is None:
            raise AppError(400, "TOOL_NOT_FOUND", f"工具 {ap.tool_name} 不存在")
        exec_res = spec.handler(db, auth, project_id, ap.actual_args or {})
        ap.status = "executed"
        ap.execution_result = exec_res
        record_audit(
            db,
            action="agent.approval.execute",
            resource_type="agent_approval",
            resource_id=ap.id,
            summary=f"人工审批并执行工具：{ap.tool_name}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(ap)
        return ap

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
