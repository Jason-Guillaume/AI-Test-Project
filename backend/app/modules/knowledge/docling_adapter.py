"""Docling Serve v1 远程转换与 HybridChunker 适配器及 tiktoken 精确 Token 计量工具。

上游协议参考：
- docling-serve v1 (`/v1/chunk/hybrid/file` 与 `/v1/convert/file`, MIT License)
- 所有外部 HTTP 请求均经过 `app.core.outbound_http.build_guarded_client` 白名单校验；
- 主服务不安装 PyTorch/OCR 重型依赖；当未配置 `DOCLING_SERVE_URL` 或远端不可达时清晰返回回退原因。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import httpx

from app.core.outbound_http import BlockedDestinationError, build_guarded_client

logger = logging.getLogger(__name__)

DOCLING_SUPPORTED_TYPES = frozenset({"pdf", "docx"})

_MIME_BY_TYPE = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


@dataclass(frozen=True)
class DoclingChunkItem:
    """Docling Serve HybridChunker 返回的单个带结构溯源切片。"""

    text: str
    section_path: str
    page_number: int | None
    token_count: int
    chunk_type: str = "text"
    doc_item_refs: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class DoclingHybridResult:
    """Docling Serve HybridChunker 调用产物（含是否命中与回退原因）。"""

    used: bool
    chunks: list[DoclingChunkItem] = field(default_factory=list)
    plain_text: str = ""
    parser_used: str = ""
    chunker_used: str = ""
    fallback_reason: str = ""


@lru_cache(maxsize=8)
def _load_tiktoken_encoder(encoding_name: str = "cl100k_base"):
    try:
        import tiktoken

        return tiktoken.get_encoding(encoding_name)
    except Exception:  # noqa: BLE001
        return None


def count_text_tokens(text: str, tokenizer_name: str = "cl100k_base") -> int:
    """使用 tiktoken 精确计算文本 Token 数，不可用时回退保守字符/中英混合估算。"""
    if not text:
        return 0
    enc = _load_tiktoken_encoder(tokenizer_name)
    if enc is not None:
        return len(enc.encode(text, disallowed_special=()))
    # 保守估算：中文按 1.5 token/字，ASCII 按 0.35 token/字符
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    ascii_cnt = len(text) - cjk
    return max(1, int(cjk * 1.5 + ascii_cnt * 0.35 + 0.99))


def _infer_chunk_type(doc_items: list[dict[str, Any]], text: str) -> str:
    labels = {str(item.get("label", "")).lower() for item in doc_items if isinstance(item, dict)}
    if "table" in labels:
        return "table"
    if "code" in labels:
        return "code"
    stripped = text.strip()
    if stripped.startswith("|") and "\n| ---" in stripped:
        return "table"
    if stripped.startswith("```"):
        return "code"
    return "text"


def _extract_doc_item_refs(raw_items: Any) -> tuple[list[dict[str, Any]], int | None]:
    refs: list[dict[str, Any]] = []
    first_page: int | None = None
    if not isinstance(raw_items, list):
        return refs, first_page
    for item in raw_items[:20]:
        if isinstance(item, str):
            refs.append({"self_ref": item})
        elif isinstance(item, dict):
            ref_entry: dict[str, Any] = {
                "self_ref": str(item.get("self_ref", "")),
                "label": str(item.get("label", "")),
            }
            prov = item.get("prov")
            if isinstance(prov, list) and prov:
                pages = [int(p["page_no"]) for p in prov if isinstance(p, dict) and p.get("page_no") is not None]
                if pages:
                    ref_entry["pages"] = pages
                    if first_page is None:
                        first_page = pages[0]
            refs.append(ref_entry)
    return refs, first_page


def _parse_docling_hybrid_payload(body: dict[str, Any], tokenizer_name: str) -> list[DoclingChunkItem]:
    raw_chunks = body.get("chunks")
    if not isinstance(raw_chunks, list):
        return []
    items: list[DoclingChunkItem] = []
    for entry in raw_chunks:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        headings = entry.get("headings")
        section_path = " > ".join(str(h).strip() for h in headings if str(h).strip()) if isinstance(headings, list) else ""
        page_numbers = entry.get("page_numbers")
        page_num: int | None = None
        if isinstance(page_numbers, list) and page_numbers:
            try:
                page_num = int(page_numbers[0])
            except (TypeError, ValueError):
                page_num = None
        doc_item_refs, prov_page = _extract_doc_item_refs(entry.get("doc_items"))
        if page_num is None:
            page_num = prov_page
        raw_tokens = entry.get("num_tokens")
        tok_cnt = int(raw_tokens) if isinstance(raw_tokens, int) and raw_tokens > 0 else count_text_tokens(text, tokenizer_name)
        chunk_type = _infer_chunk_type(doc_item_refs, text)
        items.append(
            DoclingChunkItem(
                text=text,
                section_path=section_path,
                page_number=page_num,
                token_count=tok_cnt,
                chunk_type=chunk_type,
                doc_item_refs=doc_item_refs,
            )
        )
    return items


def try_docling_hybrid_chunk(
    *,
    raw_bytes: bytes,
    filename: str,
    source_type: str,
    max_tokens: int = 512,
    tokenizer_name: str = "cl100k_base",
) -> DoclingHybridResult:
    """调用 Docling Serve v1 `/v1/chunk/hybrid/file` 执行官方 HybridChunker 转换与分块。"""
    docling_url = os.getenv("DOCLING_SERVE_URL", "").strip().rstrip("/")
    if not docling_url:
        return DoclingHybridResult(used=False, fallback_reason="docling_serve_not_configured")
    if source_type not in DOCLING_SUPPORTED_TYPES:
        return DoclingHybridResult(used=False, fallback_reason=f"unsupported_source_type:{source_type}")

    mime = _MIME_BY_TYPE.get(source_type, "application/octet-stream")
    endpoint = f"{docling_url}/v1/chunk/hybrid/file"
    timeout = max(float(os.getenv("DOCLING_SERVE_TIMEOUT_SECONDS", "30")), 3.0)
    data = {"chunking_max_tokens": str(max(64, int(max_tokens))), "chunking_merge_peers": "true"}

    try:
        with build_guarded_client(timeout=timeout) as client:
            resp = client.post(endpoint, files={"files": (filename, raw_bytes, mime)}, data=data)
        if resp.status_code != 200:
            return DoclingHybridResult(used=False, fallback_reason=f"docling_http_{resp.status_code}")
        body = resp.json()
        chunks = _parse_docling_hybrid_payload(body, tokenizer_name)
        if not chunks:
            return DoclingHybridResult(used=False, fallback_reason="docling_empty_chunks")
        plain = "\n\n".join(c.text for c in chunks)
        return DoclingHybridResult(
            used=True,
            chunks=chunks,
            plain_text=plain,
            parser_used="docling_serve",
            chunker_used="docling_hybrid",
        )
    except BlockedDestinationError:
        logger.warning("Docling Serve URL 被出站白名单拦截，回退内置解析器")
        return DoclingHybridResult(used=False, fallback_reason="docling_egress_blocked")
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("Docling Serve HybridChunker 调用失败，回退内置解析器：%s", exc)
        return DoclingHybridResult(used=False, fallback_reason="docling_unavailable")


def try_docling_convert_markdown(raw_bytes: bytes, *, filename: str, source_type: str) -> tuple[str | None, str]:
    """调用 Docling Serve v1 `/v1/convert/file` 获取结构化 Markdown（用于旧版 serve 或仅转换场景）。"""
    docling_url = os.getenv("DOCLING_SERVE_URL", "").strip().rstrip("/")
    if not docling_url:
        return None, "docling_serve_not_configured"
    if source_type not in DOCLING_SUPPORTED_TYPES:
        return None, f"unsupported_source_type:{source_type}"
    mime = _MIME_BY_TYPE.get(source_type, "application/octet-stream")
    timeout = max(float(os.getenv("DOCLING_SERVE_TIMEOUT_SECONDS", "30")), 3.0)
    try:
        with build_guarded_client(timeout=timeout) as client:
            resp = client.post(
                f"{docling_url}/v1/convert/file",
                files={"files": (filename, raw_bytes, mime)},
            )
        if resp.status_code != 200:
            return None, f"docling_http_{resp.status_code}"
        md_text = str(resp.json().get("document", {}).get("md_content") or "").strip()
        if not md_text:
            return None, "docling_empty_markdown"
        return md_text, ""
    except (BlockedDestinationError, httpx.HTTPError, ValueError):
        return None, "docling_unavailable"
