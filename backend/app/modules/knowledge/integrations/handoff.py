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
from app.modules.knowledge.models import KnowledgeDocument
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
    db: Session,
    *,
    project_id: int,
    doc: KnowledgeDocument,
    requested_ids: list[int],
    has_excerpt: bool,
) -> tuple[list[KnowledgeSection], str]:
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
    projection_revision = (
        active_rows[0].projection_revision
        if active_rows
        else f"doc:{(doc.content_hash or 'none')[:16]}"
    )

    dedup_ids = list(dict.fromkeys(requested_ids))
    if dedup_ids:
        active_by_id = {sec.id: sec for sec in active_rows}
        missing = [sid for sid in dedup_ids if sid not in active_by_id]
        if missing:
            raise AppError(
                422,
                "HANDOFF_INVALID_SECTIONS",
                f"所选章节不存在、已退役或不属于当前文档最新版本（ID: {', '.join(str(x) for x in missing)}）",
            )
        return [active_by_id[sid] for sid in dedup_ids], projection_revision

    if has_excerpt:
        return [], projection_revision

    return active_rows[:MAX_DEFAULT_PINNED_SECTIONS], projection_revision


def _compute_manifest_digest(
    *,
    project_id: int,
    doc: KnowledgeDocument,
    projection_revision: str,
    section_ids: list[int],
    excerpt_anchor: ExcerptAnchor | None,
    action_key: HandoffActionKey,
) -> str:
    """计算确定性交接范围清单摘要（kc-handoff.v1:<sha256[:24]>）。"""
    excerpt_digest = ""
    if excerpt_anchor is not None:
        if excerpt_anchor.excerpt_hash:
            excerpt_digest = excerpt_anchor.excerpt_hash
        elif excerpt_anchor.excerpt_text.strip():
            excerpt_digest = hashlib.sha256(excerpt_anchor.excerpt_text.strip().encode("utf-8")).hexdigest()
    payload = {
        "project_id": project_id,
        "document_id": doc.id,
        "document_version": doc.current_version,
        "projection_revision": projection_revision,
        "section_ids": section_ids,
        "excerpt_digest": excerpt_digest,
        "action_key": action_key,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"kc-handoff.v1:{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]}"


def _build_prefilled_prompt(
    *,
    preset: HandoffPresetSpec,
    doc: KnowledgeDocument,
    projection_revision: str,
    pinned_sections: list[KnowledgeSection],
    excerpt_anchor: ExcerptAnchor | None,
    compare_version: int | None,
    user_note: str,
) -> str:
    """生成安全脱敏的中文预填交接提示词（绝不触发模型调用）。"""
    lines = [
        f"【动作】{preset.label}",
        f"【文档】{doc.title}（文档 ID: {doc.id}，版本: v{doc.current_version}，投影修订: {projection_revision}）",
    ]
    if compare_version is not None and preset.action_key == "analyze_version_diff":
        lines.append(f"【对比版本】v{compare_version} -> v{doc.current_version}")
    if pinned_sections:
        sec_labels = [
            f"{sec.heading_path or sec.title}（章节 ID: {sec.id}）"
            for sec in pinned_sections
        ]
        lines.append("【已钉选章节】" + "；".join(sec_labels))
    if excerpt_anchor is not None and excerpt_anchor.excerpt_text.strip():
        safe_excerpt = str(redact_sensitive_data(excerpt_anchor.excerpt_text.strip()))[:600]
        page_label = f"第 {excerpt_anchor.page_number} 页" if excerpt_anchor.page_number else "页码不可用"
        lines.append(f"【选定摘录（{page_label}）】\n{safe_excerpt}")
    lines.append(f"【执行要求】{preset.prompt_directive}")
    if user_note.strip():
        safe_note = str(redact_sensitive_data(user_note.strip()))
        lines.append(f"【补充说明】{safe_note}")
    return "\n".join(lines)


def _build_context_refs(
    *,
    project_id: int,
    doc: KnowledgeDocument,
    pinned_sections: list[KnowledgeSection],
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
    *,
    doc: KnowledgeDocument,
    projection_revision: str,
    expected_document_version: int | None,
    expected_projection_revision: str | None,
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
    *,
    project_id: int,
    doc: KnowledgeDocument,
    projection_revision: str,
    section_ids: list[int],
    context_refs: list[HandoffContextRef],
    manifest_digest: str,
) -> dict[str, Any]:
    """生成可直接传递给 PageContext / ContextResolver 的上下文提示载荷。"""
    return {
        "project_id": project_id,
        "route": f"/projects/{project_id}/knowledge/documents/{doc.id}",
        "resource_type": "knowledge_section" if section_ids else "knowledge_document",
        "resource_ids": section_ids if section_ids else [doc.id],
        "resource_revision": f"v{doc.current_version}:{projection_revision}" if section_ids else doc.current_version,
        "context_reference": f"{doc.title} (v{doc.current_version})",
        "extra_refs": [ref.model_dump() for ref in context_refs],
        "handoff_manifest_digest": manifest_digest,
    }


def _estimate_total_tokens(
    *,
    doc: KnowledgeDocument,
    pinned_outs: list[HandoffPinnedSection],
    excerpt_anchor: ExcerptAnchor | None,
    has_excerpt: bool,
    prefilled_prompt: str,
) -> int:
    """汇总钉选章节/摘录与预填提示词的保守 Token 估算值。"""
    content_tokens = sum(item.estimated_tokens for item in pinned_outs)
    if has_excerpt and excerpt_anchor is not None:
        content_tokens += _estimate_tokens(excerpt_anchor.excerpt_text)
    if not pinned_outs and not has_excerpt:
        content_tokens += _estimate_tokens((doc.content or "")[:MAX_INLINE_DOC_CHARS])
    return content_tokens + _estimate_tokens(prefilled_prompt)


def preview_agent_handoff(
    db: Session, auth: AuthContext, project_id: int, req: AgentHandoffPreviewRequest
) -> AgentHandoffPreviewResponse:
    """校验权限、钉选有界知识范围并生成 SuperAgent 交接预览（零大模型调用）。"""
    _, effective_role = require_project_role(db, auth, project_id, min_role="viewer")
    presets, allowed_actions = _build_presets_for_role(effective_role)
    preset = _PRESET_BY_KEY[req.action_key]

    if req.action_key not in allowed_actions:
        raise AppError(
            403,
            "HANDOFF_ACTION_FORBIDDEN",
            f"当前项目角色（{effective_role}）仅支持只读交接动作，无权执行「{preset.label}」",
        )
    if req.document_id is None:
        raise AppError(
            422,
            "HANDOFF_SCOPE_UNBOUNDED",
            "严禁直接将整个知识库交接给智能体，请先指定具体文档并限定章节或摘录范围",
        )

    doc = db.scalar(
        select(KnowledgeDocument).where(
            KnowledgeDocument.id == req.document_id,
            KnowledgeDocument.project_id == project_id,
            KnowledgeDocument.deleted_at.is_(None),
        )
    )
    if doc is None:
        raise AppError(404, "KNOWLEDGE_DOCUMENT_NOT_FOUND", "知识文档不存在")

    has_excerpt = bool(req.excerpt_anchor and req.excerpt_anchor.excerpt_text.strip())
    pinned_sections, projection_revision = _resolve_pinned_sections(
        db, project_id=project_id, doc=doc, requested_ids=req.section_ids, has_excerpt=has_excerpt
    )
    drift_warnings = _detect_scope_drift(
        doc=doc,
        projection_revision=projection_revision,
        expected_document_version=req.expected_document_version,
        expected_projection_revision=req.expected_projection_revision,
    )
    section_ids = [sec.id for sec in pinned_sections]
    manifest_digest = _compute_manifest_digest(
        project_id=project_id, doc=doc, projection_revision=projection_revision,
        section_ids=section_ids, excerpt_anchor=req.excerpt_anchor, action_key=req.action_key,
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
        excerpt_anchor=req.excerpt_anchor, compare_version=req.compare_version, user_note=req.user_note,
    )
    context_refs = _build_context_refs(project_id=project_id, doc=doc, pinned_sections=pinned_sections)
    estimated_tokens = _estimate_total_tokens(
        doc=doc, pinned_outs=pinned_outs, excerpt_anchor=req.excerpt_anchor,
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
