"""知识中心到 SuperAgent 的安全范围交接预览服务。

核心约束：
1. 绝不在此服务中自动触发任何大模型调用，仅执行权限校验、范围钉选、漂移检测与提示词预填；
2. 严禁将整个知识库直接交给智能体，必须显式绑定具体文档及有界章节或摘录范围；
3. 严禁反向导入 `app.modules.agents`，仅输出兼容 PageContext / SuperAgentPanel 的上下文引用结构。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data
from app.modules.knowledge.integrations.schemas import (
    AgentHandoffPreviewRequest,
    AgentHandoffPreviewResponse,
    ExcerptAnchor,
    HandoffAccessMode,
    HandoffActionKey,
    HandoffContextRef,
    HandoffPinnedSection,
    HandoffPresetOut,
)
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection

MAX_DEFAULT_PINNED_SECTIONS = 8
MAX_INLINE_DOC_CHARS = 12000


@dataclass(frozen=True)
class HandoffPresetSpec:
    """知识交接动作预设定义。"""

    action_key: HandoffActionKey
    label: str
    description: str
    access_mode: HandoffAccessMode
    prompt_directive: str


HANDOFF_ACTION_PRESETS: tuple[HandoffPresetSpec, ...] = (
    HandoffPresetSpec(
        action_key="extract_test_points", label="提取测试点", access_mode="draft_generation",
        description="从选定知识范围中提炼核心功能、边界、异常与状态流转测试点草稿。",
        prompt_directive="请严格依据上述已钉选知识范围，提取结构化测试点草稿，按功能、边界、异常与权限维度分组，并标注对应章节或页码依据。",
    ),
    HandoffPresetSpec(
        action_key="generate_test_cases", label="生成测试用例", access_mode="draft_generation",
        description="基于选定章节或摘录生成可审核的测试用例草稿（前置条件、步骤与预期结果）。",
        prompt_directive="请严格依据上述已钉选知识范围，生成可审核的测试用例草稿（含前置条件、测试步骤、输入数据与预期结果），严禁编造文档未提及的接口或字段。",
    ),
    HandoffPresetSpec(
        action_key="analyze_security_risks", label="分析安全风险", access_mode="draft_generation",
        description="识别鉴权越权、敏感信息泄露、输入校验与幂等并发等潜在安全风险并给出验证建议。",
        prompt_directive="请严格依据上述已钉选知识范围，分析鉴权越权、注入、敏感数据泄露、幂等与并发风险，输出风险清单与对应安全测试验证建议。",
    ),
    HandoffPresetSpec(
        action_key="analyze_version_diff", label="分析版本差异", access_mode="read_only",
        description="聚焦当前版本与历史修订的变化点，评估受影响的业务流程与回归测试范围。",
        prompt_directive="请结合上述已钉选知识范围与版本信息，梳理关键需求或规则变更点，说明对现有测试资产的回归影响，不直接修改任何资产。",
    ),
    HandoffPresetSpec(
        action_key="check_test_coverage", label="检查测试覆盖", access_mode="read_only",
        description="对照选定知识条款排查现有测试点/用例的遗漏场景，输出只读覆盖缺口报告。",
        prompt_directive="请对照上述已钉选知识范围检查现有测试覆盖缺口，列出已覆盖与未覆盖的核心条款及优先补充建议，仅输出只读分析报告。",
    ),
    HandoffPresetSpec(
        action_key="knowledge_qa", label="针对知识问答", access_mode="read_only",
        description="围绕选定文档与章节进行有据可查的只读知识问答，引用原文位置作答。",
        prompt_directive="请仅基于上述已钉选知识范围回答我的问题，如原文未提供依据请明确说明“当前选定范围未包含相关依据”。",
    ),
)

_PRESET_BY_KEY: dict[HandoffActionKey, HandoffPresetSpec] = {
    spec.action_key: spec for spec in HANDOFF_ACTION_PRESETS
}

_ROLE_ALLOWED_MODES: dict[str, frozenset[HandoffAccessMode]] = {
    "viewer": frozenset({"read_only"}),
    "tester": frozenset({"read_only", "draft_generation"}),
    "owner": frozenset({"read_only", "draft_generation"}),
}


def _estimate_tokens(text: str) -> int:
    """保守估算中英文混合文本的 Token 数量（纯本地计算，零外部调用）。"""
    stripped = (text or "").strip()
    if not stripped:
        return 0
    return max(1, (len(stripped) + 1) // 2)


def _build_presets_for_role(role: str) -> tuple[list[HandoffPresetOut], list[HandoffActionKey]]:
    allowed_modes = _ROLE_ALLOWED_MODES.get(role, frozenset({"read_only"}))
    presets: list[HandoffPresetOut] = []
    allowed_actions: list[HandoffActionKey] = []
    for spec in HANDOFF_ACTION_PRESETS:
        is_allowed = spec.access_mode in allowed_modes
        if is_allowed:
            allowed_actions.append(spec.action_key)
        presets.append(
            HandoffPresetOut(
                action_key=spec.action_key, label=spec.label, description=spec.description,
                access_mode=spec.access_mode, allowed=is_allowed,
                disabled_reason="" if is_allowed else "当前项目角色仅支持只读交接动作，需要 tester 及以上权限",
            )
        )
    return presets, allowed_actions


def _resolve_pinned_sections(
    db: Session, *, project_id: int, doc: KnowledgeDocument, requested_ids: list[int], has_excerpt: bool
) -> tuple[list[KnowledgeSection], list[KnowledgeSection], str]:
    """解析并校验文档当前版本的活跃章节与投影修订号。"""
    active_rows = list(
        db.scalars(
            select(KnowledgeSection)
            .where(
                KnowledgeSection.project_id == project_id,
                KnowledgeSection.document_id == doc.id,
                KnowledgeSection.document_version == doc.current_version,
                KnowledgeSection.is_active.is_(True),
            )
            .order_by(KnowledgeSection.ordinal.asc(), KnowledgeSection.id.asc())
        ).all()
    )
    proj_rev = active_rows[0].projection_revision if active_rows else f"doc:{(doc.content_hash or 'none')[:16]}"
    dedup_ids = list(dict.fromkeys(requested_ids))
    if dedup_ids:
        active_by_id = {sec.id: sec for sec in active_rows}
        missing = [sid for sid in dedup_ids if sid not in active_by_id]
        if missing:
            raise AppError(
                422, "HANDOFF_INVALID_SECTIONS",
                f"所选章节不存在、已退役或不属于当前文档最新版本（ID: {', '.join(str(x) for x in missing)}）",
            )
        return [active_by_id[sid] for sid in dedup_ids], active_rows, proj_rev
    if has_excerpt:
        return [], active_rows, proj_rev
    return active_rows[:MAX_DEFAULT_PINNED_SECTIONS], active_rows, proj_rev


def _verify_canonical_excerpt(
    anchor: ExcerptAnchor | None, *, candidate_sections: list[KnowledgeSection],
    has_explicit_sections: bool, scope_drifted: bool,
) -> tuple[str, str]:
    """按服务端规范化块坐标（unicode_codepoint_v1）与 SHA-256 核验摘录，绝不信任客户端原文。"""
    if anchor is None:
        return "", ""
    block_id = (anchor.block_id or "").strip()
    if not block_id:
        raise AppError(422, "HANDOFF_EXCERPT_MISMATCH", "原文摘录锚点缺少 block_id，无法执行服务端核验")
    if not any(bool(sec.blocks_json) for sec in candidate_sections):
        if not has_explicit_sections and scope_drifted:
            return "", ""
        raise AppError(422, "HANDOFF_EXCERPT_MISMATCH", "目标章节缺少规范化原文块投影，无法核验摘录锚点")
    target_block = next(
        (b for sec in candidate_sections for b in (sec.blocks_json or []) if str(b.get("block_id") or "") == block_id),
        None,
    )
    if target_block is None:
        raise AppError(422, "HANDOFF_EXCERPT_MISMATCH", f"原文块 {block_id} 不存在于已授权章节中")
    block_text = str(target_block.get("text") or "")
    s_off = 0 if anchor.start_offset is None else anchor.start_offset
    e_off = len(block_text) if anchor.end_offset is None else anchor.end_offset
    if s_off < 0 or e_off < s_off or e_off > len(block_text):
        raise AppError(422, "HANDOFF_EXCERPT_MISMATCH", "摘录偏移量超出规范化原文块 Unicode 码点范围")
    canonical_slice = block_text[s_off:e_off]
    canonical_hash = hashlib.sha256(canonical_slice.encode("utf-8")).hexdigest()
    expected_hash = (anchor.excerpt_hash or "").strip()
    if expected_hash and expected_hash != canonical_hash:
        raise AppError(422, "HANDOFF_EXCERPT_MISMATCH", "原文摘录哈希与服务端规范化原文不匹配，已拒绝篡改内容")
    if anchor.excerpt_text and anchor.excerpt_text != canonical_slice:
        raise AppError(422, "HANDOFF_EXCERPT_MISMATCH", "客户端摘录文本与服务端规范化原文不一致，已拒绝篡改内容")
    return canonical_slice, canonical_hash


def validate_handoff_action_permission(role: str, action_key: str) -> HandoffPresetSpec:
    """校验项目角色是否具备执行指定交接动作的权限（viewer 仅限只读动作）。"""
    preset = _PRESET_BY_KEY.get(action_key)  # type: ignore[arg-type]
    if preset is None:
        raise AppError(422, "HANDOFF_ACTION_INVALID", f"不支持的知识交接动作：{action_key}")
    allowed_modes = _ROLE_ALLOWED_MODES.get(role, frozenset({"read_only"}))
    if preset.access_mode not in allowed_modes:
        raise AppError(
            403,
            "HANDOFF_ACTION_FORBIDDEN",
            f"当前项目角色（{role}）仅支持只读交接动作，无权执行「{preset.label}」",
        )
    return preset


def compute_handoff_manifest_digest(
    *, project_id: int, document_id: int, document_version: int,
    projection_revision: str, section_ids: list[int], verified_excerpt_hash: str = "", action_key: str,
) -> str:
    """计算确定性交接范围清单摘要（kc-handoff.v1:<sha256[:24]>），供预览与执行端共享校验。"""
    payload = {
        "project_id": int(project_id), "document_id": int(document_id),
        "document_version": int(document_version), "projection_revision": str(projection_revision),
        "section_ids": [int(s) for s in section_ids], "excerpt_digest": str(verified_excerpt_hash or ""),
        "action_key": str(action_key),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"kc-handoff.v1:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]}"


def _compute_manifest_digest(
    *, project_id: int, doc: KnowledgeDocument, projection_revision: str,
    section_ids: list[int], verified_excerpt_hash: str, action_key: HandoffActionKey,
) -> str:
    return compute_handoff_manifest_digest(
        project_id=project_id, document_id=doc.id, document_version=doc.current_version,
        projection_revision=projection_revision, section_ids=section_ids,
        verified_excerpt_hash=verified_excerpt_hash, action_key=action_key,
    )


def _build_prefilled_prompt(
    *, preset: HandoffPresetSpec, doc: KnowledgeDocument, projection_revision: str,
    pinned_sections: list[KnowledgeSection], verified_excerpt: str,
    excerpt_page: int | None, compare_version: int | None, user_note: str,
) -> str:
    """生成安全脱敏的中文预填交接提示词（仅使用服务端核验后的规范化摘录，绝不触发模型调用）。"""
    lines = [
        f"【动作】{preset.label}",
        f"【文档】{doc.title}（文档 ID: {doc.id}，版本: v{doc.current_version}，投影修订: {projection_revision}）",
    ]
    if compare_version is not None and preset.action_key == "analyze_version_diff":
        lines.append(f"【对比版本】v{compare_version} -> v{doc.current_version}")
    if pinned_sections:
        sec_labels = [f"{sec.heading_path or sec.title}（章节 ID: {sec.id}）" for sec in pinned_sections]
        lines.append("【已钉选章节】" + "；".join(sec_labels))
    if verified_excerpt.strip():
        safe_excerpt = str(redact_sensitive_data(verified_excerpt.strip()))[:600]
        page_label = f"第 {excerpt_page} 页" if excerpt_page else "页码不可用"
        lines.append(f"【选定摘录（{page_label}）】\n{safe_excerpt}")
    lines.append(f"【执行要求】{preset.prompt_directive}")
    if user_note.strip():
        lines.append(f"【补充说明】{redact_sensitive_data(user_note.strip())}")
    return "\n".join(lines)


def _build_context_refs(
    *, project_id: int, doc: KnowledgeDocument, pinned_sections: list[KnowledgeSection]
) -> list[HandoffContextRef]:
    """构造兼容 PageContext / SuperAgentPanel / ContextResolver 的上下文引用列表。"""
    refs: list[HandoffContextRef] = [
        HandoffContextRef(
            key=f"knowledge_document:{doc.id}", resource_type="knowledge_document", resource_id=doc.id,
            label=f"文档：{doc.title} (v{doc.current_version})", revision=doc.current_version,
            path=f"/projects/{project_id}/knowledge/documents/{doc.id}", project_id=project_id,
        )
    ]
    for sec in pinned_sections:
        refs.append(
            HandoffContextRef(
                key=f"knowledge_section:{sec.id}", resource_type="knowledge_section", resource_id=sec.id,
                label=f"章节：{sec.heading_path or sec.title}",
                revision=f"v{sec.document_version}:{sec.projection_revision}",
                path=f"/projects/{project_id}/knowledge/documents/{doc.id}?section={sec.id}", project_id=project_id,
            )
        )
    return refs


def _detect_scope_drift(
    *, doc: KnowledgeDocument, projection_revision: str,
    expected_document_version: int | None, expected_projection_revision: str | None,
) -> list[str]:
    """检测客户端预期文档版本或阅读投影修订是否与服务端最新状态发生漂移。"""
    warnings: list[str] = []
    if expected_document_version is not None and expected_document_version != doc.current_version:
        warnings.append(
            f"文档版本已漂移：客户端预期 v{expected_document_version}，服务端当前为 v{doc.current_version}，请核对最新原文后再确认交接。"
        )
    if expected_projection_revision and expected_projection_revision != projection_revision:
        warnings.append(
            f"阅读投影修订已漂移：客户端预期 {expected_projection_revision}，服务端当前为 {projection_revision}，章节定位可能已更新。"
        )
    return warnings


def _build_page_context_hint(
    *, project_id: int, doc: KnowledgeDocument, projection_revision: str,
    section_ids: list[int], context_refs: list[HandoffContextRef], manifest_digest: str,
) -> dict[str, Any]:
    """生成可直接传递给 PageContext / ContextResolver 的上下文提示载荷。"""
    return {
        "project_id": project_id, "route": f"/projects/{project_id}/knowledge/documents/{doc.id}",
        "resource_type": "knowledge_section" if section_ids else "knowledge_document",
        "resource_ids": section_ids if section_ids else [doc.id],
        "resource_revision": f"v{doc.current_version}:{projection_revision}" if section_ids else doc.current_version,
        "context_reference": f"{doc.title} (v{doc.current_version})",
        "extra_refs": [ref.model_dump() for ref in context_refs],
        "handoff_manifest_digest": manifest_digest,
    }


def _estimate_total_tokens(
    *, doc: KnowledgeDocument, pinned_outs: list[HandoffPinnedSection],
    verified_excerpt: str, has_excerpt: bool, prefilled_prompt: str,
) -> int:
    """汇总钉选章节/摘录与预填提示词的保守 Token 估算值。"""
    content_tokens = sum(item.estimated_tokens for item in pinned_outs)
    if has_excerpt and verified_excerpt:
        content_tokens += _estimate_tokens(verified_excerpt)
    if not pinned_outs and not has_excerpt:
        content_tokens += _estimate_tokens((doc.content or "")[:MAX_INLINE_DOC_CHARS])
    return content_tokens + _estimate_tokens(prefilled_prompt)


def _load_authorized_doc(db: Session, *, project_id: int, document_id: int) -> KnowledgeDocument:
    """加载当前项目内未软删且所属知识库活跃的文档，否则抛出 404。"""
    doc = db.scalar(
        select(KnowledgeDocument)
        .outerjoin(KnowledgeBase, KnowledgeBase.id == KnowledgeDocument.knowledge_base_id)
        .where(
            KnowledgeDocument.id == document_id,
            KnowledgeDocument.project_id == project_id,
            KnowledgeDocument.deleted_at.is_(None),
            (KnowledgeDocument.knowledge_base_id.is_(None) | KnowledgeBase.deleted_at.is_(None)),
        )
    )
    if doc is None:
        raise AppError(404, "KNOWLEDGE_DOCUMENT_NOT_FOUND", "知识文档不存在")
    return doc


def preview_agent_handoff(
    db: Session, auth: AuthContext, project_id: int, req: AgentHandoffPreviewRequest
) -> AgentHandoffPreviewResponse:
    """校验权限、钉选有界知识范围并生成 SuperAgent 交接预览（零大模型调用）。"""
    _, effective_role = require_project_role(db, auth, project_id, min_role="viewer")
    presets, allowed_actions = _build_presets_for_role(effective_role)
    preset = validate_handoff_action_permission(effective_role, req.action_key)
    if req.document_id is None:
        raise AppError(422, "HANDOFF_SCOPE_UNBOUNDED", "严禁直接将整个知识库交接给智能体，请先指定具体文档并限定章节或摘录范围")

    doc = _load_authorized_doc(db, project_id=project_id, document_id=req.document_id)
    has_excerpt = req.excerpt_anchor is not None
    pinned_sections, active_rows, projection_revision = _resolve_pinned_sections(
        db, project_id=project_id, doc=doc, requested_ids=req.section_ids, has_excerpt=has_excerpt
    )
    drift_warnings = _detect_scope_drift(
        doc=doc, projection_revision=projection_revision,
        expected_document_version=req.expected_document_version,
        expected_projection_revision=req.expected_projection_revision,
    )
    verified_excerpt, verified_hash = _verify_canonical_excerpt(
        req.excerpt_anchor, candidate_sections=pinned_sections if req.section_ids else active_rows,
        has_explicit_sections=bool(req.section_ids), scope_drifted=bool(drift_warnings),
    )
    section_ids = [sec.id for sec in pinned_sections]
    manifest_digest = _compute_manifest_digest(
        project_id=project_id, doc=doc, projection_revision=projection_revision,
        section_ids=section_ids, verified_excerpt_hash=verified_hash, action_key=req.action_key,
    )
    pinned_outs = [
        HandoffPinnedSection(
            section_id=sec.id, title=sec.title, heading_path=sec.heading_path,
            page_start=sec.page_start, page_end=sec.page_end, estimated_tokens=_estimate_tokens(sec.normalized_text),
        )
        for sec in pinned_sections
    ]
    prefilled_prompt = _build_prefilled_prompt(
        preset=preset, doc=doc, projection_revision=projection_revision, pinned_sections=pinned_sections,
        verified_excerpt=verified_excerpt, excerpt_page=req.excerpt_anchor.page_number if req.excerpt_anchor else None,
        compare_version=req.compare_version, user_note=req.user_note,
    )
    context_refs = _build_context_refs(project_id=project_id, doc=doc, pinned_sections=pinned_sections)
    estimated_tokens = _estimate_total_tokens(
        doc=doc, pinned_outs=pinned_outs, verified_excerpt=verified_excerpt,
        has_excerpt=has_excerpt, prefilled_prompt=prefilled_prompt,
    )
    page_context_hint = _build_page_context_hint(
        project_id=project_id, doc=doc, projection_revision=projection_revision,
        section_ids=section_ids, context_refs=context_refs, manifest_digest=manifest_digest,
    )
    return AgentHandoffPreviewResponse(
        project_id=project_id, effective_role=effective_role, action_key=preset.action_key,
        action_label=preset.label, access_mode=preset.access_mode, allowed=True,
        allowed_actions=allowed_actions, presets=presets, document_id=doc.id,
        document_title=doc.title, document_version=doc.current_version,
        projection_revision=projection_revision, pinned_sections=pinned_outs,
        has_excerpt_anchor=has_excerpt, manifest_digest=manifest_digest,
        estimated_tokens=estimated_tokens, scope_drifted=bool(drift_warnings),
        drift_warnings=drift_warnings, prefilled_prompt=prefilled_prompt,
        context_refs=context_refs, page_context_hint=page_context_hint,
        requires_user_confirmation=True,
        confirmation_notice="本次仅生成知识交接范围预览与预填提示词，不会自动调用大模型；请确认范围与内容后再在智能体面板中提交执行。",
    )
