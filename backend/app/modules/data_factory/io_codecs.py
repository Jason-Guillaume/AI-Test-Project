"""测试数据集 JSON / CSV / Excel 内存导入导出编解码器（禁止任意本地文件系统访问）。"""
from __future__ import annotations

import base64
import csv
import io
import json
from typing import Any

import openpyxl

from app.core.errors import AppError


def import_records(fmt: str, content: str, *, is_base64: bool = False) -> list[dict[str, Any]]:
    """从 JSON / CSV / Excel（base64）解析测试数据集记录列表。"""
    fmt_l = fmt.lower()
    if fmt_l == "json":
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise AppError(400, "INVALID_JSON_DATASET", f"JSON 数据集解析失败：{exc}") from exc
        if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
            raise AppError(400, "INVALID_JSON_DATASET", "JSON 数据集必须是对象数组")
        return data[:500]

    if fmt_l == "csv":
        reader = csv.DictReader(io.StringIO(content))
        return [dict(row) for row in reader][:500]

    if fmt_l == "excel":
        try:
            raw_bytes = base64.b64decode(content) if is_base64 else content.encode("utf-8")
            wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
            ws = wb.active
            rows = list(ws.iter_rows(values_only=True))
        except Exception as exc:  # noqa: BLE001
            raise AppError(400, "INVALID_EXCEL_DATASET", f"Excel 数据集解析失败：{exc}") from exc
        if not rows:
            return []
        headers = [str(h).strip() if h is not None else f"col_{i}" for i, h in enumerate(rows[0])]
        records: list[dict[str, Any]] = []
        for row in rows[1:501]:
            if all(v is None for v in row):
                continue
            records.append({headers[i]: (row[i] if i < len(row) else None) for i in range(len(headers))})
        return records

    raise AppError(400, "UNSUPPORTED_DATASET_FORMAT", f"不支持的数据集格式：{fmt}")


def export_records(fmt: str, records: list[dict[str, Any]]) -> tuple[bytes, str, str]:
    """将测试数据集导出为 JSON / CSV / Excel 字节流，返回 (content_bytes, media_type, extension)。"""
    fmt_l = fmt.lower()
    if fmt_l == "json":
        payload = json.dumps(records, ensure_ascii=False, indent=2).encode("utf-8")
        return payload, "application/json; charset=utf-8", "json"

    headers: list[str] = []
    for rec in records:
        if isinstance(rec, dict):
            for k in rec.keys():
                if k not in headers:
                    headers.append(str(k))

    if fmt_l == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=headers or ["value"])
        writer.writeheader()
        for rec in records:
            if isinstance(rec, dict):
                writer.writerow({k: rec.get(k, "") for k in headers})
        return buf.getvalue().encode("utf-8"), "text/csv; charset=utf-8", "csv"

    if fmt_l == "excel":
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "dataset"
        if headers:
            ws.append(headers)
            for rec in records:
                if isinstance(rec, dict):
                    ws.append([rec.get(k) for k in headers])
        out = io.BytesIO()
        wb.save(out)
        return out.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"

    raise AppError(400, "UNSUPPORTED_DATASET_FORMAT", f"不支持的导出格式：{fmt}")
