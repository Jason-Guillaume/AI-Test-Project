"""测试用例导入校验预览与确认入库服务（支持原生双表无损 XLSX、工作表选择与重复覆盖修复）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase, TestCaseRevision, TestPoint, TestRequirement, TestSuite
from app.modules.test_management.schemas.cases import (
    ImportConfirmOut,
    ImportPreviewOut,
    ImportRowPreview,
)
from app.modules.test_management.services.common import build_case_snapshot
from app.modules.test_management.services.import_parser_service import (
    build_field_mapping,
    detect_format,
    extract_raw_rows_csv,
    extract_raw_rows_xmind,
)
from app.modules.test_management.services.import_validation_helpers import (
    SuiteResolver,
    build_lossy_warning,
    build_preview_item,
)
from app.modules.test_management.services.native_workbook import parse_xlsx_workbook


def _overwrite_existing_case(
    db: Session,
    *,
    project_id: int,
    target_case_id: int,
    item: ImportRowPreview,
    resolver: SuiteResolver,
    file_format: str,
    user_id: int,
) -> bool:
    existing = db.scalar(
        select(TestCase).where(
            TestCase.id == target_case_id,
            TestCase.project_id == project_id,
            TestCase.deleted_at.is_(None),
        )
    )
    if existing is None:
        return False
    suite = resolver.resolve(item.suite_path)
    if suite is not None:
        existing.suite_id = suite.id
    if item.mapped_requirement_id is not None:
        existing.requirement_id = item.mapped_requirement_id
    if item.mapped_test_point_id is not None:
        existing.test_point_id = item.mapped_test_point_id
    existing.case_type = item.case_type
    existing.priority = item.priority
    existing.category = item.category
    existing.preconditions = item.preconditions
    existing.steps = item.steps
    existing.test_data = item.test_data
    existing.assertions = item.assertions
    existing.expected_result = item.expected_result
    existing.tags = item.tags
    existing.version += 1
    db.add(
        TestCaseRevision(
            case_id=existing.id,
            version=existing.version,
            snapshot=build_case_snapshot(existing),
            changed_by=user_id,
            change_note=f"从 {file_format} 导入覆盖更新",
        )
    )
    return True


def _create_imported_case(
    db: Session,
    *,
    project_id: int,
    item: ImportRowPreview,
    resolver: SuiteResolver,
    default_suite_id: int | None,
    file_format: str,
    user_id: int,
) -> int:
    suite = resolver.resolve(item.suite_path)
    # 绝不从导入文件恢复审批态、系统 ID 或归属权，新导入用例统一为 draft
    case = TestCase(
        project_id=project_id,
        suite_id=suite.id if suite else default_suite_id,
        requirement_id=item.mapped_requirement_id,
        test_point_id=item.mapped_test_point_id,
        external_id=item.external_id,
        title=item.title,
        category=item.category,
        case_type=item.case_type,
        priority=item.priority,
        review_status="draft",
        preconditions=item.preconditions,
        steps=item.steps,
        test_data=item.test_data,
        assertions=item.assertions,
        expected_result=item.expected_result,
        tags=item.tags,
        created_by=user_id,
    )
    db.add(case)
    db.flush()
    db.add(
        TestCaseRevision(
            case_id=case.id,
            version=1,
            snapshot=build_case_snapshot(case),
            changed_by=user_id,
            change_note=f"从 {file_format} 导入创建",
        )
    )
    return case.id


def _apply_import_items(
    db: Session,
    *,
    project_id: int,
    items: list[ImportRowPreview],
    file_format: str,
    duplicate_strategy: str,
    default_suite_id: int | None,
    user_id: int,
) -> tuple[int, int, int, int, list[int], list[dict[str, Any]]]:
    resolver = SuiteResolver(db, project_id)
    created, updated, skipped = 0, 0, 0
    errors: list[dict[str, Any]] = []
    created_ids: list[int] = []
    batch_by_title: dict[str, int] = {}
    batch_by_ext: dict[str, int] = {}

    for item in items:
        if not item.valid:
            errors.append({"row": item.row, "title": item.title, "errors": item.errors})
            continue
        batch_match_id = (
            batch_by_ext.get(item.external_id.lower()) if item.external_id else None
        ) or batch_by_title.get(item.title.lower())
        target_dup_id = item.duplicate_case_id or batch_match_id
        is_dup = target_dup_id is not None or bool(item.duplicate_reason)

        if is_dup and duplicate_strategy == "skip":
            skipped += 1
            continue
        if is_dup and duplicate_strategy == "overwrite" and target_dup_id is not None:
            if _overwrite_existing_case(
                db, project_id=project_id, target_case_id=target_dup_id, item=item,
                resolver=resolver, file_format=file_format, user_id=user_id,
            ):
                updated += 1
                continue
        case_id = _create_imported_case(
            db, project_id=project_id, item=item, resolver=resolver,
            default_suite_id=default_suite_id, file_format=file_format, user_id=user_id,
        )
        created += 1
        created_ids.append(case_id)
        if item.title:
            batch_by_title.setdefault(item.title.lower(), case_id)
        if item.external_id:
            batch_by_ext.setdefault(item.external_id.lower(), case_id)
    return created, updated, skipped, resolver.suites_created, created_ids, errors


def _load_association_maps(
    db: Session, project_id: int
) -> tuple[dict[str, int], set[str], dict[tuple[int, str], int], dict[str, list[tuple[int, int]]]]:
    """加载当前项目活跃需求与测试点便携键索引（仅限同项目，冲突键记入歧义集合绝不静默错绑）。"""
    reqs = db.scalars(
        select(TestRequirement).where(
            TestRequirement.project_id == project_id,
            TestRequirement.deleted_at.is_(None),
            TestRequirement.archived_at.is_(None),
        )
    ).all()
    code_hits: dict[str, list[int]] = {}
    title_hits: dict[str, list[int]] = {}
    for req in reqs:
        if req.code and req.code.strip():
            code_hits.setdefault(req.code.strip().lower(), []).append(req.id)
        if req.title and req.title.strip():
            title_hits.setdefault(req.title.strip().lower(), []).append(req.id)
    req_by_key: dict[str, int] = {}
    ambiguous_req_keys: set[str] = set()
    for k, ids in code_hits.items():
        if len(ids) == 1:
            req_by_key[k] = ids[0]
        else:
            ambiguous_req_keys.add(k)
    for k, ids in title_hits.items():
        if k in req_by_key or k in ambiguous_req_keys:
            continue
        if len(ids) == 1:
            req_by_key[k] = ids[0]
        else:
            ambiguous_req_keys.add(k)
    pts = db.scalars(
        select(TestPoint).where(TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None))
    ).all()
    points_by_req_title: dict[tuple[int, str], int] = {}
    points_by_title: dict[str, list[tuple[int, int]]] = {}
    for pt in pts:
        if pt.title and pt.title.strip():
            key = pt.title.strip().lower()
            if pt.requirement_id is not None:
                points_by_req_title[(pt.requirement_id, key)] = pt.id
            points_by_title.setdefault(key, []).append((pt.id, pt.requirement_id))
    return req_by_key, ambiguous_req_keys, points_by_req_title, points_by_title


class ImportConfirmService:
    """多格式测试用例导入预览与确认入库服务。"""

    @staticmethod
    def parse_and_validate(
        db: Session,
        project_id: int,
        *,
        filename: str,
        payload: bytes,
        file_format: str | None = None,
        field_mapping: dict[str, str] | None = None,
        sheet_name: str | None = None,
    ) -> ImportPreviewOut:
        fmt = detect_format(filename, file_format)
        available_sheets: list[str] = []
        selected_sheet: str | None = None
        is_native = False
        native_steps: dict[str, list[dict[str, Any]]] = {}

        if fmt == "xlsx":
            parsed = parse_xlsx_workbook(payload, sheet_name=sheet_name)
            available_sheets = parsed.available_sheets
            selected_sheet = parsed.selected_sheet
            is_native = parsed.is_native
            headers, raw_rows = parsed.headers, parsed.rows
            native_steps = parsed.native_steps_by_key
        elif fmt == "csv":
            headers, raw_rows = extract_raw_rows_csv(payload)
        else:
            headers, raw_rows = extract_raw_rows_xmind(payload)

        applied = build_field_mapping(headers, field_mapping)
        if fmt != "xmind" and "title" not in applied.values():
            raise AppError(400, "MISSING_TITLE_COLUMN", "导入文件缺少标题列（title / name / 标题），请检查表头或字段映射")

        existing_cases = db.scalars(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
        ).all()
        by_title = {c.title.strip().lower(): c.id for c in existing_cases}
        by_ext = {c.external_id.strip().lower(): c.id for c in existing_cases if c.external_id}
        req_by_key, ambiguous_req_keys, points_by_req_title, points_by_title = _load_association_maps(db, project_id)
        seen_in_file: set[str] = set()
        seen_ext_in_file: set[str] = set()

        items = [
            build_preview_item(
                row_num, raw, applied,
                by_title=by_title, by_ext=by_ext,
                seen_in_file=seen_in_file, seen_ext_in_file=seen_ext_in_file,
                native_steps_by_key=native_steps,
                req_by_key=req_by_key,
                ambiguous_req_keys=ambiguous_req_keys,
                points_by_req_title=points_by_req_title,
                points_by_title=points_by_title,
            )
            for row_num, raw in raw_rows
        ]
        valid_rows = sum(1 for item in items if item.valid)
        duplicate_rows = sum(1 for item in items if item.duplicate_case_id is not None or item.duplicate_reason)
        return ImportPreviewOut(
            file_format=fmt,  # type: ignore[arg-type]
            available_sheets=available_sheets,
            selected_sheet=selected_sheet,
            is_native_format=is_native,
            lossy_warning=build_lossy_warning(fmt, is_native=is_native, selected_sheet=selected_sheet),
            detected_headers=headers,
            applied_mapping=applied,
            total_rows=len(items),
            valid_rows=valid_rows,
            invalid_rows=len(items) - valid_rows,
            duplicate_rows=duplicate_rows,
            items=items,
        )

    @staticmethod
    def preview_import(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        filename: str,
        payload: bytes,
        file_format: str | None = None,
        field_mapping: dict[str, str] | None = None,
        sheet_name: str | None = None,
    ) -> ImportPreviewOut:
        require_project_role(db, auth, project_id, min_role="tester")
        return ImportConfirmService.parse_and_validate(
            db, project_id, filename=filename, payload=payload,
            file_format=file_format, field_mapping=field_mapping, sheet_name=sheet_name,
        )

    @staticmethod
    def confirm_import(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        filename: str,
        payload: bytes,
        file_format: str | None = None,
        field_mapping: dict[str, str] | None = None,
        duplicate_strategy: str = "skip",
        partial_success: bool = True,
        default_suite_id: int | None = None,
        sheet_name: str | None = None,
    ) -> ImportConfirmOut:
        """执行多格式导入：支持工作表选择、字段映射、校验、重复策略及部分成功策略。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        if duplicate_strategy not in {"skip", "overwrite", "create_new"}:
            raise AppError(400, "INVALID_DUPLICATE_STRATEGY", "duplicate_strategy 仅支持 skip/overwrite/create_new")
        if default_suite_id is not None and not db.scalar(
            select(TestSuite.id).where(
                TestSuite.id == default_suite_id, TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
            )
        ):
            raise AppError(404, "SUITE_NOT_FOUND", "默认测试套件不存在")

        preview = ImportConfirmService.parse_and_validate(
            db, project_id, filename=filename, payload=payload,
            file_format=file_format, field_mapping=field_mapping, sheet_name=sheet_name,
        )
        if not partial_success and preview.invalid_rows > 0:
            raise AppError(
                400,
                "IMPORT_VALIDATION_FAILED",
                f"导入校验失败：存在 {preview.invalid_rows} 行非法数据，已按非部分成功策略中止导入",
            )

        created, updated, skipped, suites_created, created_ids, errors = _apply_import_items(
            db, project_id=project_id, items=preview.items, file_format=preview.file_format,
            duplicate_strategy=duplicate_strategy, default_suite_id=default_suite_id, user_id=auth.user_id,
        )
        record_audit(
            db,
            action="test_case.import",
            resource_type="test_case",
            resource_id=project_id,
            summary=f"{preview.file_format.upper()} 导入用例：新增 {created}，更新 {updated}，跳过 {skipped}，失败 {len(errors)}",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return ImportConfirmOut(
            file_format=preview.file_format, total_rows=preview.total_rows,
            created=created, updated=updated, skipped=skipped,
            suites_created=suites_created, failed=len(errors),
            partial_success=partial_success, created_case_ids=created_ids, errors=errors,
        )


__all__ = ["ImportConfirmService", "SuiteResolver"]
