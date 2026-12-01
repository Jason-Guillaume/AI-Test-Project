"""内容清洗、中文分词与结构感知分块器。

特性：
- 标题与段落感知分块，优先在段落与句子边界切分；
- 表格块（table）与接口契约块（endpoint）整体保护，避免破坏列对齐或接口语义；
- 内置软件测试与工程领域词典增强 jieba 分词，提升中文专有名词关键词召回；
- 计算规范化内容 SHA-256 哈希，支持文档与切片级增量去重。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

import jieba

from app.modules.knowledge.parsers import ParsedBlock, ParsedDocument

# 软件测试与研发领域专业词典，避免 jieba 将核心业务词切碎
DOMAIN_TERMS = (
    "幂等",
    "验签",
    "鉴权",
    "越权",
    "脱敏",
    "熔断",
    "降级",
    "限流",
    "灰度发布",
    "契约测试",
    "回归测试",
    "冒烟测试",
    "压力测试",
    "自动化测试",
    "测试用例",
    "测试点",
    "测试计划",
    "测试套件",
    "接口文档",
    "支付回调",
    "重试机制",
    "死信队列",
    "超时时间",
    "知识库",
    "混合检索",
    "语义向量",
    "重排序",
)

_JIEBA_INITIALIZED = False
_STOPWORDS = frozenset(
    {
        "的", "了", "和", "是", "在", "就", "都", "而", "及", "与", "着", "或", "一个", "没有", "我们", "你们", "他们",
        "the", "a", "an", "and", "or", "is", "are", "was", "were", "to", "of", "in", "on", "for", "with", "as", "by",
    }
)
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTI_SPACE_RE = re.compile(r"[ \t]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；.!?;])\s*")
_TOKEN_KEEP_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9_./:-]+")


def _ensure_jieba_ready() -> None:
    global _JIEBA_INITIALIZED
    if not _JIEBA_INITIALIZED:
        for term in DOMAIN_TERMS:
            jieba.add_word(term)
        _JIEBA_INITIALIZED = True


def clean_text(text: str) -> str:
    """清洗控制字符、冗余空白，同时保留 Markdown 换行与表格结构。"""
    cleaned = _CTRL_CHARS_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = [_MULTI_SPACE_RE.sub(" ", ln).rstrip() for ln in cleaned.split("\n")]
    return _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(lines)).strip()


def compute_content_hash(text: str) -> str:
    """计算规范化文本的 SHA-256 哈希，用于去重与增量索引比对。"""
    normalized = clean_text(text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def tokenize_chinese_and_code(text: str) -> list[str]:
    """使用 jieba 搜索引擎模式对中英文及接口路径/错误码进行分词，过滤停用词。"""
    _ensure_jieba_ready()
    tokens: list[str] = []
    seen_order: list[str] = []
    for raw in jieba.cut_for_search(text):
        tok = raw.strip().lower()
        if not tok or tok in _STOPWORDS:
            continue
        if not _TOKEN_KEEP_RE.fullmatch(tok):
            # 提取子词（处理带标点混合词）
            for sub in _TOKEN_KEEP_RE.findall(tok):
                if sub and sub not in _STOPWORDS:
                    tokens.append(sub)
            continue
        tokens.append(tok)
    for t in tokens:
        seen_order.append(t)
    return seen_order


def build_search_tokens_text(title: str, section_path: str, content: str) -> str:
    """拼接标题、章节路径与正文的分词结果，供 PostgreSQL TSVECTOR 与 pg_trgm 索引。"""
    combined = " ".join(part for part in (title, section_path, content) if part)
    tokens = tokenize_chinese_and_code(combined)
    return " ".join(tokens)


@dataclass
class ChunkDraft:
    """分块器输出的待索引切片。"""

    chunk_index: int
    content: str
    content_hash: str
    section_path: str
    page_number: int | None
    chunk_type: str
    token_count: int
    search_tokens: str
    metadata: dict[str, Any] = field(default_factory=dict)


def _split_long_paragraph(text: str, max_chars: int, overlap: int) -> list[str]:
    """在句子边界拆分超长段落，尽量保留语义完整与上下文重叠。"""
    if len(text) <= max_chars:
        return [text]
    sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    if len(sentences) <= 1:
        # 无标点长文本回退滑窗
        pieces: list[str] = []
        start = 0
        step = max(max_chars - overlap, 1)
        while start < len(text):
            end = min(start + max_chars, len(text))
            pieces.append(text[start:end].strip())
            if end >= len(text):
                break
            start += step
        return [p for p in pieces if p]

    chunks: list[str] = []
    cur = ""
    for sent in sentences:
        if not cur:
            cur = sent
        elif len(cur) + len(sent) + 1 <= max_chars:
            cur = f"{cur} {sent}"
        else:
            chunks.append(cur)
            tail = cur[-overlap:] if overlap > 0 and len(cur) > overlap else ""
            cur = f"{tail} {sent}".strip() if tail else sent
    if cur:
        chunks.append(cur)
    return chunks


def _split_large_table(table_md: str, max_chars: int) -> list[str]:
    """表格超过长度上限时按行分组并自动保留表头与分隔线。"""
    if len(table_md) <= max_chars:
        return [table_md]
    lines = [ln for ln in table_md.split("\n") if ln.strip()]
    if len(lines) <= 2:
        return [table_md]
    header = lines[:2]
    body = lines[2:]
    header_text = "\n".join(header)
    chunks: list[str] = []
    cur_rows: list[str] = []
    cur_len = len(header_text)
    for row in body:
        if cur_rows and cur_len + len(row) + 1 > max_chars:
            chunks.append(header_text + "\n" + "\n".join(cur_rows))
            cur_rows = [row]
            cur_len = len(header_text) + len(row) + 1
        else:
            cur_rows.append(row)
            cur_len += len(row) + 1
    if cur_rows:
        chunks.append(header_text + "\n" + "\n".join(cur_rows))
    return chunks


def _build_chunk_draft(
    *,
    chunk_index: int,
    title: str,
    body: str,
    section_path: str,
    page_number: int | None,
    chunk_type: str,
    extra_meta: dict[str, Any] | None = None,
) -> ChunkDraft | None:
    cleaned = clean_text(body)
    if not cleaned:
        return None
    contextual = (
        f"[{section_path}]\n{cleaned}"
        if section_path and not cleaned.startswith(f"[{section_path}]")
        else cleaned
    )
    search_tokens = build_search_tokens_text(title, section_path, cleaned)
    tok_count = len(search_tokens.split()) if search_tokens else max(1, len(cleaned) // 2)
    return ChunkDraft(
        chunk_index=chunk_index,
        content=contextual,
        content_hash=compute_content_hash(contextual),
        section_path=section_path,
        page_number=page_number,
        chunk_type=chunk_type,
        token_count=tok_count,
        search_tokens=search_tokens,
        metadata={
            "title": title,
            "section_path": section_path,
            "page_number": page_number,
            "chunk_type": chunk_type,
            **(extra_meta or {}),
        },
    )


def _split_structured_block(
    blk: ParsedBlock, cleaned: str, *, chunk_size: int, chunk_overlap: int
) -> list[str]:
    limit = max(chunk_size, 900)
    if blk.block_type == "table":
        return _split_large_table(cleaned, limit)
    return _split_long_paragraph(cleaned, limit, chunk_overlap)


def chunk_parsed_document(
    parsed: ParsedDocument,
    *,
    title: str,
    chunk_size: int = 600,
    chunk_overlap: int = 80,
) -> list[ChunkDraft]:
    """按标题、段落与表格结构将解析产物切分为高质量切片。"""
    blocks = parsed.blocks
    if not blocks and parsed.plain_text.strip():
        blocks = [ParsedBlock(text=parsed.plain_text, block_type="text")]

    drafts: list[ChunkDraft] = []
    pending_text: list[str] = []
    pending_section = ""
    pending_page: int | None = None

    def append_chunk(
        body: str,
        *,
        section_path: str,
        page_number: int | None,
        chunk_type: str,
        extra_meta: dict[str, Any] | None = None,
    ) -> None:
        draft = _build_chunk_draft(
            chunk_index=len(drafts),
            title=title,
            body=body,
            section_path=section_path,
            page_number=page_number,
            chunk_type=chunk_type,
            extra_meta=extra_meta,
        )
        if draft is not None:
            drafts.append(draft)

    def flush_pending() -> None:
        if not pending_text:
            return
        merged = "\n\n".join(pending_text)
        for piece in _split_long_paragraph(merged, chunk_size, chunk_overlap):
            append_chunk(piece, section_path=pending_section, page_number=pending_page, chunk_type="text")
        pending_text.clear()

    for blk in blocks:
        cleaned = clean_text(blk.text)
        if not cleaned:
            continue
        if blk.block_type in {"table", "code", "endpoint"}:
            flush_pending()
            for piece in _split_structured_block(blk, cleaned, chunk_size=chunk_size, chunk_overlap=chunk_overlap):
                append_chunk(
                    piece,
                    section_path=blk.section_path,
                    page_number=blk.page_number,
                    chunk_type=blk.block_type,
                    extra_meta=blk.metadata,
                )
            continue

        if pending_text and (blk.section_path != pending_section or blk.page_number != pending_page):
            flush_pending()
        cur_len = sum(len(t) for t in pending_text) + 2 * len(pending_text)
        if pending_text and cur_len + len(cleaned) > chunk_size:
            flush_pending()
        pending_section = blk.section_path
        pending_page = blk.page_number
        pending_text.append(cleaned)

    flush_pending()
    return drafts
