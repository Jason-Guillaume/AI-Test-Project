"""通用 XLSX 工作表读取：逐表表头行探测、合并单元格向下补齐、首行示例值提取与多工作表限流读取。

本模块只做与业务字段无关的纯读取；别名表由调用方注入，避免与解析服务形成循环依赖。
"""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.errors import AppError

HEADER_SCAN_MAX_ROW = 50
HEADER_SCAN_CANDIDATES = 15
HEADER_MAX_AVG_LEN = 24
SAMPLE_SCAN_ROWS = 5
SAMPLE_MAX_CHARS = 60

RawRow = tuple[int, dict[str, str]]
CellRange = tuple[int, int, int, int]  # (min_row, min_col, max_row, max_col), 1-based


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


def _build_vertical_merge_index(
    merged_ranges: Sequence[CellRange] | None, *, header_row: int, max_row_bound: int
) -> tuple[set[tuple[int, int]], dict[int, list[tuple[int, tuple[int, int]]]]]:
    """为表头下方数据区的纵向合并单元格构建流式补齐索引，限制展开行数防止极端大范围耗尽内存。"""
    anchors: set[tuple[int, int]] = set()
    fills_by_row: dict[int, list[tuple[int, tuple[int, int]]]] = {}
    if not merged_ranges:
        return anchors, fills_by_row
    for min_r, min_c, max_r, max_c in merged_ranges:
        if min_r <= header_row or max_r <= min_r:
            continue
        anchor = (min_r, min_c)
        anchors.add(anchor)
        capped_max_r = min(max_r, max_row_bound)
        for r in range(min_r, capped_max_r + 1):
            for c in range(min_c, max_c + 1):
                if r == min_r and c == min_c:
                    continue
                fills_by_row.setdefault(r, []).append((c, anchor))
    return anchors, fills_by_row


def read_sheet_rows(
    ws: Any,
    *,
    header_row: int,
    max_rows: int,
    row_limit: int,
    merged_ranges: Sequence[CellRange] | None = None,
) -> tuple[list[str], list[RawRow]]:
    """以指定行作表头流式读取非空数据行，自动补齐数据区纵向合并单元格并跳过纯空行。"""
    headers: list[str] = []
    rows: list[RawRow] = []
    anchors, fills_by_row = _build_vertical_merge_index(
        merged_ranges, header_row=header_row, max_row_bound=header_row + max(max_rows, 0) + 500
    )
    anchor_values: dict[tuple[int, int], str] = {}

    for idx, values in enumerate(ws.iter_rows(min_row=header_row, values_only=True), start=header_row):
        if idx == header_row:
            headers = deduplicate_headers([_cell_text(v) for v in values])
            continue
        raw_texts = ["" if val is None else str(val) for val in values]
        if anchors:
            for col_i, text in enumerate(raw_texts, start=1):
                if (idx, col_i) in anchors:
                    anchor_values[(idx, col_i)] = text
        # 仅当原始行存在至少一个非空单元格时才应用纵向合并补齐，绝不把纯空行伪造成数据行
        if not any(t.strip() for t in raw_texts):
            continue
        fill_map = dict(fills_by_row.get(idx, ()))
        row_dict: dict[str, str] = {}
        for col_i, header in enumerate(headers):
            if not header:
                continue
            val_text = raw_texts[col_i] if col_i < len(raw_texts) else ""
            if not val_text.strip() and (col_i + 1) in fill_map:
                val_text = anchor_values.get(fill_map[col_i + 1], "")
            row_dict[header] = val_text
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
    merged_ranges: Sequence[CellRange] | None = None,
) -> SheetData:
    row = header_row or detect_header_row(_scan_header_candidates(ws), aliases)
    headers, rows = read_sheet_rows(
        ws, header_row=row, max_rows=max_rows, row_limit=row_limit, merged_ranges=merged_ranges
    )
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
    sheet_header_rows: Mapping[str, int] | None = None,
    merged_ranges_by_sheet: Mapping[str, Sequence[CellRange]] | None = None,
) -> list[SheetData]:
    """逐个读取选中工作表，支持逐表独立表头行与合并单元格补齐，累计行数共享同一上限。"""
    sheets: list[SheetData] = []
    total = 0
    per_sheet_hdr = sheet_header_rows or {}
    merged_map = merged_ranges_by_sheet or {}
    for name in sheet_names:
        effective_header_row = per_sheet_hdr.get(name) or header_row
        data = read_sheet(
            wb[name],
            name,
            header_row=effective_header_row,
            aliases=aliases,
            max_rows=row_limit - total,
            row_limit=row_limit,
            merged_ranges=merged_map.get(name),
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
