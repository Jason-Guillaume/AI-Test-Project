"""测试用例导入预览防漂移摘要校验、逐工作表汇总与预览组装辅助模块。"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.cases import ImportPreviewOut, ImportRowPreview, ImportSheetPreviewOut
from app.modules.test_management.services.api_case_matcher import ApiDefinitionMatcher
from app.modules.test_management.services.import_parser_service import ImportSource
from app.modules.test_management.services.import_validation_helpers import (
    build_lossy_warning,
    build_preview_item,
    load_association_maps,
)
from app.modules.test_management.services.xlsx_sheet_reader import SheetData


def compute_import_preview_digest(
    *,
    project_id: int,
    payload: bytes,
    file_format: str,
    selected_sheets: Sequence[str],
    sheet_header_rows: Mapping[str, int],
    sheet_mappings: Mapping[str, Mapping[str, str]],
    use_sheet_as_suite: bool,
    default_case_type: str,
    auto_bind_api: bool,
    duplicate_strategy: str,
) -> str:
    """生成锁定文件内容、选中工作表、逐表表头行与映射以及冲突策略的 SHA-256 预览摘要。"""
    file_sha256 = hashlib.sha256(payload).hexdigest()
    canonical: dict[str, Any] = {
        "project_id": project_id,
        "file_sha256": file_sha256,
        "file_format": file_format,
        "selected_sheets": list(selected_sheets),
        "sheet_header_rows": {k: int(sheet_header_rows[k]) for k in sorted(sheet_header_rows)},
        "sheet_mappings": {
            sheet: {col: str(val) for col, val in sorted(mapping.items())}
            for sheet, mapping in sorted(sheet_mappings.items())
        },
        "use_sheet_as_suite": bool(use_sheet_as_suite),
        "default_case_type": str(default_case_type),
        "auto_bind_api": bool(auto_bind_api),
        "duplicate_strategy": str(duplicate_strategy),
    }
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def verify_import_preview_digest(expected_digest: str | None, actual_digest: str) -> None:
    """确认阶段若携带预览摘要则强制校验，任何文件/映射/策略漂移均返回 409 要求重新预览。"""
    if expected_digest is None or not expected_digest.strip():
        return
    if expected_digest.strip() != actual_digest:
        raise AppError(
            409,
            "IMPORT_PREVIEW_DIGEST_MISMATCH",
            "导入预览快照已失效（文件、所选工作表、逐表映射或重复策略已变更），请重新预览后再确认导入",
        )


def build_sheet_preview_summaries(
    sheets: Sequence[SheetData],
    sheet_mappings: Mapping[str, dict[str, str]],
    items: Sequence[ImportRowPreview],
    *,
    file_format: str,
) -> tuple[list[ImportSheetPreviewOut], list[str], dict[str, str]]:
    """汇总各工作表的表头、示例值、映射、缺必填列与行数统计。"""
    items_by_sheet: dict[str, list[ImportRowPreview]] = {}
    for item in items:
        items_by_sheet.setdefault(item.sheet_name, []).append(item)

    summaries: list[ImportSheetPreviewOut] = []
    merged_mapping: dict[str, str] = {}
    sheets_missing_title: list[str] = []

    for sheet in sheets:
        applied = sheet_mappings.get(sheet.sheet_name, {})
        for col, target in applied.items():
            merged_mapping.setdefault(col, target)
        missing = [] if file_format == "xmind" or "title" in applied.values() else ["title"]
        if missing:
            sheets_missing_title.append(sheet.sheet_name)
        sheet_items = items_by_sheet.get(sheet.sheet_name, [])
        valid_count = sum(1 for it in sheet_items if it.valid)
        dup_count = sum(1 for it in sheet_items if it.duplicate_case_id is not None or it.duplicate_reason)
        summaries.append(
            ImportSheetPreviewOut(
                sheet_name=sheet.sheet_name,
                header_row=sheet.header_row,
                headers=list(sheet.headers),
                sample_values=dict(sheet.sample_values),
                applied_mapping=dict(applied),
                missing_required_fields=missing,
                total_rows=len(sheet_items),
                valid_rows=valid_count,
                invalid_rows=len(sheet_items) - valid_count,
                duplicate_rows=dup_count,
            )
        )

    top_missing = ["title"] if sheets and len(sheets_missing_title) == len(sheets) else (
        ["title"] if sheets_missing_title and not items else []
    )
    return summaries, top_missing, merged_mapping


def build_import_preview_items(
    db: Session,
    project_id: int,
    source: ImportSource,
    sheet_mappings: Mapping[str, dict[str, str]],
    *,
    file_format: str,
    use_sheet_as_suite: bool,
    default_case_type: str = "manual",
    auto_bind_api: bool = False,
) -> list[ImportRowPreview]:
    """按每个工作表自身的映射规则逐行校验与解析，不静默丢弃缺标题工作表的行错误。"""
    existing_rows = db.execute(
        select(TestCase.id, TestCase.title, TestCase.external_id).where(
            TestCase.project_id == project_id, TestCase.deleted_at.is_(None)
        )
    ).all()
    by_title = {title.strip().lower(): cid for cid, title, _ in existing_rows}
    by_ext = {ext.strip().lower(): cid for cid, _, ext in existing_rows if ext}
    req_by_key, ambiguous_req_keys, points_by_req_title, points_by_title = load_association_maps(db, project_id)
    needs_api_matcher = auto_bind_api or any("api_path" in m.values() for m in sheet_mappings.values())
    api_matcher = ApiDefinitionMatcher.from_db(db, project_id) if needs_api_matcher else None
    seen_in_file: set[str] = set()
    seen_ext_in_file: set[str] = set()
    suite_by_sheet = use_sheet_as_suite and len(source.selected_sheets) > 1

    items: list[ImportRowPreview] = []
    for sheet in source.sheets:
        applied = sheet_mappings.get(sheet.sheet_name, {})
        missing_sheet_title = file_format != "xmind" and "title" not in applied.values()
        for row_num, raw in sheet.rows:
            if missing_sheet_title:
                items.append(
                    ImportRowPreview(
                        row=row_num, sheet_name=sheet.sheet_name, valid=False,
                        errors=[f"工作表「{sheet.sheet_name or '默认'}」缺少标题列映射（title / 标题）"],
                    )
                )
                continue
            items.append(
                build_preview_item(
                    row_num, raw, applied, by_title=by_title, by_ext=by_ext,
                    seen_in_file=seen_in_file, seen_ext_in_file=seen_ext_in_file,
                    native_steps_by_key=source.native_steps, req_by_key=req_by_key,
                    ambiguous_req_keys=ambiguous_req_keys, points_by_req_title=points_by_req_title,
                    points_by_title=points_by_title, sheet_name=sheet.sheet_name,
                    suite_prefix=sheet.sheet_name if suite_by_sheet else "",
                    default_case_type=default_case_type, api_matcher=api_matcher, auto_bind_api=auto_bind_api,
                )
            )
    return items


def assemble_import_preview_out(
    *,
    project_id: int,
    payload: bytes,
    file_format: str,
    source: ImportSource,
    sheet_mappings: Mapping[str, dict[str, str]],
    items: list[ImportRowPreview],
    use_sheet_as_suite: bool,
    default_case_type: str,
    auto_bind_api: bool,
    duplicate_strategy: str,
) -> ImportPreviewOut:
    """组装完整导入预览响应（含逐表预览汇总、防漂移摘要与未解析便携接口计数）。"""
    sheet_previews, top_missing, merged_mapping = build_sheet_preview_summaries(
        source.sheets, sheet_mappings, items, file_format=file_format
    )
    resolved_header_rows = {s.sheet_name: s.header_row for s in source.sheets}
    digest = compute_import_preview_digest(
        project_id=project_id, payload=payload, file_format=file_format,
        selected_sheets=source.selected_sheets, sheet_header_rows=resolved_header_rows,
        sheet_mappings=sheet_mappings, use_sheet_as_suite=use_sheet_as_suite,
        default_case_type=default_case_type, auto_bind_api=auto_bind_api,
        duplicate_strategy=duplicate_strategy,
    )
    valid_rows = sum(1 for item in items if item.valid)
    duplicate_rows = sum(1 for item in items if item.duplicate_case_id is not None or item.duplicate_reason)
    unresolved_api_links = sum(1 for item in items if item.api_link_unresolved)
    selected_sheet = source.selected_sheets[0] if source.selected_sheets else None
    return ImportPreviewOut(
        file_format=file_format,  # type: ignore[arg-type]
        available_sheets=source.available_sheets,
        selected_sheet=selected_sheet,
        selected_sheets=source.selected_sheets,
        header_row=source.header_row,
        sheet_previews=sheet_previews,
        is_native_format=source.is_native,
        lossy_warning=build_lossy_warning(
            file_format, is_native=source.is_native, selected_sheet="、".join(source.selected_sheets) or None
        ),
        detected_headers=source.headers,
        sample_values=source.sample_values,
        applied_mapping=merged_mapping,
        missing_required_fields=top_missing,
        preview_digest=digest,
        duplicate_strategy=duplicate_strategy,
        unresolved_api_links=unresolved_api_links,
        total_rows=len(items),
        valid_rows=valid_rows,
        invalid_rows=len(items) - valid_rows,
        duplicate_rows=duplicate_rows,
        items=items,
    )
