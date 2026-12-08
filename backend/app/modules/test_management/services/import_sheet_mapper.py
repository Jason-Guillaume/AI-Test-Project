"""多工作表导入参数解析（工作表列表、逐表表头行、逐表字段映射）与 XLSX 合并单元格安全解析。"""
from __future__ import annotations

import io
import json
import posixpath
import re
import zipfile
from collections.abc import Callable, Mapping, Sequence

import defusedxml.ElementTree as DefusedET

from app.core.errors import AppError
from app.modules.test_management.services.xlsx_sheet_reader import HEADER_SCAN_MAX_ROW, CellRange, SheetData

_CELL_REF_RE = re.compile(r"^([A-Za-z]+)([0-9]+)$")

COLUMN_ALIASES: dict[str, str] = {
    "name": "title", "title": "title", "标题": "title", "用例标题": "title", "用例名称": "title",
    "suite": "suite_path", "suite_path": "suite_path", "section": "suite_path", "module": "suite_path",
    "套件": "suite_path", "所属模块": "suite_path", "模块": "suite_path", "功能模块": "suite_path", "目录": "suite_path",
    "import_key": "import_key",
    "case_type": "case_type", "type": "case_type", "类型": "case_type", "用例类型": "case_type",
    "priority": "priority", "优先级": "priority",
    "category": "category", "分类": "category", "测试类别": "category", "用例分类": "category",
    "preconditions": "preconditions", "前置条件": "preconditions", "前置": "preconditions",
    "steps": "steps", "步骤": "steps", "测试步骤": "steps", "执行步骤": "steps", "操作步骤": "steps",
    "step_expected": "step_expected", "步骤预期": "step_expected", "单步预期": "step_expected",
    "expected": "expected_result", "expected_result": "expected_result", "expected_results": "expected_result",
    "预期结果": "expected_result", "期望结果": "expected_result", "预期": "expected_result",
    "tags": "tags", "标签": "tags",
    "external_id": "external_id", "外部编号": "external_id", "用例编号": "external_id",
    "requirement_key": "requirement_key", "需求编号": "requirement_key", "关联需求": "requirement_key",
    "test_point_title": "test_point_title", "测试点": "test_point_title", "关联测试点": "test_point_title",
    "test_data_json": "test_data_json", "测试数据": "test_data_json",
    "assertions_json": "assertions_json",
    "api_method": "api_method", "接口方法": "api_method", "请求方法": "api_method",
    "api_path": "api_path", "接口路径": "api_path", "请求路径": "api_path",
}

# 多列映射到同一标量字段时，用户显式映射的列优先于自动别名命中的列
SCALAR_TARGETS = frozenset({
    "import_key", "priority", "case_type", "category", "external_id",
    "requirement_key", "test_point_title", "test_data_json", "assertions_json",
    "api_method", "api_path",
})


def parse_sheet_names_json(raw: str | None) -> list[str] | None:
    """解析表单中的工作表名 JSON 数组；空值返回 None 以兼容单表 sheet_name 参数。"""
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError(400, "INVALID_SHEET_NAMES", f"sheet_names 不是合法 JSON：{exc}") from exc
    if not isinstance(parsed, list) or not all(isinstance(x, str) for x in parsed):
        raise AppError(400, "INVALID_SHEET_NAMES", "sheet_names 必须是字符串数组")
    names = [x for x in parsed if x.strip()]
    return names or None


def parse_sheet_header_rows_json(raw: str | None) -> dict[str, int] | None:
    """解析逐表表头行 JSON 对象（例如 `{"Sheet1": 2, "Sheet2": 4}`）。"""
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError(400, "INVALID_SHEET_HEADER_ROWS", f"sheet_header_rows 不是合法 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise AppError(400, "INVALID_SHEET_HEADER_ROWS", "sheet_header_rows 必须是工作表名到行号的 JSON 对象")
    result: dict[str, int] = {}
    for k, v in parsed.items():
        if not isinstance(k, str) or not k.strip():
            continue
        if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > HEADER_SCAN_MAX_ROW:
            raise AppError(
                400,
                "INVALID_SHEET_HEADER_ROWS",
                f"工作表「{k}」的表头行号必须是 1 到 {HEADER_SCAN_MAX_ROW} 之间的整数",
            )
        result[k] = v
    return result or None


def parse_sheet_field_mappings_json(raw: str | None) -> dict[str, dict[str, str]] | None:
    """解析逐表字段映射 JSON 对象（例如 `{"Sheet1": {"列A": "title"}}`）。"""
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError(400, "INVALID_SHEET_FIELD_MAPPINGS", f"sheet_field_mappings 不是合法 JSON：{exc}") from exc
    if not isinstance(parsed, dict):
        raise AppError(400, "INVALID_SHEET_FIELD_MAPPINGS", "sheet_field_mappings 必须是工作表名到字段映射的 JSON 对象")
    result: dict[str, dict[str, str]] = {}
    for sheet_name, mapping in parsed.items():
        if not isinstance(sheet_name, str) or not isinstance(mapping, dict):
            raise AppError(400, "INVALID_SHEET_FIELD_MAPPINGS", f"工作表「{sheet_name}」的字段映射必须是 JSON 对象")
        result[sheet_name] = {str(col): str(target) for col, target in mapping.items()}
    return result or None


def resolve_per_sheet_mappings(
    sheets: Sequence[SheetData],
    global_mapping: Mapping[str, str] | None,
    sheet_mappings: Mapping[str, Mapping[str, str]] | None,
    build_mapping_fn: Callable[[list[str], dict[str, str] | None], dict[str, str]],
) -> dict[str, dict[str, str]]:
    """按工作表分别计算生效字段映射（单表显式映射优先覆盖全局映射）。"""
    resolved: dict[str, dict[str, str]] = {}
    per_sheet = sheet_mappings or {}
    for sheet in sheets:
        merged_custom: dict[str, str] = dict(global_mapping or {})
        if sheet.sheet_name in per_sheet:
            merged_custom.update(per_sheet[sheet.sheet_name])
        resolved[sheet.sheet_name] = build_mapping_fn(sheet.headers, merged_custom or None)
    return resolved


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx


def _parse_range_ref(ref: str) -> CellRange | None:
    parts = ref.split(":")
    if len(parts) != 2:
        return None
    m1 = _CELL_REF_RE.match(parts[0].strip())
    m2 = _CELL_REF_RE.match(parts[1].strip())
    if not m1 or not m2:
        return None
    c1, r1 = _col_letters_to_index(m1.group(1)), int(m1.group(2))
    c2, r2 = _col_letters_to_index(m2.group(1)), int(m2.group(2))
    return (min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2))


def _resolve_zip_sheet_paths(zf: zipfile.ZipFile) -> dict[str, str]:
    names = set(zf.namelist())
    if "xl/workbook.xml" not in names or "xl/_rels/workbook.xml.rels" not in names:
        return {}
    wb_root = DefusedET.fromstring(zf.read("xl/workbook.xml"))
    rels_root = DefusedET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rel_targets: dict[str, str] = {}
    for rel in rels_root.iter():
        if rel.tag.endswith("Relationship"):
            rid = rel.attrib.get("Id")
            target = rel.attrib.get("Target")
            if rid and target:
                rel_targets[rid] = target
    sheet_paths: dict[str, str] = {}
    for elem in wb_root.iter():
        if not elem.tag.endswith("sheet"):
            continue
        sheet_name = elem.attrib.get("name")
        rid = next((v for k, v in elem.attrib.items() if k.endswith("}id") or k == "id"), None)
        if not sheet_name or not rid or rid not in rel_targets:
            continue
        target = rel_targets[rid].lstrip("/")
        full = target if target.startswith("xl/") else posixpath.normpath(posixpath.join("xl", target))
        if full in names:
            sheet_paths[sheet_name] = full
    return sheet_paths


def extract_merged_ranges_by_sheet(payload: bytes) -> dict[str, list[CellRange]]:
    """安全解析 XLSX 压缩包中各工作表的 `<mergeCells>` 区间，避免退出 openpyxl 流式只读模式。"""
    result: dict[str, list[CellRange]] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            sheet_paths = _resolve_zip_sheet_paths(zf)
            for sheet_name, xml_path in sheet_paths.items():
                raw = zf.read(xml_path)
                if b"mergeCell" not in raw:
                    continue
                root = DefusedET.fromstring(raw)
                ranges: list[CellRange] = []
                for elem in root.iter():
                    if elem.tag.endswith("mergeCell"):
                        parsed = _parse_range_ref(elem.attrib.get("ref", ""))
                        if parsed is not None:
                            ranges.append(parsed)
                if ranges:
                    result[sheet_name] = ranges
    except Exception:  # noqa: BLE001
        return {}
    return result
