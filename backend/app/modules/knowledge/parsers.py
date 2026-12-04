"""多格式文档解析器统一入口与向后兼容导出（PDF / Word / Markdown / TXT / Excel / CSV / JSON / OpenAPI）。"""
from __future__ import annotations

from pathlib import Path

from app.core.errors import AppError
from app.modules.knowledge.parsers_structured import (
    parse_csv_text,
    parse_docx_bytes,
    parse_openapi_or_json,
    parse_pdf_bytes,
    parse_xlsx_bytes,
)
from app.modules.knowledge.parsers_text import (
    EXTENSION_TYPE_MAP,
    ParsedBlock,
    ParsedDocument,
    decode_bytes,
    detect_source_type,
    parse_markdown_or_text,
    rows_to_markdown_table,
)

__all__ = [
    "EXTENSION_TYPE_MAP",
    "ParsedBlock",
    "ParsedDocument",
    "detect_source_type",
    "parse_csv_text",
    "parse_document",
    "parse_docx_bytes",
    "parse_markdown_or_text",
    "parse_openapi_or_json",
    "parse_pdf_bytes",
    "parse_xlsx_bytes",
    "rows_to_markdown_table",
]


def parse_document(
    *,
    raw_bytes: bytes | None = None,
    raw_text: str | None = None,
    filename: str | None = None,
    source_type: str | None = None,
) -> ParsedDocument:
    """多格式文档统一解析入口。"""
    if raw_bytes is None and raw_text is None:
        raise AppError(400, "EMPTY_DOCUMENT", "文档内容不能为空")

    text_preview = raw_text if raw_text is not None else ""
    if (
        raw_bytes is not None
        and not text_preview
        and (not filename or Path(filename).suffix.lower() not in {".pdf", ".docx", ".xlsx"})
    ):
        text_preview = decode_bytes(raw_bytes)

    resolved_type = detect_source_type(filename=filename, explicit_type=source_type, raw_text=text_preview)

    if resolved_type == "pdf":
        return parse_pdf_bytes(raw_bytes, filename=filename or "document.pdf") if raw_bytes is not None else parse_markdown_or_text(text_preview, source_type="pdf")
    if resolved_type == "docx":
        return parse_docx_bytes(raw_bytes, filename=filename or "document.docx") if raw_bytes is not None else parse_markdown_or_text(text_preview, source_type="docx")
    if resolved_type == "xlsx":
        return parse_xlsx_bytes(raw_bytes) if raw_bytes is not None else parse_markdown_or_text(text_preview, source_type="xlsx")
    if resolved_type == "csv":
        return parse_csv_text(text_preview)
    if resolved_type in {"json", "openapi"}:
        return parse_openapi_or_json(text_preview, source_type=resolved_type)
    return parse_markdown_or_text(text_preview, source_type=resolved_type)
