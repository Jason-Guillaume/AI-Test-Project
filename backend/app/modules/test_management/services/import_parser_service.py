"""测试用例多格式（CSV / Excel / XMind）导入解析服务。"""
from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import defusedxml.ElementTree as DefusedET

from app.core.errors import AppError
from app.modules.test_management.services.native_workbook import (
    MAX_IMPORT_ROWS,
    parse_xlsx_workbook,
    validate_upload_limits,
    validate_zip_archive,
)
from app.modules.test_management.services.xlsx_sheet_reader import deduplicate_headers, extract_sample_values

DEFAULT_SUITE_NAME = "Imported"
SUITE_PATH_SEPARATOR = "/"
TAG_SEPARATORS = re.compile(r"[,;，；]")
CANDIDATE_DELIMITERS = ",;\t"
SNIFF_SAMPLE_CHARS = 4096
MAX_TITLE_LENGTH = 255
VALID_CASE_TYPES = {"manual", "api", "web", "script", "scenario"}
VALID_PRIORITIES = {"P0", "P1", "P2", "P3"}

XMIND_HEADERS = ["suite_path", "title", "priority", "preconditions", "steps", "expected_result", "tags"]
XMIND_STEP_PREFIXES = ("步骤:", "步骤：", "预期:", "预期：", "前置:", "前置：")
XMIND_PRIORITY_MARKERS = {
    "priority-1": "P0",
    "priority-2": "P1",
    "priority-3": "P2",
    "priority-4": "P3",
}

COLUMN_ALIASES: dict[str, str] = {
    "name": "title",
    "title": "title",
    "标题": "title",
    "用例标题": "title",
    "用例名称": "title",
    "suite": "suite_path",
    "suite_path": "suite_path",
    "section": "suite_path",
    "module": "suite_path",
    "套件": "suite_path",
    "所属模块": "suite_path",
    "模块": "suite_path",
    "功能模块": "suite_path",
    "目录": "suite_path",
    "import_key": "import_key",
    "case_type": "case_type",
    "type": "case_type",
    "类型": "case_type",
    "用例类型": "case_type",
    "priority": "priority",
    "优先级": "priority",
    "category": "category",
    "分类": "category",
    "测试类别": "category",
    "用例分类": "category",
    "preconditions": "preconditions",
    "前置条件": "preconditions",
    "前置": "preconditions",
    "steps": "steps",
    "步骤": "steps",
    "测试步骤": "steps",
    "执行步骤": "steps",
    "操作步骤": "steps",
    "step_expected": "step_expected",
    "步骤预期": "step_expected",
    "单步预期": "step_expected",
    "expected": "expected_result",
    "expected_result": "expected_result",
    "expected_results": "expected_result",
    "预期结果": "expected_result",
    "期望结果": "expected_result",
    "预期": "expected_result",
    "tags": "tags",
    "标签": "tags",
    "external_id": "external_id",
    "外部编号": "external_id",
    "用例编号": "external_id",
    "requirement_key": "requirement_key",
    "需求编号": "requirement_key",
    "关联需求": "requirement_key",
    "test_point_title": "test_point_title",
    "测试点": "test_point_title",
    "关联测试点": "test_point_title",
    "test_data_json": "test_data_json",
    "assertions_json": "assertions_json",
}

# 多列映射到同一标量字段时，用户显式映射的列优先于自动别名命中的列
SCALAR_TARGETS = frozenset({
    "import_key", "priority", "case_type", "category", "external_id",
    "requirement_key", "test_point_title", "test_data_json", "assertions_json",
})


@dataclass
class ImportSource:
    """统一的导入源数据：rows 为 (工作表名, 1-based 行号, 原始行) 三元组。"""

    headers: list[str]
    rows: list[tuple[str, int, dict[str, str]]]
    available_sheets: list[str] = field(default_factory=list)
    selected_sheets: list[str] = field(default_factory=list)
    header_row: int = 1
    is_native: bool = False
    native_steps: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    sample_values: dict[str, str] = field(default_factory=dict)


def decode_csv(payload: bytes) -> str:
    """兼容 UTF-8 BOM 与 Windows 编码解码 CSV 字节流。"""
    try:
        return payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        return payload.decode("gb18030", errors="replace")


def sniff_dialect(text: str) -> type[csv.Dialect]:
    """自动嗅探 CSV 分隔符。"""
    header = text[:SNIFF_SAMPLE_CHARS].splitlines()[0] if text.strip() else ""
    try:
        return csv.Sniffer().sniff(header, delimiters=CANDIDATE_DELIMITERS)
    except csv.Error:
        return csv.excel


def parse_tags(raw: str) -> list[str]:
    return [t.strip() for t in TAG_SEPARATORS.split(raw or "") if t.strip()]


def parse_steps(raw_steps: str, raw_step_expected: str = "") -> list[dict[str, Any]]:
    """解析步骤文本；仅当显式提供步骤预期列时才映射单步预期，绝不将整体预期误写为单步预期。"""
    actions = [line.strip() for line in (raw_steps or "").splitlines() if line.strip()]
    expected = [line.strip() for line in (raw_step_expected or "").splitlines() if line.strip()]
    if not actions:
        return []
    return [
        {
            "order": idx,
            "action": act,
            "expected": expected[idx - 1] if idx <= len(expected) else "",
        }
        for idx, act in enumerate(actions, start=1)
    ]


def detect_format(filename: str, explicit_format: str | None = None) -> str:
    if explicit_format and explicit_format.lower() in {"csv", "xlsx", "xmind"}:
        return explicit_format.lower()
    lower = (filename or "").lower()
    if lower.endswith(".csv"):
        return "csv"
    if lower.endswith(".xmind"):
        return "xmind"
    if lower.endswith((".xlsx", ".xlsm")):
        return "xlsx"
    raise AppError(400, "UNSUPPORTED_IMPORT_FORMAT", "仅支持 csv、xlsx 或 xmind 格式文件")


def build_field_mapping(headers: list[str], custom_mapping: dict[str, str] | None) -> dict[str, str]:
    """按表头顺序生成映射：显式映射严格生效（空值表示忽略），其余列回退自动别名。"""
    explicit = {k.strip().lower(): (v or "").strip() for k, v in (custom_mapping or {}).items() if k and k.strip()}
    mapping: dict[str, str] = {}
    auto_cols: set[str] = set()
    for h in headers:
        hl = h.strip().lower()
        if hl in explicit:
            if explicit[hl]:
                mapping[h] = explicit[hl]
        elif hl in COLUMN_ALIASES:
            mapping[h] = COLUMN_ALIASES[hl]
            auto_cols.add(h)
    explicit_scalars = {t for h, t in mapping.items() if h not in auto_cols and t in SCALAR_TARGETS}
    return {h: t for h, t in mapping.items() if not (h in auto_cols and t in explicit_scalars)}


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


def extract_import_source(
    fmt: str,
    payload: bytes,
    *,
    sheet_name: str | None = None,
    sheet_names: Sequence[str] | None = None,
    header_row: int | None = None,
) -> ImportSource:
    """按格式提取统一导入源（XLSX 支持多工作表与表头行探测）。"""
    if fmt == "xlsx":
        parsed = parse_xlsx_workbook(
            payload, sheet_name=sheet_name, sheet_names=sheet_names,
            header_row=header_row, header_aliases=COLUMN_ALIASES.keys(),
        )
        return ImportSource(
            headers=parsed.headers,
            rows=[(s.sheet_name, num, raw) for s in parsed.sheets for num, raw in s.rows],
            available_sheets=parsed.available_sheets,
            selected_sheets=parsed.selected_sheets,
            header_row=parsed.header_row,
            is_native=parsed.is_native,
            native_steps=parsed.native_steps_by_key,
            sample_values=parsed.sample_values,
        )
    headers, rows = extract_raw_rows_csv(payload) if fmt == "csv" else extract_raw_rows_xmind(payload)
    return ImportSource(
        headers=headers,
        rows=[("", num, raw) for num, raw in rows],
        sample_values=extract_sample_values(headers, rows),
    )


def extract_raw_rows_csv(payload: bytes) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    validate_upload_limits(payload)
    text = decode_csv(payload)
    try:
        reader = csv.reader(io.StringIO(text), dialect=sniff_dialect(text))
        raw_header = next(reader, None)
        if raw_header is None:
            return [], []
        headers = deduplicate_headers([h.strip() for h in raw_header])
        rows: list[tuple[int, dict[str, str]]] = []
        for idx, values in enumerate(reader, start=2):
            cleaned = {h: str(values[i]) if i < len(values) else "" for i, h in enumerate(headers) if h}
            if any(v.strip() for v in cleaned.values()):
                rows.append((idx, cleaned))
                if len(rows) > MAX_IMPORT_ROWS:
                    raise AppError(400, "IMPORT_ROW_LIMIT_EXCEEDED", f"导入行数超过单次上限（{MAX_IMPORT_ROWS} 行）")
        return [h for h in headers if h], rows
    except csv.Error as exc:
        raise AppError(400, "INVALID_CSV_FILE", f"CSV 文件解析失败：{exc}") from exc


def extract_raw_rows_xlsx(
    payload: bytes, *, sheet_name: str | None = None
) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    parsed = parse_xlsx_workbook(payload, sheet_name=sheet_name, header_aliases=COLUMN_ALIASES.keys())
    return parsed.headers, parsed.rows


def _extract_xmind_priority(markers: list[str]) -> str:
    priority = "P2"
    for marker in markers:
        for key, mapped in XMIND_PRIORITY_MARKERS.items():
            if key in marker:
                priority = mapped
    return priority


def _strip_prefix_value(text: str) -> str:
    return text.split(":", 1)[-1].split("：", 1)[-1].strip()


def _extract_xmind_case_details(children: list[dict[str, Any]], notes: str) -> tuple[str, str, str]:
    steps_list: list[str] = []
    expected_list: list[str] = []
    pre_list: list[str] = [notes.strip()] if notes.strip() else []
    for child in children:
        ct = str(child.get("title") or "").strip()
        if ct.startswith(("步骤:", "步骤：")):
            steps_list.append(_strip_prefix_value(ct))
        elif ct.startswith(("预期:", "预期：")):
            expected_list.append(_strip_prefix_value(ct))
        elif ct.startswith(("前置:", "前置：")):
            pre_list.append(_strip_prefix_value(ct))
    return "\n".join(pre_list), "\n".join(steps_list), "\n".join(expected_list)


def _is_xmind_case_node(children: list[dict[str, Any]]) -> bool:
    all_leaf = all(not ((c.get("children") or {}).get("attached") or []) for c in children)
    return all_leaf and any(
        str(c.get("title") or "").strip().startswith(XMIND_STEP_PREFIXES) for c in children
    )


def _walk_xmind_json_topic(
    topic: dict[str, Any], path: list[str], rows: list[tuple[int, dict[str, str]]]
) -> None:
    title = str(topic.get("title") or "").strip()
    children = (topic.get("children") or {}).get("attached") or []
    labels = topic.get("labels") or []
    markers = [str(m.get("markerId") or "") for m in (topic.get("markers") or [])]
    priority = _extract_xmind_priority(markers)
    notes = str(((topic.get("notes") or {}).get("plain") or {}).get("content", ""))

    if not children:
        if title:
            rows.append((
                len(rows) + 1,
                {
                    "suite_path": SUITE_PATH_SEPARATOR.join(path),
                    "title": title,
                    "priority": priority,
                    "preconditions": notes.strip(),
                    "steps": "",
                    "expected_result": "",
                    "tags": ",".join(str(x) for x in labels),
                },
            ))
        return

    if _is_xmind_case_node(children):
        preconditions, steps, expected_result = _extract_xmind_case_details(children, notes)
        rows.append((
            len(rows) + 1,
            {
                "suite_path": SUITE_PATH_SEPARATOR.join(path),
                "title": title,
                "priority": priority,
                "preconditions": preconditions,
                "steps": steps,
                "expected_result": expected_result,
                "tags": ",".join(str(x) for x in labels),
            },
        ))
        return

    next_path = [*path, title] if title else path
    for child in children:
        _walk_xmind_json_topic(child, next_path, rows)


def _extract_xmind_json(zf: zipfile.ZipFile, rows: list[tuple[int, dict[str, str]]]) -> None:
    sheets = json.loads(zf.read("content.json").decode("utf-8"))
    for sheet in sheets if isinstance(sheets, list) else []:
        root_topic = sheet.get("rootTopic")
        if isinstance(root_topic, dict):
            root_children = (root_topic.get("children") or {}).get("attached") or []
            for child in root_children:
                _walk_xmind_json_topic(child, [], rows)
                if len(rows) > MAX_IMPORT_ROWS:
                    raise AppError(400, "IMPORT_ROW_LIMIT_EXCEEDED", f"XMind 用例数超过单次上限（{MAX_IMPORT_ROWS} 行）")


def _extract_xmind_xml(zf: zipfile.ZipFile, rows: list[tuple[int, dict[str, str]]]) -> None:
    root = DefusedET.fromstring(zf.read("content.xml"))
    for topic in root.iter():
        if not topic.tag.endswith("topic"):
            continue
        title_elem = next((c for c in topic if c.tag.endswith("title")), None)
        sub_topics = [
            st for c in topic if c.tag.endswith("children") for ts in c for st in ts if st.tag.endswith("topic")
        ]
        if not sub_topics and title_elem is not None and (title_elem.text or "").strip():
            rows.append((
                len(rows) + 1,
                {
                    "suite_path": DEFAULT_SUITE_NAME,
                    "title": (title_elem.text or "").strip(),
                    "priority": "P2",
                    "preconditions": "",
                    "steps": "",
                    "expected_result": "",
                    "tags": "",
                },
            ))


def extract_raw_rows_xmind(payload: bytes) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    """安全解析 XMind 压缩包（支持 XMind Zen `content.json` 与传统 `content.xml`）。"""
    validate_upload_limits(payload)
    validate_zip_archive(payload, label="XMind")
    try:
        zf = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise AppError(400, "INVALID_XMIND_FILE", "无效的 XMind 压缩包文件") from exc

    rows: list[tuple[int, dict[str, str]]] = []
    with zf:
        names = set(zf.namelist())
        if "content.json" in names:
            _extract_xmind_json(zf, rows)
        elif "content.xml" in names:
            _extract_xmind_xml(zf, rows)
        else:
            raise AppError(400, "INVALID_XMIND_CONTENT", "XMind 文件缺少 content.json 或 content.xml")
    return list(XMIND_HEADERS), rows
