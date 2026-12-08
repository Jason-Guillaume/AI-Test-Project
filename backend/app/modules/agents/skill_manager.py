"""符合 Agent Skills 开放规范的文件型 Skill 管理服务。

职责边界：
- 解析 SKILL.md（YAML Frontmatter + Markdown 正文）、参考文档（references/）与资源清单；
- 严禁每轮对话无条件加载全部 Skill 内容，提供轻量索引 + 按需加载机制；
- Skill 附带的脚本文件仅登记只读元数据（executable=False），绝不自动获得执行权限；
- 支持版本管理、启停、项目隔离、角色使用权限校验与 JSON 导入导出。
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import PROJECT_ROLE_RANK, AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.models import AgentSkill
from app.modules.agents.skill_budget_loader import (
    DEFAULT_SKILL_TOKEN_BUDGET,
    load_skill_with_budget,
    load_skills_within_budget,
    sanitize_skill_resources,
)
from app.modules.system.service import record_audit

SCRIPT_EXTENSIONS = {".py", ".sh", ".bash", ".zsh", ".js", ".ts", ".ps1", ".bat", ".rb"}
TEXT_RESOURCE_EXTENSIONS = {".md", ".txt", ".json", ".yaml", ".yml"}
MAX_RESOURCE_BYTES = 32 * 1024


def parse_skill_markdown(raw_text: str, fallback_slug: str) -> tuple[dict[str, Any], str]:
    """解析 Agent Skills 开放规范 SKILL.md 的 YAML Frontmatter 与正文内容。"""
    text = raw_text.lstrip("\ufeff")
    meta: dict[str, Any] = {}
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            try:
                loaded = yaml.safe_load(parts[1]) or {}
                if isinstance(loaded, dict):
                    meta = loaded
            except yaml.YAMLError:
                meta = {}
            body = parts[2].lstrip("\r\n")
    slug = str(meta.get("slug") or meta.get("name") or fallback_slug).strip().lower().replace(" ", "-")
    parsed_meta = {
        "slug": slug or fallback_slug,
        "name": str(meta.get("name") or fallback_slug.replace("-", " ").title()),
        "description": str(meta.get("description") or f"文件化 Skill：{fallback_slug}"),
        "version": str(meta.get("version") or "1.0.0"),
        "tags": list(meta.get("tags") or [fallback_slug]),
        "applicable_agents": list(meta.get("applicable_agents") or []),
        "allowed_roles": list(meta.get("allowed_roles") or ["viewer", "tester", "owner"]),
    }
    return parsed_meta, body


def scan_skill_directory_resources(skill_dir: Path) -> dict[str, Any]:
    """安全扫描 Skill 目录下的 references/ 与 resources/ 文件；脚本仅登记为不可执行元数据。"""
    references: dict[str, str] = {}
    files: list[dict[str, Any]] = []
    if not skill_dir.exists() or not skill_dir.is_dir():
        return {"references": references, "files": files, "scripts_executable": False}

    root_resolved = skill_dir.resolve()
    for path in sorted(skill_dir.rglob("*")):
        if not path.is_file() or path.name == "SKILL.md":
            continue
        resolved = path.resolve()
        try:
            rel = resolved.relative_to(root_resolved).as_posix()
        except ValueError:
            continue
        ext = path.suffix.lower()
        is_script = ext in SCRIPT_EXTENSIONS or rel.startswith("scripts/")
        size = path.stat().st_size
        files.append(
            {
                "path": rel,
                "size_bytes": size,
                "is_script": is_script,
                "executable": False,  # 安全红线：Skill 附带脚本不得自动获得执行权限
            }
        )
        if not is_script and ext in TEXT_RESOURCE_EXTENSIONS and size <= MAX_RESOURCE_BYTES:
            try:
                references[rel] = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
    return {"references": references, "files": files, "scripts_executable": False}


def _sanitize_resources(raw: dict[str, Any] | None) -> dict[str, Any]:
    """确保任何导入/更新的 Skill 资源均强制关闭脚本执行权限。"""
    return sanitize_skill_resources(raw)


class SkillManagerService:
    """项目级文件型 Skill 全生命周期治理服务。"""

    @staticmethod
    def list_skills(db: Session, auth: AuthContext, project_id: int) -> list[AgentSkill]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(
            db.scalars(
                select(AgentSkill).where(AgentSkill.project_id == project_id).order_by(AgentSkill.id.desc())
            ).all()
        )

    @staticmethod
    def create_skill(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> AgentSkill:
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        data["resources_json"] = _sanitize_resources(data.get("resources_json"))
        sk = AgentSkill(project_id=project_id, **data)
        db.add(sk)
        db.flush()
        record_audit(
            db,
            action="agent_skill.create",
            resource_type="agent_skill",
            resource_id=sk.id,
            summary=f"创建 Skill：{sk.slug} (v{sk.version})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(sk)
        return sk

    @staticmethod
    def update_skill(
        db: Session, auth: AuthContext, project_id: int, skill_id: int, data: dict[str, Any]
    ) -> AgentSkill:
        require_project_role(db, auth, project_id, min_role="owner")
        sk = db.scalar(select(AgentSkill).where(AgentSkill.id == skill_id, AgentSkill.project_id == project_id))
        if sk is None:
            raise AppError(404, "SKILL_NOT_FOUND", "Skill 不存在")
        if "resources_json" in data and data["resources_json"] is not None:
            data["resources_json"] = _sanitize_resources(data["resources_json"])
        for k, v in data.items():
            if v is not None:
                setattr(sk, k, v)
        db.commit()
        db.refresh(sk)
        return sk

    @staticmethod
    def import_local_skills(db: Session, auth: AuthContext, project_id: int) -> list[AgentSkill]:
        """从仓库根目录 skills/*/SKILL.md 导入符合开放规范的文件型 Skill（脚本绝不自动授权执行）。"""
        require_project_role(db, auth, project_id, min_role="owner")
        skills_root = Path(__file__).resolve().parents[4] / "skills"
        if skills_root.exists():
            for skill_md in sorted(skills_root.glob("*/SKILL.md")):
                folder_slug = skill_md.parent.name
                raw = skill_md.read_text(encoding="utf-8")
                meta, body = parse_skill_markdown(raw, folder_slug)
                resources = scan_skill_directory_resources(skill_md.parent)
                existing = db.scalar(
                    select(AgentSkill).where(AgentSkill.project_id == project_id, AgentSkill.slug == folder_slug)
                )
                if existing is None:
                    db.add(
                        AgentSkill(
                            project_id=project_id,
                            slug=folder_slug,
                            name=meta["name"],
                            description=meta["description"],
                            markdown_content=body,
                            resources_json=resources,
                            version=meta["version"],
                            source=f"skills/{folder_slug}/SKILL.md",
                            tags=meta["tags"],
                            applicable_agents=meta["applicable_agents"],
                            allowed_roles=meta["allowed_roles"],
                        )
                    )
                else:
                    existing.name = meta["name"]
                    existing.description = meta["description"]
                    existing.markdown_content = body
                    existing.resources_json = resources
                    existing.version = meta["version"]
                    existing.tags = meta["tags"]
        db.commit()
        return SkillManagerService.list_skills(db, auth, project_id)

    @staticmethod
    def export_skills_bundle(db: Session, auth: AuthContext, project_id: int) -> dict[str, Any]:
        """导出当前项目全部 Skill 为标准 JSON 包。"""
        skills = SkillManagerService.list_skills(db, auth, project_id)
        return {
            "spec_version": "agent-skills/v1",
            "project_id": project_id,
            "skills": [
                {
                    "slug": s.slug,
                    "name": s.name,
                    "description": s.description,
                    "version": s.version,
                    "markdown_content": s.markdown_content,
                    "resources_json": _sanitize_resources(s.resources_json),
                    "tags": s.tags,
                    "applicable_agents": s.applicable_agents,
                    "allowed_roles": s.allowed_roles,
                    "enabled": s.enabled,
                }
                for s in skills
            ],
        }

    @staticmethod
    def import_skills_bundle(
        db: Session, auth: AuthContext, project_id: int, bundle: dict[str, Any]
    ) -> list[AgentSkill]:
        """从标准 JSON 包导入 Skill（强制剥离任何脚本可执行标记）。"""
        require_project_role(db, auth, project_id, min_role="owner")
        items = bundle.get("skills") or []
        for item in items:
            if not isinstance(item, dict) or not item.get("slug"):
                continue
            slug = str(item["slug"]).strip()
            existing = db.scalar(
                select(AgentSkill).where(AgentSkill.project_id == project_id, AgentSkill.slug == slug)
            )
            sanitized = _sanitize_resources(item.get("resources_json"))
            if existing is None:
                db.add(
                    AgentSkill(
                        project_id=project_id,
                        slug=slug,
                        name=str(item.get("name") or slug),
                        description=str(item.get("description") or ""),
                        markdown_content=str(item.get("markdown_content") or ""),
                        resources_json=sanitized,
                        version=str(item.get("version") or "1.0.0"),
                        source="import_bundle",
                        tags=list(item.get("tags") or []),
                        applicable_agents=list(item.get("applicable_agents") or []),
                        allowed_roles=list(item.get("allowed_roles") or ["viewer", "tester", "owner"]),
                        enabled=bool(item.get("enabled", True)),
                    )
                )
            else:
                existing.name = str(item.get("name") or existing.name)
                existing.description = str(item.get("description") or existing.description)
                existing.markdown_content = str(item.get("markdown_content") or existing.markdown_content)
                existing.resources_json = sanitized
                existing.version = str(item.get("version") or existing.version)
        db.commit()
        return SkillManagerService.list_skills(db, auth, project_id)

    @staticmethod
    def check_skill_permission(skill: AgentSkill, user_project_role: str) -> bool:
        """校验用户角色是否有权使用该 Skill。"""
        allowed = skill.allowed_roles or ["viewer", "tester", "owner"]
        if user_project_role in allowed:
            return True
        user_rank = PROJECT_ROLE_RANK.get(user_project_role, 0)
        return any(user_rank >= PROJECT_ROLE_RANK.get(r, 99) for r in allowed)

    @staticmethod
    def list_skill_index(
        db: Session, project_id: int, *, user_role: str, agent_slug: str, allowed_skills: list[str]
    ) -> list[dict[str, str]]:
        """返回轻量 Skill 目录（仅名称与描述，不含正文），供 Agent 按需决定是否加载。"""
        rows = db.scalars(
            select(AgentSkill).where(AgentSkill.project_id == project_id, AgentSkill.enabled.is_(True))
        ).all()
        index: list[dict[str, str]] = []
        for sk in rows:
            if allowed_skills and sk.slug not in allowed_skills:
                continue
            if sk.applicable_agents and agent_slug not in sk.applicable_agents:
                continue
            if not SkillManagerService.check_skill_permission(sk, user_role):
                continue
            index.append({"slug": sk.slug, "name": sk.name, "version": sk.version, "description": sk.description})
        return index

    @staticmethod
    def load_skill_on_demand(
        db: Session,
        auth: AuthContext,
        project_id: int,
        slug: str,
        *,
        resource_path: str | None = None,
        max_tokens: int | None = None,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """按 Token 预算按需加载单个 Skill 正文或指定参考文档（绝不执行附带脚本，输出裁剪诊断）。"""
        _, role = require_project_role(db, auth, project_id, min_role="viewer")
        sk = db.scalar(
            select(AgentSkill).where(
                AgentSkill.project_id == project_id, AgentSkill.slug == slug, AgentSkill.enabled.is_(True)
            )
        )
        if sk is None:
            return {"error": f"当前项目下未找到已启用的 Skill: {slug}"}
        if not SkillManagerService.check_skill_permission(sk, role):
            return {"error": f"当前角色 ({role}) 无权加载 Skill: {slug}"}
        budget = DEFAULT_SKILL_TOKEN_BUDGET if max_tokens is None else max(64, int(max_tokens))
        doc, _ = load_skill_with_budget(
            sk,
            token_budget=budget,
            resource_path=resource_path,
            source="on_demand",
            on_event=on_event,
        )
        return doc

    @staticmethod
    def load_authorized_skills_for_agent(
        db: Session,
        project_id: int,
        *,
        user_role: str,
        agent_slug: str,
        requested_slugs: set[str] | list[str],
        allowed_skills: list[str] | None = None,
        token_budget: int = DEFAULT_SKILL_TOKEN_BUDGET,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """按角色/Agent 授权与显式 Token 预算加载 Skill 集合，取代静默字符截断。"""
        slugs = set(requested_slugs or [])
        if allowed_skills is not None:
            slugs = slugs.intersection(set(allowed_skills))
        if not slugs:
            if on_event is not None:
                on_event("skill.index.loaded", {"available_count": 0, "slugs": []})
            return [], {
                "total_budget": max(0, int(token_budget)),
                "tokens_used": 0,
                "budget_remaining": max(0, int(token_budget)),
                "available_count": 0,
                "loaded_slugs": [],
                "trimmed_slugs": [],
                "skipped_slugs": [],
            }
        rows = db.scalars(
            select(AgentSkill).where(
                AgentSkill.project_id == project_id,
                AgentSkill.slug.in_(slugs),
                AgentSkill.enabled.is_(True),
            )
        ).all()
        authorized = [
            skill
            for skill in rows
            if SkillManagerService.check_skill_permission(skill, user_role)
            and (not skill.applicable_agents or agent_slug in skill.applicable_agents)
        ]
        loaded, _, summary = load_skills_within_budget(
            authorized,
            total_token_budget=token_budget,
            source="pinned",
            on_event=on_event,
        )
        return loaded, summary
