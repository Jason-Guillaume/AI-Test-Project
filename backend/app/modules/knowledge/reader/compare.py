"""知识文档双版本规范化原文与摘要有界对比服务。"""
from __future__ import annotations

import difflib

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.knowledge.kb_ops import get_doc_or_404
from app.modules.knowledge.models import KnowledgeDocumentVersion
from app.modules.knowledge.reader.catalog import to_summary_brief
from app.modules.knowledge.reader.schemas import VersionCompareOut
from app.modules.knowledge.reader_models import KnowledgeSummary


def _load_version_or_404(
    db: Session, *, project_id: int, document_id: int, version_number: int
) -> KnowledgeDocumentVersion:
    ver = db.scalar(
        select(KnowledgeDocumentVersion).where(
            KnowledgeDocumentVersion.project_id == project_id,
            KnowledgeDocumentVersion.document_id == document_id,
            KnowledgeDocumentVersion.version_number == version_number,
        )
    )
    if ver is None:
        raise AppError(404, "VERSION_NOT_FOUND", f"文档版本 v{version_number} 不存在")
    return ver


def _load_doc_version_summary(
    db: Session, *, project_id: int, document_id: int, version_number: int
) -> KnowledgeSummary | None:
    return db.scalar(
        select(KnowledgeSummary).where(
            KnowledgeSummary.project_id == project_id,
            KnowledgeSummary.scope_type == "document",
            KnowledgeSummary.document_id == document_id,
            KnowledgeSummary.document_version == version_number,
            KnowledgeSummary.is_current.is_(True),
        )
    )


def compare_document_versions(
    db: Session,
    auth: AuthContext,
    project_id: int,
    document_id: int,
    *,
    from_version: int,
    to_version: int,
    max_lines: int = 400,
) -> VersionCompareOut:
    """基于规范化版本快照生成有界 Unified Diff，并对比两版本的当前摘要状态。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    doc = get_doc_or_404(db, project_id=project_id, document_id=document_id, include_deleted=False)
    safe_max = min(max(max_lines, 10), 2000)

    v_from = _load_version_or_404(db, project_id=project_id, document_id=doc.id, version_number=from_version)
    v_to = _load_version_or_404(db, project_id=project_id, document_id=doc.id, version_number=to_version)

    from_text = (v_from.content_snapshot or "").replace("\r\n", "\n").replace("\r", "\n")
    to_text = (v_to.content_snapshot or "").replace("\r\n", "\n").replace("\r", "\n")

    all_diff = list(
        difflib.unified_diff(
            from_text.splitlines(),
            to_text.splitlines(),
            fromfile=f"v{from_version}",
            tofile=f"v{to_version}",
            lineterm="",
        )
    )
    added_lines = sum(1 for line in all_diff if line.startswith("+") and not line.startswith("+++"))
    removed_lines = sum(1 for line in all_diff if line.startswith("-") and not line.startswith("---"))
    truncated = len(all_diff) > safe_max
    diff_lines = all_diff[:safe_max]

    from_sum = to_summary_brief(
        _load_doc_version_summary(db, project_id=project_id, document_id=doc.id, version_number=from_version)
    )
    to_sum = to_summary_brief(
        _load_doc_version_summary(db, project_id=project_id, document_id=doc.id, version_number=to_version)
    )
    summary_changed = (
        from_sum.generation_status != to_sum.generation_status
        or from_sum.summary_text != to_sum.summary_text
    )

    return VersionCompareOut(
        document_id=doc.id,
        from_version=from_version,
        to_version=to_version,
        from_content_hash=v_from.content_hash,
        to_content_hash=v_to.content_hash,
        changed=(from_text != to_text),
        added_lines=added_lines,
        removed_lines=removed_lines,
        diff_lines=diff_lines,
        truncated=truncated,
        max_lines=safe_max,
        from_summary=from_sum,
        to_summary=to_sum,
        summary_changed=summary_changed,
    )
