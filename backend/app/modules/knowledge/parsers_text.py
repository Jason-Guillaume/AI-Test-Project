"""文本、Markdown 解析与公共解析数据结构/工具函数。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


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

_EXPLICIT_TYPE_ALIASES = {
    "md": "markdown",
    "markdown": "markdown",
    "text": "txt",
    "txt": "txt",
    "word": "docx",
    "docx": "docx",
    "excel": "xlsx",
    "xlsx": "xlsx",
    "pdf": "pdf",
    "csv": "csv",
    "json": "json",
    "openapi": "openapi",
    "business_asset": "business_asset",
}


def detect_source_type(
    filename: str | None = None, explicit_type: str | None = None, raw_text: str = ""
) -> str:
    """根据显式类型、文件扩展名与内容特征判定文档格式。"""
    if explicit_type:
        mapped = _EXPLICIT_TYPE_ALIASES.get(explicit_type.strip().lower())
        if mapped:
            return mapped
    if filename:
        ext = Path(filename).suffix.lower()
        detected = EXTENSION_TYPE_MAP.get(ext)
        if detected:
            if detected == "json" and ('"openapi"' in raw_text or '"swagger"' in raw_text):
                return "openapi"
            return detected
    if raw_text.strip().startswith("{") and ('"openapi"' in raw_text or '"swagger"' in raw_text):
        return "openapi"
    return "markdown"


def rows_to_markdown_table(rows: list[list[str]]) -> str:
    """将二维表数据格式化为标准 Markdown 表格，保留列头与单元格对齐。"""
    cleaned = [
        [str(cell or "").replace("\n", " ").replace("|", "\\|").strip() for cell in row]
        for row in rows
    ]
    cleaned = [row for row in cleaned if any(cell for cell in row)]
    if not cleaned:
        return ""
    max_cols = max(len(r) for r in cleaned)
    normalized = [r + [""] * (max_cols - len(r)) for r in cleaned]
    header = normalized[0]
    sep = ["---"] * max_cols
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join(sep) + " |"]
    lines.extend("| " + " | ".join(row) + " |" for row in normalized[1:])
    return "\n".join(lines)


def decode_bytes(raw_bytes: bytes) -> str:
    """兼容 UTF-8 / UTF-8-BOM / GB18030 解码文本字节。"""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _parse_markdown_heading(stripped: str) -> tuple[int, str] | None:
    if not stripped.startswith("#"):
        return None
    level = len(stripped) - len(stripped.lstrip("#"))
    title = stripped[level:].strip()
    if 1 <= level <= 6 and title:
        return level, title
    return None


def _is_markdown_table_line(stripped: str) -> bool:
    return stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2


class _MarkdownParseState:
    """维护 Markdown/文本逐行状态机，降低单函数圈复杂度。"""

    def __init__(self, source_type: str) -> None:
        self.source_type = source_type
        self.heading_stack: list[tuple[int, str]] = []
        self.blocks: list[ParsedBlock] = []
        self.buf: list[str] = []
        self.in_code = False
        self.code_buf: list[str] = []
        self.table_buf: list[str] = []

    def current_section(self) -> str:
        return " > ".join(title for _, title in self.heading_stack)

    def flush_text(self) -> None:
        if not self.buf:
            return
        merged = "\n".join(self.buf).strip()
        if merged:
            self.blocks.append(ParsedBlock(text=merged, block_type="text", section_path=self.current_section()))
        self.buf.clear()

    def flush_table(self) -> None:
        if not self.table_buf:
            return
        merged = "\n".join(self.table_buf).strip()
        if merged:
            self.blocks.append(ParsedBlock(text=merged, block_type="table", section_path=self.current_section()))
        self.table_buf.clear()

    def handle_code_fence(self, line: str) -> None:
        self.flush_table()
        if self.in_code:
            self.code_buf.append(line)
            self.blocks.append(
                ParsedBlock(text="\n".join(self.code_buf), block_type="code", section_path=self.current_section())
            )
            self.code_buf.clear()
            self.in_code = False
        else:
            self.flush_text()
            self.in_code = True
            self.code_buf.append(line)

    def feed_line(self, line: str) -> None:
        stripped = line.strip()
        if stripped.startswith("```"):
            self.handle_code_fence(line)
            return
        if self.in_code:
            self.code_buf.append(line)
            return
        if self.source_type == "markdown":
            heading = _parse_markdown_heading(stripped)
            if heading is not None:
                self.flush_text()
                self.flush_table()
                level, title = heading
                while self.heading_stack and self.heading_stack[-1][0] >= level:
                    self.heading_stack.pop()
                self.heading_stack.append((level, title))
                return
        if _is_markdown_table_line(stripped):
            self.flush_text()
            self.table_buf.append(line)
            return
        if self.table_buf:
            self.flush_table()
        if not stripped:
            self.flush_text()
        else:
            self.buf.append(line)

    def finalize(self) -> list[ParsedBlock]:
        if self.in_code and self.code_buf:
            self.blocks.append(
                ParsedBlock(text="\n".join(self.code_buf), block_type="code", section_path=self.current_section())
            )
        self.flush_table()
        self.flush_text()
        return self.blocks


def parse_markdown_or_text(text: str, source_type: str = "markdown") -> ParsedDocument:
    """解析 Markdown / TXT，识别多级标题路径、代码块与 Markdown 表格。"""
    state = _MarkdownParseState(source_type)
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        state.feed_line(line)
    blocks = state.finalize()
    plain = "\n\n".join(b.text for b in blocks) if blocks else text.strip()
    return ParsedDocument(
        source_type=source_type,
        plain_text=plain,
        blocks=blocks,
        metadata={"block_count": len(blocks)},
    )
