"""测试用例原生双表无损 XLSX 交换格式、模板生成与压缩包安全限流工具。"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import openpyxl

from app.core.errors import AppError
from app.modules.test_management.models import TestCase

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
]

NATIVE_STEP_HEADERS = ["import_key", "step_order", "action", "expected", "data_ref"]


@dataclass
class XlsxParseResult:
    available_sheets: list[str]
    selected_sheet: str
    is_native: bool
    headers: list[str]
    rows: list[tuple[int, dict[str, str]]]
    native_steps_by_key: dict[str, list[dict[str, Any]]]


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
    case_row, step_row = 2, 2
    for case in cases:
        step_row = _append_case_and_steps(
            ws_cases,
            ws_steps,
            case,
            case_row=case_row,
            step_row=step_row,
            suite_path=suite_paths.get(case.suite_id, "") if case.suite_id else "",
            req_key=req_map.get(case.requirement_id, "") if case.requirement_id else "",
            point_title=point_map.get(case.test_point_id, "") if case.test_point_id else "",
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
            "TC-DEMO-001",
            "核心交易/下单",
            "正常创建订单并扣减库存",
            "manual",
            "functional",
            "P0",
            "商品库存 >= 10，用户已登录",
            "订单创建成功并返回订单号，库存准确扣减",
            "smoke,order",
            "TC-DEMO-001",
            "",
            "",
            "draft",
            "1",
            "",
            "",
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
    writer.writerow(["套件", "标题", "类型", "分类", "优先级", "前置条件", "测试步骤", "步骤预期", "预期结果", "标签", "外部编号"])
    writer.writerow([
        "核心交易/下单",
        "正常创建订单并扣减库存",
        "manual",
        "functional",
        "P0",
        "商品库存充足且已登录",
        "选择商品加入购物车\n提交订单并支付",
        "购物车数量加一\n返回订单编号",
        "订单创建成功且库存扣减",
        "smoke,order",
        "TC-CSV-001",
    ])
    return sio.getvalue().encode("utf-8-sig")


def _read_sheet_dicts(ws: Any) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    it = ws.iter_rows(values_only=True)
    header_raw = next(it, None)
    if header_raw is None:
        return [], []
    headers = [str(h).strip() if h is not None else "" for h in header_raw]
    rows: list[tuple[int, dict[str, str]]] = []
    for idx, values in enumerate(it, start=2):
        if len(rows) >= MAX_IMPORT_ROWS:
            raise AppError(400, "IMPORT_ROW_LIMIT_EXCEEDED", f"导入行数超过单次上限（{MAX_IMPORT_ROWS} 行）")
        row_dict: dict[str, str] = {}
        for col_i, header in enumerate(headers):
            if not header:
                continue
            val = values[col_i] if col_i < len(values) else ""
            row_dict[header] = "" if val is None else str(val)
        if any(v.strip() for v in row_dict.values()):
            rows.append((idx, row_dict))
    return [h for h in headers if h], rows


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


def parse_xlsx_workbook(payload: bytes, *, sheet_name: str | None = None) -> XlsxParseResult:
    """安全解析原生双表或单表 XLSX（只读流式、禁执行公式、支持工作表选择）。"""
    validate_upload_limits(payload)
    validate_zip_archive(payload, label="Excel")
    try:
        wb = openpyxl.load_workbook(io.BytesIO(payload), data_only=True, read_only=True)
    except Exception as exc:  # noqa: BLE001
        raise AppError(400, "INVALID_EXCEL_FILE", f"Excel 文件解析失败：{exc}") from exc

    try:
        available = list(wb.sheetnames)
        if not available:
            return XlsxParseResult([], "", False, [], [], {})
        native_detected = _is_native_workbook(wb)
        target_sheet = sheet_name or (CASES_SHEET if native_detected else available[0])
        if target_sheet not in available:
            raise AppError(400, "SHEET_NOT_FOUND", f"未找到工作表「{target_sheet}」，可用工作表：{', '.join(available)}")
        use_native = native_detected and target_sheet == CASES_SHEET
        headers, rows = _read_sheet_dicts(wb[target_sheet])
        native_steps = _parse_native_steps(wb[STEPS_SHEET]) if use_native else {}
        return XlsxParseResult(
            available_sheets=available,
            selected_sheet=target_sheet,
            is_native=use_native,
            headers=headers,
            rows=rows,
            native_steps_by_key=native_steps,
        )
    finally:
        wb.close()
