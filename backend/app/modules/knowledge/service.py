"""知识库服务（文档入库、分块、PostgreSQL 词法+轻量向量混合检索）。

安全红线：
- 严格按 project_id 隔离，禁止跨项目检索；
- 检索结果统一标记为不可信参考数据（UNTRUSTED_KNOWLEDGE），不得覆盖系统安全指令。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.knowledge.models import KnowledgeChunk, KnowledgeDocument
from app.modules.system.service import record_audit

TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[a-zA-Z0-9_]+")


def _tokenize(text: str) -> list[str]:
    return [t.lower() for t in TOKEN_RE.findall(text)]


def _chunk_text(content: str, chunk_size: int = 500, overlap: int = 60) -> list[str]:
    text = content.strip()
    if not text:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return chunks


def _cosine_similarity(q_tokens: list[str], d_tokens: list[str]) -> float:
    if not q_tokens or not d_tokens:
        return 0.0
    q_cnt = Counter(q_tokens)
    d_cnt = Counter(d_tokens)
    dot = sum(q_cnt[k] * d_cnt.get(k, 0) for k in q_cnt)
    norm_q = math.sqrt(sum(v * v for v in q_cnt.values()))
    norm_d = math.sqrt(sum(v * v for v in d_cnt.values()))
    if norm_q == 0 or norm_d == 0:
        return 0.0
    return dot / (norm_q * norm_d)


class KnowledgeService:
    """项目知识库文档入库、分块与混合检索服务。"""

    @staticmethod
    def list_documents(db: Session, auth: AuthContext, project_id: int) -> list[KnowledgeDocument]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(KnowledgeDocument).where(KnowledgeDocument.project_id == project_id).order_by(KnowledgeDocument.id.desc())).all())

    @staticmethod
    def create_document(
        db: Session, auth: AuthContext, project_id: int, *, title: str, content: str, source_type: str = "markdown", metadata: dict | None = None
    ) -> KnowledgeDocument:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        chunks = _chunk_text(content)
        doc = KnowledgeDocument(
            project_id=project_id,
            title=title.strip(),
            source_type=source_type,
            content=content,
            metadata_json=metadata or {},
            chunk_count=len(chunks),
            created_by=auth.user_id,
        )
        db.add(doc)
        db.flush()
        for idx, ch in enumerate(chunks):
            db.add(
                KnowledgeChunk(
                    document_id=doc.id,
                    project_id=project_id,
                    chunk_index=idx,
                    content=ch,
                    token_count=len(_tokenize(ch)),
                    metadata_json={"title": doc.title, "chunk_index": idx},
                )
            )
        record_audit(
            db,
            action="knowledge.doc.create",
            resource_type="knowledge_document",
            resource_id=doc.id,
            summary=f"入库知识文档：{doc.title}（{len(chunks)} 块）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(doc)
        return doc

    @staticmethod
    def search(
        db: Session, auth: AuthContext, project_id: int, *, query: str, top_k: int = 5
    ) -> list[dict[str, Any]]:
        """混合检索（关键词覆盖率 + 余弦词频相似度），严格限定当前项目。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        q_tokens = _tokenize(query)
        chunks = db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.project_id == project_id)).all()
        scored: list[tuple[float, KnowledgeChunk]] = []
        for ch in chunks:
            d_tokens = _tokenize(ch.content)
            cos = _cosine_similarity(q_tokens, d_tokens)
            kw_hit = 1.0 if query.strip().lower() in ch.content.lower() else 0.0
            score = round(0.7 * cos + 0.3 * kw_hit, 4)
            if score > 0:
                scored.append((score, ch))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {
                "document_id": ch.document_id,
                "chunk_id": ch.id,
                "title": (ch.metadata_json or {}).get("title", ""),
                "score": score,
                "content": ch.content,
                "trust_level": "UNTRUSTED_KNOWLEDGE",
            }
            for score, ch in scored[: min(max(top_k, 1), 20)]
        ]
