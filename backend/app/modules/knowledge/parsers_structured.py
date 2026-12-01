"""二进制与结构化文档解析器（PDF / DOCX / XLSX / CSV / JSON / OpenAPI）。"""
from __future__ import annotations

import csv
import io
import json
import os
from typing import Any

import httpx
import openpyxl
import yaml
from docx import Document as DocxDocument
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table
from docx.text.paragraph import Paragraph
from pypdf import PdfReader

from app.core.errors import AppError
from app.modules.knowledge.parsers_text import (
    ParsedBlock,
    ParsedDocument,
    parse_markdown_or_text,
    rows_to_markdown_table,
)

_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options"})


def _try_parse_pdf_with_docling(raw_bytes: bytes) -> ParsedDocument | None:
    docling_url = os.getenv("DOCLING_SERVE_URL", "").strip()
    if not docling_url:
        return None
    try:
        with httpx.Client(timeout=30.0, trust_env=False) as client:
            resp = client.post(
                f"{docling_url.rstrip('/')}/v1/convert/file",
                files={"files": ("document.pdf", raw_bytes, "application/pdf")},
            )
        if resp.status_code == 200:
            md_text = resp.json().get("document", {}).get("md_content", "")
            if md_text.strip():
                parsed = parse_markdown_or_text(md_text, source_type="markdown")
                parsed.source_type = "pdf"
                parsed.metadata["parser"] = "docling_serve"
                return parsed
    except Exception:  # noqa: BLE001
        return None
    return None


def parse_pdf_bytes(raw_bytes: bytes) -> ParsedDocument:
    """使用 pypdf 解析 PDF，逐页提取文本并保留准确页码；可选调用外部 Docling Serve。"""
    docling_parsed = _try_parse_pdf_with_docling(raw_bytes)
    if docling_parsed is not None:
        return docling_parsed

    reader = PdfReader(io.BytesIO(raw_bytes))
    blocks: list[ParsedBlock] = []
    for idx, page in enumerate(reader.pages, start=1):
        extracted = (page.extract_text() or "").strip()
        if not extracted:
            continue
        for para in [p.strip() for p in extracted.split("\n\n") if p.strip()]:
            blocks.append(
                ParsedBlock(text=para, block_type="text", section_path=f"第 {idx} 页", page_number=idx)
            )
    plain = "\n\n".join(b.text for b in blocks)
    return ParsedDocument(
        source_type="pdf",
        plain_text=plain,
        blocks=blocks,
        metadata={"page_count": len(reader.pages), "parser": "pypdf"},
    )


def parse_docx_bytes(raw_bytes: bytes) -> ParsedDocument:
    """使用 python-docx 解析 Word 文档，按文档真实顺序保留标题层级与表格 Markdown 结构。"""
    doc = DocxDocument(io.BytesIO(raw_bytes))
    heading_stack: list[tuple[int, str]] = []
    blocks: list[ParsedBlock] = []

    def current_section() -> str:
        return " > ".join(t for _, t in heading_stack)

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            style_name = (para.style.name or "").lower() if para.style else ""
            if style_name.startswith("heading"):
                digits = "".join(ch for ch in style_name if ch.isdigit())
                level = int(digits) if digits else 1
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, text))
            else:
                blocks.append(ParsedBlock(text=text, block_type="text", section_path=current_section()))
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            rows = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
            md_table = rows_to_markdown_table(rows)
            if md_table:
                blocks.append(ParsedBlock(text=md_table, block_type="table", section_path=current_section()))

    plain = "\n\n".join(b.text for b in blocks)
    return ParsedDocument(source_type="docx", plain_text=plain, blocks=blocks, metadata={"parser": "python-docx"})


def _build_table_batch_blocks(
    rows: list[list[str]], *, section_prefix: str, page_number: int | None = None, batch_size: int = 25
) -> list[ParsedBlock]:
    if not rows:
        return []
    header = rows[0]
    body_rows = rows[1:]
    if not body_rows:
        return [
            ParsedBlock(
                text=rows_to_markdown_table([header]),
                block_type="table",
                section_path=section_prefix,
                page_number=page_number,
            )
        ]
    blocks: list[ParsedBlock] = []
    for start in range(0, len(body_rows), batch_size):
        sub_rows = [header] + body_rows[start : start + batch_size]
        blocks.append(
            ParsedBlock(
                text=rows_to_markdown_table(sub_rows),
                block_type="table",
                section_path=f"{section_prefix}（第 {start + 1}-{start + len(sub_rows) - 1} 行）",
                page_number=page_number,
            )
        )
    return blocks


def parse_xlsx_bytes(raw_bytes: bytes) -> ParsedDocument:
    """使用 openpyxl 解析 Excel 工作簿，按工作表保留表格结构与表序号。"""
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
    blocks: list[ParsedBlock] = []
    sheet_names = list(wb.sheetnames)
    for sheet_idx, sheet_name in enumerate(sheet_names, start=1):
        ws = wb[sheet_name]
        rows: list[list[str]] = []
        for row in ws.iter_rows(values_only=True):
            str_row = [str(v).strip() if v is not None else "" for v in row]
            if any(str_row):
                rows.append(str_row)
        blocks.extend(_build_table_batch_blocks(rows, section_prefix=f"工作表: {sheet_name}", page_number=sheet_idx))
    wb.close()
    plain = "\n\n".join(b.text for b in blocks)
    return ParsedDocument(
        source_type="xlsx",
        plain_text=plain,
        blocks=blocks,
        metadata={"sheet_count": len(sheet_names), "sheets": sheet_names, "parser": "openpyxl"},
    )


def parse_csv_text(text: str) -> ParsedDocument:
    """解析 CSV 为带重复表头的 Markdown 表格块。"""
    reader = csv.reader(io.StringIO(text))
    rows = [[cell.strip() for cell in row] for row in reader if any(cell.strip() for cell in row)]
    blocks = _build_table_batch_blocks(rows, section_prefix="CSV")
    plain = "\n\n".join(b.text for b in blocks)
    return ParsedDocument(source_type="csv", plain_text=plain, blocks=blocks, metadata={"row_count": len(rows)})


def _format_openapi_endpoint(spec_title: str, path: str, method: str, op: dict[str, Any]) -> ParsedBlock:
    summary = op.get("summary") or ""
    desc = op.get("description") or ""
    tags = ", ".join(op.get("tags") or [])
    params = op.get("parameters") or []
    param_lines = [
        f"- {p.get('name')} ({p.get('in')}, required={p.get('required', False)}): {p.get('description', '')}"
        for p in params
        if isinstance(p, dict)
    ]
    responses = op.get("responses") or {}
    resp_lines = [
        f"- {code}: {r.get('description', '') if isinstance(r, dict) else r}" for code, r in responses.items()
    ]
    body_parts = [
        f"接口: {method.upper()} {path}",
        f"摘要: {summary}" if summary else "",
        f"分组: {tags}" if tags else "",
        f"说明: {desc}" if desc else "",
        "参数:\n" + "\n".join(param_lines) if param_lines else "",
        "响应:\n" + "\n".join(resp_lines) if resp_lines else "",
    ]
    return ParsedBlock(
        text="\n".join(part for part in body_parts if part),
        block_type="endpoint",
        section_path=f"{spec_title} > {method.upper()} {path}",
        metadata={"method": method.upper(), "path": path, "tags": op.get("tags") or []},
    )


def _parse_openapi_spec(data: dict[str, Any]) -> ParsedDocument:
    info = data.get("info") or {}
    spec_title = info.get("title", "OpenAPI 规范")
    spec_ver = info.get("version", "")
    blocks: list[ParsedBlock] = []
    if info.get("description"):
        blocks.append(
            ParsedBlock(
                text=f"API 规范：{spec_title} {spec_ver}\n{info['description']}",
                block_type="text",
                section_path=f"{spec_title} > 概述",
            )
        )
    for path, methods in data["paths"].items():
        if not isinstance(methods, dict):
            continue
        for method, op in methods.items():
            if method.lower() in _HTTP_METHODS and isinstance(op, dict):
                blocks.append(_format_openapi_endpoint(spec_title, path, method, op))
    plain = "\n\n".join(b.text for b in blocks)
    return ParsedDocument(
        source_type="openapi",
        plain_text=plain,
        blocks=blocks,
        metadata={"endpoint_count": len(blocks), "spec_title": spec_title},
    )


def parse_openapi_or_json(text: str, source_type: str = "json") -> ParsedDocument:
    """解析 OpenAPI (YAML/JSON) 或通用 JSON，按接口路径或顶层节点语义结构化。"""
    try:
        data = json.loads(text) if text.strip().startswith(("{", "[")) else yaml.safe_load(text)
    except Exception as exc:  # noqa: BLE001
        raise AppError(400, "DOCUMENT_PARSE_FAILED", f"JSON/OpenAPI 解析失败：{exc}") from exc

    if isinstance(data, dict) and ("openapi" in data or "swagger" in data) and isinstance(data.get("paths"), dict):
        return _parse_openapi_spec(data)

    blocks: list[ParsedBlock] = []
    if isinstance(data, dict):
        for key, val in data.items():
            serialized = json.dumps(val, ensure_ascii=False, indent=2) if isinstance(val, (dict, list)) else str(val)
            blocks.append(ParsedBlock(text=f"{key}: {serialized}", block_type="code", section_path=str(key)))
    else:
        blocks.append(ParsedBlock(text=json.dumps(data, ensure_ascii=False, indent=2), block_type="code", section_path="JSON"))
    plain = "\n\n".join(b.text for b in blocks)
    return ParsedDocument(source_type=source_type, plain_text=plain, blocks=blocks, metadata={"parser": "json"})
