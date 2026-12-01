"""多格式文档解析器（PDF / Word / Markdown / TXT / Excel / CSV / JSON / OpenAPI）。

设计原则：
- 使用轻量成熟库（pypdf / python-docx / openpyxl / PyYAML / 标准库 csv & json），
  不强制在主服务安装 PyTorch/OCR 等重型依赖；
- 保留来源页码（page_number）、标题层级（section_path）与表格 Markdown 结构；
- 预留可选外部 Docling Serve（SERVICE_INTEGRATION）HTTP 适配入口用于复杂版面 PDF。
"""
from __future__ import annotations

import csv
import io
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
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


@dataclass
class ParsedBlock:
    """解析后的结构化内容块（保留页码、章节路径与块类型）。"""

    text: str
    block_type: str = "text"  # text / table / code / endpoint
    section_path: str = ""
    page_number: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ParsedDocument:
    """文档解析统一产物。"""

    source_type: str
    plain_text: str
    blocks: list[ParsedBlock]
    metadata: dict[str, Any] = field(default_factory=dict)


EXTENSION_TYPE_MAP = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "txt",
    ".log": "txt",
    ".pdf": "pdf",
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".csv": "csv",
    ".json": "json",
    ".yaml": "openapi",
    ".yml": "openapi",
}


def detect_source_type(filename: str | None = None, explicit_type: str | None = None, raw_text: str = "") -> str:
    """根据显式类型、文件扩展名与内容特征判定文档格式。"""
    if explicit_type:
        norm = explicit_type.strip().lower()
        if norm in {"md", "markdown"}:
            return "markdown"
        if norm in {"text", "txt"}:
            return "txt"
        if norm in {"word", "docx"}:
            return "docx"
        if norm in {"excel", "xlsx"}:
            return "xlsx"
        if norm in {"pdf", "csv", "json", "openapi", "business_asset"}:
            return norm
    if filename:
        ext = Path(filename).suffix.lower()
        if ext in EXTENSION_TYPE_MAP:
            detected = EXTENSION_TYPE_MAP[ext]
            if detected == "json" and ('"openapi"' in raw_text or '"swagger"' in raw_text):
                return "openapi"
            return detected
    if raw_text.strip().startswith("{") and ('"openapi"' in raw_text or '"swagger"' in raw_text):
        return "openapi"
    return "markdown"


def _rows_to_markdown_table(rows: list[list[str]]) -> str:
    """将二维表数据格式化为标准 Markdown 表格，保留列头与单元格对齐。"""
    cleaned = [[str(cell or "").replace("\n", " ").replace("|", "\\|").strip() for cell in row] for row in rows]
    cleaned = [row for row in cleaned if any(cell for cell in row)]
    if not cleaned:
        return ""
    max_cols = max(len(r) for r in cleaned)
    normalized = [r + [""] * (max_cols - len(r)) for r in cleaned]
    header = normalized[0]
    sep = ["---"] * max_cols
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(sep) + " |",
    ]
    for row in normalized[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _decode_bytes(raw_bytes: bytes) -> str:
    """兼容 UTF-8 / UTF-8-BOM / GB18030 解码文本字节。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def parse_markdown_or_text(text: str, source_type: str = "markdown") -> ParsedDocument:
    """解析 Markdown / TXT，识别多级标题路径、代码块与 Markdown 表格。"""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    heading_stack: list[tuple[int, str]] = []
    blocks: list[ParsedBlock] = []
    buf: list[str] = []
    in_code = False
    code_buf: list[str] = []
    table_buf: list[str] = []

    def current_section() -> str:
        return " > ".join(title for _, title in heading_stack)

    def flush_text() -> None:
        if buf:
            merged = "\n".join(buf).strip()
            if merged:
                blocks.append(ParsedBlock(text=merged, block_type="text", section_path=current_section()))
            buf.clear()

    def flush_table() -> None:
        if table_buf:
            merged = "\n".join(table_buf).strip()
            if merged:
                blocks.append(ParsedBlock(text=merged, block_type="table", section_path=current_section()))
            table_buf.clear()

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_table()
            if in_code:
                code_buf.append(line)
                blocks.append(ParsedBlock(text="\n".join(code_buf), block_type="code", section_path=current_section()))
                code_buf.clear()
                in_code = False
            else:
                flush_text()
                in_code = True
                code_buf.append(line)
            continue

        if in_code:
            code_buf.append(line)
            continue

        # 识别 Markdown 标题
        if source_type == "markdown" and stripped.startswith("#"):
            level = len(stripped) - len(stripped.lstrip("#"))
            title = stripped[level:].strip()
            if 1 <= level <= 6 and title:
                flush_text()
                flush_table()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, title))
                continue

        # 识别 Markdown 表格行
        if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
            flush_text()
            table_buf.append(line)
            continue
        elif table_buf:
            flush_table()

        if not stripped:
            flush_text()
        else:
            buf.append(line)

    if in_code and code_buf:
        blocks.append(ParsedBlock(text="\n".join(code_buf), block_type="code", section_path=current_section()))
    flush_table()
    flush_text()

    plain = "\n\n".join(b.text for b in blocks) if blocks else text.strip()
    return ParsedDocument(source_type=source_type, plain_text=plain, blocks=blocks, metadata={"block_count": len(blocks)})


def parse_pdf_bytes(raw_bytes: bytes) -> ParsedDocument:
    """使用 pypdf 解析 PDF，逐页提取文本并保留准确页码；可选调用外部 Docling Serve。"""
    docling_url = os.getenv("DOCLING_SERVE_URL", "").strip()
    if docling_url:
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
        except Exception:
            pass  # 外部 Docling 不可用时回退内置 pypdf

    reader = PdfReader(io.BytesIO(raw_bytes))
    blocks: list[ParsedBlock] = []
    for idx, page in enumerate(reader.pages, start=1):
        extracted = (page.extract_text() or "").strip()
        if not extracted:
            continue
        for para in [p.strip() for p in extracted.split("\n\n") if p.strip()]:
            blocks.append(
                ParsedBlock(
                    text=para,
                    block_type="text",
                    section_path=f"第 {idx} 页",
                    page_number=idx,
                )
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
            md_table = _rows_to_markdown_table(rows)
            if md_table:
                blocks.append(ParsedBlock(text=md_table, block_type="table", section_path=current_section()))

    plain = "\n\n".join(b.text for b in blocks)
    return ParsedDocument(source_type="docx", plain_text=plain, blocks=blocks, metadata={"parser": "python-docx"})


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
        if not rows:
            continue
        header = rows[0]
        body_rows = rows[1:]
        # 大表按每 25 行切分，并重复表头，保证每个切片都具备完整列语义
        batch_size = 25
        if not body_rows:
            md_tbl = _rows_to_markdown_table([header])
            blocks.append(
                ParsedBlock(text=md_tbl, block_type="table", section_path=f"工作表: {sheet_name}", page_number=sheet_idx)
            )
        else:
            for start in range(0, len(body_rows), batch_size):
                sub_rows = [header] + body_rows[start : start + batch_size]
                md_tbl = _rows_to_markdown_table(sub_rows)
                blocks.append(
                    ParsedBlock(
                        text=md_tbl,
                        block_type="table",
                        section_path=f"工作表: {sheet_name}（第 {start + 1}-{start + len(sub_rows) - 1} 行）",
                        page_number=sheet_idx,
                    )
                )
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
    blocks: list[ParsedBlock] = []
    if rows:
        header = rows[0]
        body = rows[1:]
        if not body:
            blocks.append(ParsedBlock(text=_rows_to_markdown_table([header]), block_type="table", section_path="CSV 表"))
        else:
            batch_size = 25
            for start in range(0, len(body), batch_size):
                sub = [header] + body[start : start + batch_size]
                blocks.append(
                    ParsedBlock(
                        text=_rows_to_markdown_table(sub),
                        block_type="table",
                        section_path=f"CSV（第 {start + 1}-{start + len(sub) - 1} 行）",
                    )
                )
    plain = "\n\n".join(b.text for b in blocks)
    return ParsedDocument(source_type="csv", plain_text=plain, blocks=blocks, metadata={"row_count": len(rows)})


def parse_openapi_or_json(text: str, source_type: str = "json") -> ParsedDocument:
    """解析 OpenAPI (YAML/JSON) 或通用 JSON，按接口路径或顶层节点语义结构化。"""
    try:
        data = json.loads(text) if text.strip().startswith(("{", "[")) else yaml.safe_load(text)
    except Exception as exc:  # noqa: BLE001
        raise AppError(400, "DOCUMENT_PARSE_FAILED", f"JSON/OpenAPI 解析失败：{exc}") from exc

    blocks: list[ParsedBlock] = []
    if isinstance(data, dict) and ("openapi" in data or "swagger" in data) and isinstance(data.get("paths"), dict):
        info = data.get("info") or {}
        spec_title = info.get("title", "OpenAPI 规范")
        spec_ver = info.get("version", "")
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
                if method.lower() not in {"get", "post", "put", "patch", "delete", "head", "options"}:
                    continue
                if not isinstance(op, dict):
                    continue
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
                    f"- {code}: {r.get('description', '') if isinstance(r, dict) else r}"
                    for code, r in responses.items()
                ]
                body_parts = [
                    f"接口: {method.upper()} {path}",
                    f"摘要: {summary}" if summary else "",
                    f"分组: {tags}" if tags else "",
                    f"说明: {desc}" if desc else "",
                    "参数:\n" + "\n".join(param_lines) if param_lines else "",
                    "响应:\n" + "\n".join(resp_lines) if resp_lines else "",
                ]
                ep_text = "\n".join(part for part in body_parts if part)
                blocks.append(
                    ParsedBlock(
                        text=ep_text,
                        block_type="endpoint",
                        section_path=f"{spec_title} > {method.upper()} {path}",
                        metadata={"method": method.upper(), "path": path, "tags": op.get("tags") or []},
                    )
                )
        plain = "\n\n".join(b.text for b in blocks)
        return ParsedDocument(
            source_type="openapi",
            plain_text=plain,
            blocks=blocks,
            metadata={"endpoint_count": len(blocks), "spec_title": spec_title},
        )

    # 通用 JSON 节点展开
    if isinstance(data, dict):
        for key, val in data.items():
            serialized = json.dumps(val, ensure_ascii=False, indent=2) if isinstance(val, (dict, list)) else str(val)
            blocks.append(ParsedBlock(text=f"{key}: {serialized}", block_type="code", section_path=str(key)))
    else:
        blocks.append(ParsedBlock(text=json.dumps(data, ensure_ascii=False, indent=2), block_type="code", section_path="JSON"))
    plain = "\n\n".join(b.text for b in blocks)
    return ParsedDocument(source_type=source_type, plain_text=plain, blocks=blocks, metadata={"parser": "json"})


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
    if raw_bytes is not None and not text_preview and (not filename or Path(filename).suffix.lower() not in {".pdf", ".docx", ".xlsx"}):
        text_preview = _decode_bytes(raw_bytes)

    resolved_type = detect_source_type(filename=filename, explicit_type=source_type, raw_text=text_preview)

    if resolved_type == "pdf":
        if raw_bytes is not None:
            return parse_pdf_bytes(raw_bytes)
        return parse_markdown_or_text(text_preview, source_type="pdf")
    if resolved_type == "docx":
        if raw_bytes is not None:
            return parse_docx_bytes(raw_bytes)
        return parse_markdown_or_text(text_preview, source_type="docx")
    if resolved_type == "xlsx":
        if raw_bytes is not None:
            return parse_xlsx_bytes(raw_bytes)
        return parse_markdown_or_text(text_preview, source_type="xlsx")
    if resolved_type == "csv":
        return parse_csv_text(text_preview)
    if resolved_type in {"json", "openapi"}:
        return parse_openapi_or_json(text_preview, source_type=resolved_type)
    return parse_markdown_or_text(text_preview, source_type=resolved_type)
