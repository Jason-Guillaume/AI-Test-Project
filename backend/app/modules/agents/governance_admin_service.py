"""Agent 平台管理生命周期扩展服务：模型引用/删除、MCP 删除/调试策略、Skill 预览导入/引用/删除与工具日志分页。"""
from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_org_role, require_project_role
from app.core.errors import AppError
from app.modules.agents.models import (
    AgentApproval,
    AgentConfig,
    AgentSession,
    AgentSkill,
    McpServer,
    ModelConfig,
    ModelProvider,
    ToolExecutionLog,
)
from app.modules.agents.skill_manager import SCRIPT_EXTENSIONS, parse_skill_markdown
from app.modules.agents.workspace_models import AgentConfigRevision, AgentTeam
from app.modules.knowledge.models import KnowledgeBase
from app.modules.projects.models import Project
from app.modules.system.service import record_audit

BINARY_EXEC_EXTS = {".exe", ".dll", ".so", ".dylib", ".bin", ".elf", ".com", ".msi"}
MAX_ZIP_ENTRIES = 500
MAX_ZIP_UNCOMPRESSED = 20 * 1024 * 1024


def _is_unsafe_archive_path(raw_path: str) -> bool:
    if not raw_path or "\x00" in raw_path or "\\" in raw_path:
        return True
    if raw_path.startswith("/") or (len(raw_path) >= 2 and raw_path[1] == ":"):
        return True
    return ".." in PurePosixPath(raw_path).parts


def _sanitize_skill_resources(raw: dict[str, Any] | None) -> dict[str, Any]:
    data = dict(raw or {})
    files = [{**f, "executable": False} for f in (data.get("files") or []) if isinstance(f, dict)]
    return {"references": dict(data.get("references") or {}), "files": files, "scripts_executable": False}


# ─── 模型与供应商引用检查及安全删除 ───────────────────────────────────────────


def delete_provider(db: Session, auth: AuthContext, organization_id: int, provider_id: int, *, force: bool = False) -> dict[str, Any]:
    require_org_role(db, auth, organization_id, min_role="admin")
    provider = db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id, ModelProvider.organization_id == organization_id))
    if provider is None:
        raise AppError(404, "PROVIDER_NOT_FOUND", "模型供应商不存在")
    bound = list(db.scalars(select(ModelConfig).where(ModelConfig.organization_id == organization_id, ModelConfig.provider_id == provider_id)).all())
    active_bound = [m for m in bound if m.is_active]
    if active_bound and not force:
        raise AppError(409, "PROVIDER_IN_USE", f"供应商「{provider.name}」正被 {len(active_bound)} 个启用模型引用", details={"models": [{"id": m.id, "name": m.name, "model_id": m.model_id, "is_active": m.is_active} for m in active_bound]})
    name = provider.name
    db.delete(provider)
    record_audit(db, action="model_provider.delete", resource_type="model_provider", resource_id=provider_id, summary=f"删除模型供应商：{name}", actor_user_id=auth.user_id, actor_username=auth.username, organization_id=organization_id)
    db.commit()
    return {"deleted": True, "provider_id": provider_id, "detached_models": len(bound)}


def _collect_model_references(db: Session, organization_id: int, model_id: int) -> dict[str, Any]:
    proj_ids = list(db.scalars(select(Project.id).where(Project.organization_id == organization_id)).all())
    agent_items, team_items, kb_items = [], [], []
    if proj_ids:
        for a in db.scalars(select(AgentConfig).where(AgentConfig.project_id.in_(proj_ids), AgentConfig.deleted_at.is_(None), or_(AgentConfig.default_model_id == model_id, AgentConfig.fallback_model_id == model_id))).all():
            fields = [f for f, v in (("default_model_id", a.default_model_id), ("fallback_model_id", a.fallback_model_id)) if v == model_id]
            agent_items.append({"id": a.id, "project_id": a.project_id, "name": a.name, "enabled": a.enabled, "fields": fields})
        for t in db.scalars(select(AgentTeam).where(AgentTeam.project_id.in_(proj_ids), AgentTeam.deleted_at.is_(None))).all():
            roles = [r for r, p in (t.role_model_policies_json or {}).items() if (p.get("model_id") if isinstance(p, dict) else p) == model_id]
            if roles:
                team_items.append({"id": t.id, "project_id": t.project_id, "name": t.name, "enabled": t.enabled, "roles": roles})
        for kb in db.scalars(select(KnowledgeBase).where(KnowledgeBase.project_id.in_(proj_ids), KnowledgeBase.deleted_at.is_(None), or_(KnowledgeBase.embedding_model_id == model_id, KnowledgeBase.rerank_model_id == model_id, KnowledgeBase.active_embedding_model_id == model_id))).all():
            fields = [f for f, v in (("embedding_model_id", kb.embedding_model_id), ("rerank_model_id", kb.rerank_model_id), ("active_embedding_model_id", kb.active_embedding_model_id)) if v == model_id]
            kb_items.append({"id": kb.id, "project_id": kb.project_id, "name": kb.name, "fields": fields})
    fb_items = [{"id": m.id, "name": m.name, "is_active": m.is_active} for m in db.scalars(select(ModelConfig).where(ModelConfig.organization_id == organization_id, ModelConfig.fallback_model_id == model_id, ModelConfig.id != model_id)).all()]
    active_cnt = sum(1 for a in agent_items if a["enabled"]) + sum(1 for t in team_items if t["enabled"]) + len(kb_items) + sum(1 for m in fb_items if m["is_active"])
    total = len(agent_items) + len(team_items) + len(kb_items) + len(fb_items)
    return {"total_references": total, "active_references_count": active_cnt, "has_active_references": active_cnt > 0, "agents": {"count": len(agent_items), "items": agent_items}, "teams": {"count": len(team_items), "items": team_items}, "knowledge_bases": {"count": len(kb_items), "items": kb_items}, "fallback_models": {"count": len(fb_items), "items": fb_items}}


def get_model_references(db: Session, auth: AuthContext, organization_id: int, model_id: int) -> dict[str, Any]:
    require_org_role(db, auth, organization_id, min_role="member")
    cfg = db.scalar(select(ModelConfig).where(ModelConfig.id == model_id, ModelConfig.organization_id == organization_id))
    if cfg is None:
        raise AppError(404, "MODEL_NOT_FOUND", "模型配置不存在")
    return {"model_id": cfg.id, "model_name": cfg.name, "is_active": cfg.is_active, **_collect_model_references(db, organization_id, model_id)}


def _rebind_model_refs(db: Session, organization_id: int, model_id: int, replacement_id: int | None) -> None:
    proj_ids = list(db.scalars(select(Project.id).where(Project.organization_id == organization_id)).all())
    if proj_ids:
        for a in db.scalars(select(AgentConfig).where(AgentConfig.project_id.in_(proj_ids), or_(AgentConfig.default_model_id == model_id, AgentConfig.fallback_model_id == model_id))).all():
            if a.default_model_id == model_id:
                a.default_model_id = replacement_id
            if a.fallback_model_id == model_id:
                a.fallback_model_id = replacement_id
        for t in db.scalars(select(AgentTeam).where(AgentTeam.project_id.in_(proj_ids))).all():
            policies = dict(t.role_model_policies_json or {})
            changed = False
            for role, pol in list(policies.items()):
                if isinstance(pol, dict) and pol.get("model_id") == model_id:
                    changed = True
                    policies[role] = {**pol, "model_id": replacement_id} if replacement_id is not None else {k: v for k, v in pol.items() if k != "model_id"}
                elif pol == model_id:
                    changed = True
                    if replacement_id is not None:
                        policies[role] = replacement_id
                    else:
                        policies.pop(role, None)
            if changed:
                t.role_model_policies_json = policies
        for kb in db.scalars(select(KnowledgeBase).where(KnowledgeBase.project_id.in_(proj_ids), or_(KnowledgeBase.embedding_model_id == model_id, KnowledgeBase.rerank_model_id == model_id))).all():
            if kb.embedding_model_id == model_id:
                kb.embedding_model_id = replacement_id
            if kb.rerank_model_id == model_id:
                kb.rerank_model_id = replacement_id
    for m in db.scalars(select(ModelConfig).where(ModelConfig.organization_id == organization_id, ModelConfig.fallback_model_id == model_id)).all():
        m.fallback_model_id = replacement_id


def delete_model(db: Session, auth: AuthContext, organization_id: int, model_id: int, *, replacement_model_id: int | None = None, force: bool = False, archive: bool = False) -> dict[str, Any]:
    require_org_role(db, auth, organization_id, min_role="admin")
    cfg = db.scalar(select(ModelConfig).where(ModelConfig.id == model_id, ModelConfig.organization_id == organization_id))
    if cfg is None:
        raise AppError(404, "MODEL_NOT_FOUND", "模型配置不存在")
    refs = _collect_model_references(db, organization_id, model_id)
    if replacement_model_id is not None:
        if replacement_model_id == model_id:
            raise AppError(400, "INVALID_REPLACEMENT_MODEL", "替代模型不能指向自身")
        rep = db.scalar(select(ModelConfig).where(ModelConfig.id == replacement_model_id, ModelConfig.organization_id == organization_id))
        if rep is None or not rep.is_active:
            raise AppError(404, "REPLACEMENT_MODEL_NOT_FOUND", "指定的替代模型不存在或未启用")
        if rep.model_kind != cfg.model_kind:
            raise AppError(400, "MODEL_KIND_MISMATCH", f"替代模型类型 ({rep.model_kind}) 与原模型 ({cfg.model_kind}) 不一致")
        _rebind_model_refs(db, organization_id, model_id, replacement_model_id)
    elif refs["has_active_references"] and not force:
        raise AppError(409, "MODEL_IN_USE", f"模型「{cfg.name}」正被 {refs['active_references_count']} 个活跃资源引用，请先迁移或指定 replacement_model_id / force=true", details=refs)
    elif force and refs["total_references"] > 0:
        _rebind_model_refs(db, organization_id, model_id, None)

    name = cfg.name
    if archive:
        cfg.is_active, cfg.is_default = False, False
    else:
        db.delete(cfg)
    record_audit(db, action="model_config.archive" if archive else "model_config.delete", resource_type="model_config", resource_id=model_id, summary=f"{'归档停用' if archive else '删除'}模型配置：{name}", detail={"replacement_model_id": replacement_model_id, "force": force}, actor_user_id=auth.user_id, actor_username=auth.username, organization_id=organization_id)
    db.commit()
    return {"deleted": not archive, "archived": archive, "model_id": model_id, "replaced_by": replacement_model_id, "references": refs}


# ─── MCP Server 生命周期与调试门禁 ──────────────────────────────────────────


def get_mcp_server_references(db: Session, project_id: int, server_id: int) -> list[dict[str, Any]]:
    agents = db.scalars(select(AgentConfig).where(AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None))).all()
    return [{"id": a.id, "name": a.name, "slug": a.slug, "enabled": a.enabled} for a in agents if server_id in (a.allowed_mcp_ids or [])]


def delete_mcp_server(db: Session, auth: AuthContext, project_id: int, server_id: int, *, force: bool = False) -> dict[str, Any]:
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    srv = db.scalar(select(McpServer).where(McpServer.id == server_id, McpServer.project_id == project_id))
    if srv is None:
        raise AppError(404, "MCP_NOT_FOUND", "MCP Server 不存在")
    refs = get_mcp_server_references(db, project_id, server_id)
    active_refs = [r for r in refs if r["enabled"]]
    if active_refs and not force:
        raise AppError(409, "MCP_SERVER_IN_USE", f"MCP Server「{srv.name}」正被 {len(active_refs)} 个启用 Agent 引用，请先解绑或使用 force=true", details={"agents": active_refs})
    if force and refs:
        for a in db.scalars(select(AgentConfig).where(AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None))).all():
            if server_id in (a.allowed_mcp_ids or []):
                a.allowed_mcp_ids = [mid for mid in a.allowed_mcp_ids if mid != server_id]
    name = srv.name
    db.delete(srv)
    record_audit(db, action="mcp_server.delete", resource_type="mcp_server", resource_id=server_id, summary=f"删除 MCP Server：{name}", actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id)
    db.commit()
    return {"deleted": True, "server_id": server_id, "references": refs}


def validate_mcp_debug_policy(
    db: Session, auth: AuthContext, project_id: int, srv: McpServer, tool_name: str, role: str, *, approval_id: int | None, confirm_side_effect: bool
) -> dict[str, Any]:
    """校验 MCP 工具调试的只读/副作用与人工审批安全门禁。"""
    tool_meta = next((t for t in (srv.discovered_tools or []) if isinstance(t, dict) and t.get("name") == tool_name), None)
    ann, pol = (tool_meta or {}).get("annotations") or {}, (srv.tool_policies_json or {}).get(tool_name) or {}
    is_readonly = bool(pol.get("read_only") or ann.get("readOnlyHint") is True) and not bool(ann.get("destructiveHint")) and not bool(pol.get("has_side_effects"))
    requires_approval = bool(pol.get("requires_approval") or ann.get("destructiveHint") is True)
    has_approval = False
    if approval_id is not None:
        ap = db.scalar(select(AgentApproval).where(AgentApproval.id == approval_id, AgentApproval.project_id == project_id, AgentApproval.tool_name == tool_name, AgentApproval.status == "approved"))
        if ap is None or (ap.mcp_server_id is not None and ap.mcp_server_id != srv.id):
            raise AppError(403, "MCP_DEBUG_APPROVAL_INVALID", "关联的审批单不存在或未通过批准")
        has_approval = True
    if not is_readonly and role != "owner" and not auth.is_admin and not has_approval:
        raise AppError(403, "MCP_DEBUG_SIDE_EFFECT_DENIED", f"MCP 工具 {tool_name} 非只读或具有副作用，仅项目维护者/管理员或持有效审批单可调试")
    if requires_approval and not has_approval and not confirm_side_effect:
        raise AppError(403, "MCP_DEBUG_APPROVAL_REQUIRED", f"MCP 工具 {tool_name} 标记为需审批或高危操作，请提供已批准的 approval_id 或确认 confirm_side_effect=true")
    return {"read_only": is_readonly, "requires_approval": requires_approval, "input_schema": (tool_meta or {}).get("inputSchema")}


# ─── Skill 导入校验预览、引用、用量与删除 ─────────────────────────────────────


def _extract_skills_from_zip(raw_bytes: bytes, errors: list[str], warnings: list[str], unauth: list[str], scripts: list[str]) -> list[dict[str, Any]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile:
        errors.append("无效的 Zip 压缩包文件")
        return []
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES or sum(max(i.file_size, 0) for i in infos) > MAX_ZIP_UNCOMPRESSED:
        errors.append("压缩包条目数或解压后体积超过安全上限")
        return []
    grouped: dict[str, dict[str, Any]] = {}
    for info in infos:
        if info.is_dir():
            continue
        if _is_unsafe_archive_path(info.filename) or ((info.external_attr >> 16) & 0o170000) == 0o120000:
            errors.append(f"检测到不安全压缩包路径或符号链接：{info.filename}")
            continue
        parts = PurePosixPath(info.filename).parts
        root, rel = (parts[0], "/".join(parts[1:])) if len(parts) > 1 else ("imported-skill", parts[0])
        grp = grouped.setdefault(root, {"skill_md": None, "references": {}, "files": []})
        ext = PurePosixPath(rel).suffix.lower()
        is_script = ext in SCRIPT_EXTENSIONS or rel.startswith("scripts/")
        if ext in BINARY_EXEC_EXTS or (is_script and bool((info.external_attr >> 16) & 0o111)):
            unauth.append(info.filename)
            errors.append(f"检测到未授权的可执行脚本或二进制文件：{info.filename}")
            continue
        if is_script:
            scripts.append(info.filename)
            warnings.append(f"脚本文件 {info.filename} 将强制锁定为只读元数据（executable=False）")
        grp["files"].append({"path": rel, "size_bytes": info.file_size, "is_script": is_script, "executable": False})
        if rel == "SKILL.md":
            grp["skill_md"] = zf.read(info.filename).decode("utf-8", errors="replace")
        elif not is_script and ext in {".md", ".txt", ".json", ".yaml", ".yml"} and info.file_size <= 32768:
            grp["references"][rel] = zf.read(info.filename).decode("utf-8", errors="replace")
    out = [{**parse_skill_markdown(g["skill_md"], k)[0], "markdown_content": parse_skill_markdown(g["skill_md"], k)[1], "resources_json": {"references": g["references"], "files": g["files"], "scripts_executable": False}, "enabled": True} for k, g in grouped.items() if g["skill_md"]]
    if not out and not errors:
        errors.append("压缩包中未发现有效的 SKILL.md 定义文件")
    return out


def _validate_bundle_items(items: list[Any], errors: list[str], warnings: list[str], unauth: list[str], scripts: list[str]) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict) or not item.get("slug"):
            errors.append(f"第 {idx + 1} 个 Skill 条目缺少 slug")
            continue
        res = item.get("resources_json") if isinstance(item.get("resources_json"), dict) else {}
        if res.get("scripts_executable") is True:
            unauth.append(f"{item['slug']}:scripts_executable")
            errors.append(f"Skill「{item['slug']}」包含未授权的 scripts_executable=True 声明")
        for f in res.get("files") or []:
            if not isinstance(f, dict):
                continue
            fp = str(f.get("path") or "")
            if _is_unsafe_archive_path(fp):
                errors.append(f"Skill「{item['slug']}」包含不安全文件路径：{fp}")
            ext = PurePosixPath(fp).suffix.lower()
            if f.get("executable") is True or ext in BINARY_EXEC_EXTS:
                unauth.append(f"{item['slug']}:{fp}")
                errors.append(f"Skill「{item['slug']}」包含未授权可执行脚本：{fp}")
            elif f.get("is_script") or ext in SCRIPT_EXTENSIONS or fp.startswith("scripts/"):
                scripts.append(f"{item['slug']}:{fp}")
                warnings.append(f"脚本 {fp} 导入后将强制锁定为不可执行")
        for rp in (res.get("references") or {}).keys():
            if _is_unsafe_archive_path(str(rp)):
                errors.append(f"Skill「{item['slug']}」包含不安全参考文档路径：{rp}")
        parsed.append(item)
    return parsed


def preview_skills_import(
    db: Session, auth: AuthContext, project_id: int, *, raw_bytes: bytes | None = None, filename: str | None = None, bundle: dict[str, Any] | None = None, conflict_strategy: str = "skip", max_archive_bytes: int = 5 * 1024 * 1024
) -> dict[str, Any]:
    require_project_role(db, auth, project_id, min_role="owner")
    if conflict_strategy not in {"skip", "overwrite"}:
        raise AppError(422, "INVALID_CONFLICT_STRATEGY", "conflict_strategy 仅支持 skip 或 overwrite")
    errors: list[str] = []
    warnings: list[str] = []
    unauth: list[str] = []
    scripts: list[str] = []
    items: list[dict[str, Any]] = []

    if raw_bytes is not None:
        if len(raw_bytes) > max_archive_bytes:
            errors.append(f"导入包体积 ({len(raw_bytes)} 字节) 超过上限 ({max_archive_bytes} 字节)")
        elif filename and _is_unsafe_archive_path(PurePosixPath(filename).name):
            errors.append(f"非法文件名：{filename}")
        elif (filename or "").lower().endswith(".zip") or raw_bytes[:2] == b"PK":
            items = _extract_skills_from_zip(raw_bytes, errors, warnings, unauth, scripts)
        elif (filename or "").lower().endswith(".md"):
            meta, body = parse_skill_markdown(raw_bytes.decode("utf-8", errors="replace"), PurePosixPath(filename or "skill.md").stem.lower().replace("_", "-"))
            items = [{**meta, "markdown_content": body, "resources_json": _sanitize_skill_resources(None), "enabled": True}]
        else:
            try:
                loaded = json.loads(raw_bytes.decode("utf-8"))
                items = _validate_bundle_items(loaded.get("skills") or ([loaded] if loaded.get("slug") else []), errors, warnings, unauth, scripts)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"解析 Skill 导入文件失败：{exc}")
    elif bundle is not None:
        if len(json.dumps(bundle, ensure_ascii=False).encode("utf-8")) > max_archive_bytes:
            errors.append(f"JSON 包体积超过上限 ({max_archive_bytes} 字节)")
        else:
            items = _validate_bundle_items(bundle.get("skills") or ([bundle] if bundle.get("slug") else []), errors, warnings, unauth, scripts)
    else:
        errors.append("请提供有效的 Skill 导入文件或 JSON 包")

    existing_map = {s.slug: s for s in db.scalars(select(AgentSkill).where(AgentSkill.project_id == project_id)).all()}
    preview_items, counts = [], {"create": 0, "overwrite": 0, "skip": 0}
    for it in items:
        slug = str(it["slug"]).strip()
        ex = existing_map.get(slug)
        action = ("skip" if conflict_strategy == "skip" else "overwrite") if ex else "create"
        counts[action] += 1
        preview_items.append({"slug": slug, "name": str(it.get("name") or slug), "version": str(it.get("version") or "1.0.0"), "conflict": ex is not None, "existing_version": ex.version if ex else None, "action": action})
    return {
        "valid": not errors and len(preview_items) > 0, "conflict_strategy": conflict_strategy,
        "errors": errors, "warnings": warnings, "unauthorized_scripts": unauth, "detected_scripts": scripts,
        "summary": {"total": len(preview_items), "create_count": counts["create"], "overwrite_count": counts["overwrite"], "skip_count": counts["skip"], "conflict_count": counts["overwrite"] + counts["skip"]},
        "items": preview_items, "_parsed_skills": items,
    }


def import_skills_with_policy(
    db: Session, auth: AuthContext, project_id: int, *, raw_bytes: bytes | None = None, filename: str | None = None, bundle: dict[str, Any] | None = None, conflict_strategy: str = "overwrite"
) -> list[AgentSkill]:
    preview = preview_skills_import(db, auth, project_id, raw_bytes=raw_bytes, filename=filename, bundle=bundle, conflict_strategy=conflict_strategy)
    if not preview["valid"]:
        raise AppError(422, "SKILL_IMPORT_INVALID", "；".join(preview["errors"]) or "Skill 导入校验未通过", details={k: v for k, v in preview.items() if k != "_parsed_skills"})
    for item in preview["_parsed_skills"]:
        slug = str(item["slug"]).strip()
        existing = db.scalar(select(AgentSkill).where(AgentSkill.project_id == project_id, AgentSkill.slug == slug))
        sanitized = _sanitize_skill_resources(item.get("resources_json"))
        if existing is None:
            db.add(AgentSkill(project_id=project_id, slug=slug, name=str(item.get("name") or slug), description=str(item.get("description") or ""), markdown_content=str(item.get("markdown_content") or ""), resources_json=sanitized, version=str(item.get("version") or "1.0.0"), source="import_bundle", tags=list(item.get("tags") or []), applicable_agents=list(item.get("applicable_agents") or []), allowed_roles=list(item.get("allowed_roles") or ["viewer", "tester", "owner"]), enabled=bool(item.get("enabled", True))))
        elif conflict_strategy == "overwrite":
            existing.name, existing.description = str(item.get("name") or existing.name), str(item.get("description") or existing.description)
            existing.markdown_content, existing.resources_json = str(item.get("markdown_content") or existing.markdown_content), sanitized
            existing.version, existing.tags = str(item.get("version") or existing.version), list(item.get("tags") or existing.tags)
    db.commit()
    return list(db.scalars(select(AgentSkill).where(AgentSkill.project_id == project_id).order_by(AgentSkill.id.desc())).all())


def get_skill_references(db: Session, auth: AuthContext, project_id: int, skill_id: int) -> dict[str, Any]:
    require_project_role(db, auth, project_id, min_role="viewer")
    sk = db.scalar(select(AgentSkill).where(AgentSkill.id == skill_id, AgentSkill.project_id == project_id))
    if sk is None:
        raise AppError(404, "SKILL_NOT_FOUND", "Skill 不存在")
    bound = [{"id": a.id, "name": a.name, "slug": a.slug, "enabled": a.enabled} for a in db.scalars(select(AgentConfig).where(AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None))).all() if sk.slug in (a.allowed_skills or [])]
    sessions = [s for s in db.scalars(select(AgentSession).where(AgentSession.project_id == project_id).order_by(AgentSession.id.desc())).all() if sk.slug in (s.loaded_skills or [])]
    logs = [lg for lg in db.scalars(select(ToolExecutionLog).where(ToolExecutionLog.project_id == project_id, ToolExecutionLog.tool_name == "load_skill_content").order_by(ToolExecutionLog.id.desc())).all() if isinstance(lg.args_summary, dict) and lg.args_summary.get("slug") == sk.slug]
    rev_cnt = db.scalar(select(func.count(AgentConfigRevision.id)).where(AgentConfigRevision.project_id == project_id, AgentConfigRevision.resource_type == "skill", AgentConfigRevision.resource_id == skill_id)) or 0
    return {
        "skill_id": sk.id, "slug": sk.slug, "name": sk.name, "version": sk.version,
        "agents": {"count": len(bound), "items": bound}, "can_delete": not any(a["enabled"] for a in bound),
        "usage_summary": {
            "sessions_loaded_count": len(sessions), "tool_invocation_count": len(logs), "revision_count": int(rev_cnt),
            "last_used_at": logs[0].created_at.isoformat() if logs else (sessions[0].updated_at.isoformat() if sessions else None),
            "recent_sessions": [{"id": s.id, "title": s.title, "status": s.status, "updated_at": s.updated_at.isoformat()} for s in sessions[:10]],
        },
    }


def delete_skill(db: Session, auth: AuthContext, project_id: int, skill_id: int, *, force: bool = False) -> dict[str, Any]:
    org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
    sk = db.scalar(select(AgentSkill).where(AgentSkill.id == skill_id, AgentSkill.project_id == project_id))
    if sk is None:
        raise AppError(404, "SKILL_NOT_FOUND", "Skill 不存在")
    agents = db.scalars(select(AgentConfig).where(AgentConfig.project_id == project_id, AgentConfig.deleted_at.is_(None))).all()
    bound = [{"id": a.id, "name": a.name, "slug": a.slug, "enabled": a.enabled} for a in agents if sk.slug in (a.allowed_skills or [])]
    active_bound = [a for a in bound if a["enabled"]]
    if active_bound and not force:
        raise AppError(409, "SKILL_IN_USE", f"Skill「{sk.name}」正被 {len(active_bound)} 个启用 Agent 引用，请先解绑或使用 force=true", details={"agents": active_bound})
    if force and bound:
        for a in agents:
            if sk.slug in (a.allowed_skills or []):
                a.allowed_skills = [s for s in a.allowed_skills if s != sk.slug]
    slug = sk.slug
    db.delete(sk)
    record_audit(db, action="agent_skill.delete", resource_type="agent_skill", resource_id=skill_id, summary=f"删除 Skill：{slug}", actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id)
    db.commit()
    return {"deleted": True, "skill_id": skill_id, "slug": slug}


def decode_skill_preview_payload(payload: dict[str, Any]) -> tuple[bytes | None, str | None, dict[str, Any] | None]:
    if payload.get("content") is not None:
        raw = base64.b64decode(payload["content"]) if payload.get("is_base64") else str(payload["content"]).encode("utf-8")
        return raw, payload.get("filename"), None
    return None, payload.get("filename"), payload
