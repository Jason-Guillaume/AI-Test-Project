"""测试用例原生双表无损 XLSX 交换格式、模板生成与压缩包安全限流工具。"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import openpyxl

from app.core.errors import AppError
from app.modules.test_management.models import TestCase
from app.modules.test_management.services.import_sheet_mapper import extract_merged_ranges_by_sheet
from app.modules.test_management.services.xlsx_sheet_reader import (
    SheetData,
    merge_headers,
    merge_sample_values,
    pick_default_sheet,
    read_sheet_rows,
    read_sheets,
)

NATIVE_FORMAT_VERSION = "atp-cases-v2"
CASES_SHEET = "Cases"
STEPS_SHEET = "Steps"
META_SHEET = "Meta"

MAX_IMPORT_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB
MAX_ARCHIVE_ENTRIES = 200
MAX_IMPORT_ROWS = 5000

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")

NATIVE_CASE_HEADERS = [
    "import_key",
    "suite_path",
    "title",
    "case_type",
    "category",
    "priority",
    "preconditions",
    "expected_result",
    "tags",
    "external_id",
    "requirement_key",
    "test_point_title",
    "review_status",
    "version",
    "test_data_json",
    "assertions_json",
    "api_method",
    "api_path",
]

NATIVE_STEP_HEADERS = ["import_key", "step_order", "action", "expected", "data_ref"]


@dataclass
class XlsxParseResult:
    available_sheets: list[str]
    is_native: bool
    sheets: list[SheetData] = field(default_factory=list)
    native_steps_by_key: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    @property
    def selected_sheets(self) -> list[str]:
        return [s.sheet_name for s in self.sheets]

    @property
    def selected_sheet(self) -> str:
        return self.sheets[0].sheet_name if self.sheets else ""

    @property
    def header_row(self) -> int:
        return self.sheets[0].header_row if self.sheets else 1

    @property
    def headers(self) -> list[str]:
        return merge_headers(self.sheets)

    @property
    def sample_values(self) -> dict[str, str]:
        return merge_sample_values(self.sheets)

    @property
    def rows(self) -> list[tuple[int, dict[str, str]]]:
        return [row for s in self.sheets for row in s.rows]


def validate_upload_limits(payload: bytes) -> None:
    """校验上传字节数上限，超限时返回 413。"""
    if len(payload) > MAX_IMPORT_BYTES:
        raise AppError(413, "IMPORT_FILE_TOO_LARGE", "上传文件超过 10MB 大小上限，请拆分后导入")
    if len(payload) == 0:
        raise AppError(400, "EMPTY_IMPORT_FILE", "上传文件为空，请选择包含数据的文件")


def validate_zip_archive(payload: bytes, *, label: str = "压缩包") -> None:
    """防御 Zip Bomb、畸形压缩包与超量条目。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise AppError(400, "INVALID_ARCHIVE", f"无效的{label}文件（无法识别为合法压缩归档）") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise AppError(400, "ARCHIVE_ENTRIES_EXCEEDED", f"{label}内部条目数超过安全上限（{MAX_ARCHIVE_ENTRIES}）")
        total_uncompressed = 0
        for info in infos:
            if info.file_size < 0:
                raise AppError(400, "INVALID_ARCHIVE", f"{label}包含非法条目大小")
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                raise AppError(400, "ARCHIVE_BOMB_DETECTED", f"{label}解压后体积超过 50MB 安全上限，已拦截")


def sanitize_csv_cell(value: Any) -> str:
    """CSV 公式注入防护：以 =/+/-/@/制表符/回车开头的值前置单引号。"""
    text = "" if value is None else str(value)
    stripped = text.lstrip(" ")
    if stripped and stripped[0] in FORMULA_PREFIXES:
        return f"'{text}"
    return text


def _write_text_row(ws: Any, row_idx: int, values: list[Any]) -> None:
    """逐单元格写入纯文本（t=inlineStr, number_format=@），杜绝公式执行且无损保真。"""
    for col_idx, val in enumerate(values, start=1):
        cell = ws.cell(row=row_idx, column=col_idx)
        cell.value = "" if val is None else str(val)
        cell.data_type = "s"
        cell.number_format = "@"


def _append_case_and_steps(
    ws_cases: Any,
    ws_steps: Any,
    case: TestCase,
    *,
    case_row: int,
    step_row: int,
    suite_path: str,
    req_key: str,
    point_title: str,
    api_method: str = "",
    api_path: str = "",
) -> int:
    import_key = case.external_id.strip() if case.external_id and case.external_id.strip() else f"CASE-{case.id}"
    _write_text_row(
        ws_cases,
        case_row,
        [
            import_key, suite_path, case.title, case.case_type, case.category, case.priority,
            case.preconditions or "", case.expected_result or "", ",".join(case.tags or []),
            case.external_id or "", req_key, point_title, case.review_status, str(case.version),
            json.dumps(case.test_data or {}, ensure_ascii=False) if case.test_data else "",
            json.dumps(case.assertions or [], ensure_ascii=False) if case.assertions else "",
            api_method,
            api_path,
        ],
    )
    for idx, st in enumerate(case.steps or [], start=1):
        if not isinstance(st, dict):
            continue
        _write_text_row(
            ws_steps,
            step_row,
            [
                import_key,
                str(st.get("order") or idx),
                str(st.get("action") or st.get("name") or ""),
                str(st.get("expected") or ""),
                str(st.get("data_ref") or ""),
            ],
        )
        step_row += 1
    return step_row


def build_native_xlsx(
    project_id: int,
    cases: list[TestCase],
    suite_paths: dict[int, str],
    *,
    scope_summary: str = "all",
    requirement_keys: dict[int, str] | None = None,
    point_titles: dict[int, str] | None = None,
    api_links: dict[int, tuple[str, str]] | None = None,
) -> bytes:
    """生成版本化双表原生 XLSX（Cases + Steps + Meta），所有文本单元强制纯文本防公式注入。"""
    wb = openpyxl.Workbook()
    ws_cases = wb.active
    ws_cases.title = CASES_SHEET
    ws_steps = wb.create_sheet(title=STEPS_SHEET)
    ws_meta = wb.create_sheet(title=META_SHEET)

    _write_text_row(ws_cases, 1, NATIVE_CASE_HEADERS)
    _write_text_row(ws_steps, 1, NATIVE_STEP_HEADERS)
    _write_text_row(ws_meta, 1, ["key", "value"])

    req_map = requirement_keys or {}
    point_map = point_titles or {}
    api_map = api_links or {}
    case_row, step_row = 2, 2
    for case in cases:
        api_method, api_path = api_map.get(case.api_definition_id, ("", "")) if case.api_definition_id else ("", "")
        step_row = _append_case_and_steps(
            ws_cases, ws_steps, case, case_row=case_row, step_row=step_row,
            suite_path=suite_paths.get(case.suite_id, "") if case.suite_id else "",
            req_key=req_map.get(case.requirement_id, "") if case.requirement_id else "",
            point_title=point_map.get(case.test_point_id, "") if case.test_point_id else "",
            api_method=api_method, api_path=api_path,
        )
        case_row += 1

    meta_rows = [
        ("format_version", NATIVE_FORMAT_VERSION),
        ("project_id", str(project_id)),
        ("scope_summary", scope_summary),
        ("exported_at", datetime.now(UTC).isoformat()),
        ("note", "原生双表无损交换格式；导入时不会自动恢复审批态、系统ID或归属权"),
    ]
    for m_idx, (k, v) in enumerate(meta_rows, start=2):
        _write_text_row(ws_meta, m_idx, [k, v])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_template_xlsx() -> bytes:
    """生成可直接填写与导入的原生双表 XLSX 示例模板。"""
    wb = openpyxl.Workbook()
    ws_cases = wb.active
    ws_cases.title = CASES_SHEET
    ws_steps = wb.create_sheet(title=STEPS_SHEET)
    ws_meta = wb.create_sheet(title=META_SHEET)

    _write_text_row(ws_cases, 1, NATIVE_CASE_HEADERS)
    _write_text_row(
        ws_cases,
        2,
        [
            "TC-DEMO-001", "核心交易/下单", "正常创建订单并扣减库存", "manual", "functional", "P0",
            "商品库存 >= 10，用户已登录", "订单创建成功并返回订单号，库存准确扣减", "smoke,order",
            "TC-DEMO-001", "", "", "draft", "1", "", "", "", "",
        ],
    )
    _write_text_row(ws_steps, 1, NATIVE_STEP_HEADERS)
    _write_text_row(ws_steps, 2, ["TC-DEMO-001", "1", "选择商品加入购物车", "购物车显示数量 1", "sku_001"])
    _write_text_row(ws_steps, 3, ["TC-DEMO-001", "2", "提交订单并完成支付", "返回 HTTP 201 且状态为已支付", "pay_ok"])
    _write_text_row(ws_meta, 1, ["key", "value"])
    _write_text_row(ws_meta, 2, ["format_version", NATIVE_FORMAT_VERSION])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_template_csv() -> bytes:
    """生成 UTF-8 BOM 标准 CSV 用例导入模板。"""
    sio = io.StringIO()
    writer = csv.writer(sio)
    writer.writerow([
        "套件", "标题", "类型", "分类", "优先级", "前置条件", "测试步骤", "步骤预期",
        "预期结果", "标签", "外部编号", "接口方法", "接口路径",
    ])
    writer.writerow([
        "核心交易/下单", "正常创建订单并扣减库存", "manual", "functional", "P0",
        "商品库存充足且已登录", "选择商品加入购物车\n提交订单并支付", "购物车数量加一\n返回订单编号",
        "订单创建成功且库存扣减", "smoke,order", "TC-CSV-001", "", "",
    ])
    return sio.getvalue().encode("utf-8-sig")


def _read_sheet_dicts(ws: Any) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    return read_sheet_rows(ws, header_row=1, max_rows=MAX_IMPORT_ROWS, row_limit=MAX_IMPORT_ROWS)


def _is_native_workbook(wb: Any) -> bool:
    names = set(wb.sheetnames)
    if not {CASES_SHEET, STEPS_SHEET, META_SHEET}.issubset(names):
        return False
    _, meta_rows = _read_sheet_dicts(wb[META_SHEET])
    for _, row in meta_rows:
        if row.get("key", "").strip() == "format_version" and row.get("value", "").strip() == NATIVE_FORMAT_VERSION:
            return True
    return False


def _parse_native_steps(ws_steps: Any) -> dict[str, list[dict[str, Any]]]:
    _, step_rows = _read_sheet_dicts(ws_steps)
    grouped: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for _, row in step_rows:
        key = row.get("import_key", "").strip()
        if not key:
            continue
        try:
            order = int(row.get("step_order", "").strip() or "0")
        except ValueError:
            order = 0
        step: dict[str, Any] = {
            "order": order or (len(grouped.get(key, [])) + 1),
            "action": row.get("action", ""),
            "expected": row.get("expected", ""),
        }
        data_ref = row.get("data_ref", "")
        if data_ref:
            step["data_ref"] = data_ref
        grouped.setdefault(key, []).append((step["order"], step))
    result: dict[str, list[dict[str, Any]]] = {}
    for key, pairs in grouped.items():
        pairs.sort(key=lambda item: item[0])
        result[key] = [{**st, "order": i} for i, (_, st) in enumerate(pairs, start=1)]
    return result


def _resolve_target_sheets(
    wb: Any,
    available: list[str],
    *,
    native_detected: bool,
    sheet_name: str | None,
    sheet_names: Sequence[str] | None,
    aliases: Collection[str],
) -> list[str]:
    requested = [n for n in (sheet_names or []) if n] or ([sheet_name] if sheet_name else [])
    if not requested:
        requested = [CASES_SHEET] if native_detected else [pick_default_sheet(wb, available, aliases)]
    missing = [n for n in requested if n not in available]
    if missing:
        raise AppError(
            400, "SHEET_NOT_FOUND", f"未找到工作表「{'、'.join(missing)}」，可用工作表：{', '.join(available)}"
        )
    return list(dict.fromkeys(requested))


def parse_xlsx_workbook(
    payload: bytes,
    *,
    sheet_name: str | None = None,
    sheet_names: Sequence[str] | None = None,
    header_row: int | None = None,
    sheet_header_rows: Mapping[str, int] | None = None,
    header_aliases: Collection[str] = (),
) -> XlsxParseResult:
    """安全解析原生双表或普通 XLSX（只读流式、禁执行公式、支持逐表独立表头行与合并单元格）。"""
    validate_upload_limits(payload)
    validate_zip_archive(payload, label="Excel")
    merged_ranges = extract_merged_ranges_by_sheet(payload)
    try:
        wb = openpyxl.load_workbook(io.BytesIO(payload), data_only=True, read_only=True)
    except Exception as exc:  # noqa: BLE001
        raise AppError(400, "INVALID_EXCEL_FILE", f"Excel 文件解析失败：{exc}") from exc

    try:
        available = list(wb.sheetnames)
        if not available:
            return XlsxParseResult(available_sheets=[], is_native=False)
        aliases = {a.strip().lower() for a in header_aliases}
        native_detected = _is_native_workbook(wb)
        targets = _resolve_target_sheets(
            wb, available, native_detected=native_detected,
            sheet_name=sheet_name, sheet_names=sheet_names, aliases=aliases,
        )
        use_native = native_detected and targets == [CASES_SHEET]
        sheets = read_sheets(
            wb,
            targets,
            header_row=1 if use_native else header_row,
            sheet_header_rows=None if use_native else sheet_header_rows,
            aliases=aliases,
            row_limit=MAX_IMPORT_ROWS,
            merged_ranges_by_sheet=None if use_native else merged_ranges,
        )
        return XlsxParseResult(
            available_sheets=available,
            is_native=use_native,
            sheets=sheets,
            native_steps_by_key=_parse_native_steps(wb[STEPS_SHEET]) if use_native else {},
        )
    finally:
        wb.close()
