"""通用 XLSX 工作表读取：表头行自动探测、首行示例值提取与多工作表限流合并读取。

本模块只做与业务字段无关的纯读取；别名表由调用方注入，避免与解析服务形成循环依赖。
"""
from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.errors import AppError

HEADER_SCAN_MAX_ROW = 50
HEADER_SCAN_CANDIDATES = 15
HEADER_MAX_AVG_LEN = 24
SAMPLE_SCAN_ROWS = 5
SAMPLE_MAX_CHARS = 60

RawRow = tuple[int, dict[str, str]]


@dataclass
class SheetData:
    sheet_name: str
    header_row: int
    headers: list[str]
    rows: list[RawRow]
    sample_values: dict[str, str]


@dataclass
class _RowScore:
    row: int
    non_empty_count: int
    alias_hits: int
    avg_len: float


def _cell_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _scan_header_candidates(ws: Any) -> list[tuple[int, list[str]]]:
    """读取前若干行中的非全空行（保留 1-based 原始行号）。"""
    candidates: list[tuple[int, list[str]]] = []
    for idx, values in enumerate(ws.iter_rows(max_row=HEADER_SCAN_MAX_ROW, values_only=True), start=1):
        texts = [_cell_text(v) for v in values]
        if any(texts):
            candidates.append((idx, texts))
            if len(candidates) >= HEADER_SCAN_CANDIDATES:
                break
    return candidates


def _score_row(row: int, texts: list[str], aliases: Collection[str]) -> _RowScore:
    filled = list(dict.fromkeys(t for t in texts if t))
    if not filled:
        return _RowScore(row, 0, 0, 0.0)
    hits = sum(1 for t in filled if t.lower() in aliases)
    return _RowScore(row, len(filled), hits, sum(len(t) for t in filled) / len(filled))


def detect_header_row(candidates: Sequence[tuple[int, list[str]]], aliases: Collection[str]) -> int:
    """按别名命中数优先、其次按短文本列数最多挑选表头行，均不满足时回退首个非空行。"""
    if not candidates:
        return 1
    scored = [_score_row(row, texts, aliases) for row, texts in candidates]
    multi = [s for s in scored if s.non_empty_count >= 2]
    best_hits = max((s.alias_hits for s in multi), default=0)
    if best_hits > 0:
        return next(s.row for s in multi if s.alias_hits == best_hits)
    short = [s for s in multi if s.avg_len <= HEADER_MAX_AVG_LEN]
    if short:
        best_count = max(s.non_empty_count for s in short)
        return next(s.row for s in short if s.non_empty_count == best_count)
    return candidates[0][0]


def deduplicate_headers(raw_headers: Sequence[str]) -> list[str]:
    """为同名表头追加递增序号消歧，保留空字符串占位以维持列索引对齐。"""
    reserved = {h for h in raw_headers if h}
    seen: set[str] = set()
    result: list[str] = []
    for raw in raw_headers:
        if not raw:
            result.append("")
            continue
        if raw not in seen:
            seen.add(raw)
            result.append(raw)
            continue
        suffix = 2
        while f"{raw} ({suffix})" in seen or f"{raw} ({suffix})" in reserved:
            suffix += 1
        unique = f"{raw} ({suffix})"
        seen.add(unique)
        result.append(unique)
    return result


def read_sheet_rows(
    ws: Any, *, header_row: int, max_rows: int, row_limit: int
) -> tuple[list[str], list[RawRow]]:
    """以指定行作表头，从下一行起流式读取非空数据行；超过剩余配额立即中止。"""
    headers: list[str] = []
    rows: list[RawRow] = []
    for idx, values in enumerate(ws.iter_rows(min_row=header_row, values_only=True), start=header_row):
        if idx == header_row:
            headers = deduplicate_headers([_cell_text(v) for v in values])
            continue
        row_dict: dict[str, str] = {}
        for col_i, header in enumerate(headers):
            if header:
                val = values[col_i] if col_i < len(values) else None
                row_dict[header] = "" if val is None else str(val)
        if any(v.strip() for v in row_dict.values()):
            rows.append((idx, row_dict))
            if len(rows) > max_rows:
                raise AppError(400, "IMPORT_ROW_LIMIT_EXCEEDED", f"导入行数超过单次上限（{row_limit} 行）")
    return [h for h in headers if h], rows


def extract_sample_values(headers: Sequence[str], rows: Sequence[RawRow]) -> dict[str, str]:
    """取表头下方前若干条数据中每列首个非空值（截断展示）。"""
    samples: dict[str, str] = {}
    for _, row in rows[:SAMPLE_SCAN_ROWS]:
        for header in headers:
            value = row.get(header, "").strip()
            if header not in samples and value:
                samples[header] = value[:SAMPLE_MAX_CHARS]
    return samples


def read_sheet(
    ws: Any,
    sheet_name: str,
    *,
    header_row: int | None,
    aliases: Collection[str],
    max_rows: int,
    row_limit: int,
) -> SheetData:
    row = header_row or detect_header_row(_scan_header_candidates(ws), aliases)
    headers, rows = read_sheet_rows(ws, header_row=row, max_rows=max_rows, row_limit=row_limit)
    return SheetData(sheet_name, row, headers, rows, extract_sample_values(headers, rows))


def pick_default_sheet(wb: Any, available: Sequence[str], aliases: Collection[str]) -> str:
    """优先选首个命中 >=2 个列别名的工作表，防封面/目录表误选；无则回退首个命中 >=1 个或首表。"""
    first_single_hit: str | None = None
    for name in available:
        candidates = _scan_header_candidates(wb[name])
        if not candidates:
            continue
        best = detect_header_row(candidates, aliases)
        hits = _score_row(best, dict(candidates)[best], aliases).alias_hits
        if hits >= 2:
            return name
        if hits == 1 and first_single_hit is None:
            first_single_hit = name
    return first_single_hit or available[0]


def read_sheets(
    wb: Any,
    sheet_names: Sequence[str],
    *,
    header_row: int | None,
    aliases: Collection[str],
    row_limit: int,
) -> list[SheetData]:
    """逐个读取选中工作表，累计行数共享同一上限。"""
    sheets: list[SheetData] = []
    total = 0
    for name in sheet_names:
        data = read_sheet(
            wb[name], name, header_row=header_row, aliases=aliases,
            max_rows=row_limit - total, row_limit=row_limit,
        )
        total += len(data.rows)
        sheets.append(data)
    return sheets


def merge_headers(sheets: Sequence[SheetData]) -> list[str]:
    return list(dict.fromkeys(h for s in sheets for h in s.headers))


def merge_sample_values(sheets: Sequence[SheetData]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for sheet in sheets:
        for header, value in sheet.sample_values.items():
            merged.setdefault(header, value)
    return merged
