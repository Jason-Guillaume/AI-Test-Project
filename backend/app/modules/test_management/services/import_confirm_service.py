"""测试用例导入校验预览与确认入库服务（支持原生双表无损 XLSX、工作表选择与重复覆盖修复）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase, TestCaseRevision, TestSuite
from app.modules.test_management.schemas.cases import (
    ImportConfirmOut,
    ImportPreviewOut,
    ImportRowPreview,
)
from app.modules.test_management.services.case_traceability import (
    preload_case_execution_link_keys,
    sync_legacy_execution_links,
)
from app.modules.test_management.services.common import build_case_snapshot
from app.modules.test_management.services.import_digest_guard import (
    assemble_import_preview_out,
    build_import_preview_items,
    validate_issued_preview_digest,
    verify_import_preview_digest,
)
from app.modules.test_management.services.import_parser_service import (
    build_field_mapping,
    detect_format,
    extract_import_source,
)
from app.modules.test_management.services.import_sheet_mapper import resolve_per_sheet_mappings
from app.modules.test_management.services.import_validation_helpers import SuiteResolver


def _overwrite_existing_case(
    db: Session,
    *,
    project_id: int,
    target_case_id: int,
    item: ImportRowPreview,
    resolver: SuiteResolver,
    file_format: str,
    user_id: int,
    prefetched: dict[int, TestCase] | None = None,
    existing_links: set[tuple[int, str, int]] | None = None,
) -> bool:
    existing = prefetched.get(target_case_id) if prefetched is not None else None
    if existing is None:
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
    if item.mapped_api_definition_id is not None:
        existing.api_definition_id = item.mapped_api_definition_id
        sync_legacy_execution_links(db, existing, user_id, existing_links=existing_links)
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
    existing_links: set[tuple[int, str, int]] | None = None,
) -> int:
    suite = resolver.resolve(item.suite_path)
    # 绝不从导入文件恢复审批态、系统 ID 或归属权，新导入用例统一为 draft
    case = TestCase(
        project_id=project_id,
        suite_id=suite.id if suite else default_suite_id,
        requirement_id=item.mapped_requirement_id,
        test_point_id=item.mapped_test_point_id,
        api_definition_id=item.mapped_api_definition_id,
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
    if case.api_definition_id is not None:
        sync_legacy_execution_links(db, case, user_id, existing_links=existing_links)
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
) -> tuple[int, int, int, int, list[int], list[dict[str, Any]], list[dict[str, Any]]]:
    resolver = SuiteResolver(db, project_id)
    created = updated = skipped = 0
    errors: list[dict[str, Any]] = []
    skipped_items: list[dict[str, Any]] = []
    created_ids: list[int] = []
    batch_by_title: dict[str, int] = {}
    batch_by_ext: dict[str, int] = {}
    prefetched: dict[int, TestCase] = {}
    existing_links: set[tuple[int, str, int]] = set()
    if duplicate_strategy == "overwrite":
        dup_ids = {it.duplicate_case_id for it in items if it.valid and it.duplicate_case_id is not None}
        if dup_ids:
            prefetched = {
                c.id: c
                for c in db.scalars(
                    select(TestCase)
                    .where(TestCase.id.in_(dup_ids), TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
                    .order_by(TestCase.id.asc())
                    .with_for_update()
                ).all()
            }
            existing_links = preload_case_execution_link_keys(db, project_id, list(dup_ids))

    for item in items:
        if not item.valid:
            errors.append({"sheet_name": item.sheet_name, "row": item.row, "title": item.title, "errors": item.errors})
            continue
        batch_match_id = (
            batch_by_ext.get(item.external_id.lower()) if item.external_id else None
        ) or batch_by_title.get(item.title.lower())
        target_dup_id = item.duplicate_case_id or batch_match_id
        is_dup = target_dup_id is not None or bool(item.duplicate_reason)

        if is_dup and duplicate_strategy == "skip":
            skipped += 1
            skipped_items.append({
                "sheet_name": item.sheet_name,
                "row": item.row,
                "title": item.title,
                "duplicate_case_id": target_dup_id,
                "reason": item.duplicate_reason or "命中重复策略 skip",
            })
            continue
        if is_dup and duplicate_strategy == "overwrite" and target_dup_id is not None:
            if _overwrite_existing_case(
                db, project_id=project_id, target_case_id=target_dup_id, item=item,
                resolver=resolver, file_format=file_format, user_id=user_id,
                prefetched=prefetched, existing_links=existing_links,
            ):
                updated += 1
                continue
        case_id = _create_imported_case(
            db, project_id=project_id, item=item, resolver=resolver,
            default_suite_id=default_suite_id, file_format=file_format, user_id=user_id,
            existing_links=existing_links,
        )
        created += 1
        created_ids.append(case_id)
        if item.title:
            batch_by_title.setdefault(item.title.lower(), case_id)
        if item.external_id:
            batch_by_ext.setdefault(item.external_id.lower(), case_id)
    return created, updated, skipped, resolver.suites_created, created_ids, errors, skipped_items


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
        sheet_names: list[str] | None = None,
        header_row: int | None = None,
        sheet_header_rows: dict[str, int] | None = None,
        sheet_field_mappings: dict[str, dict[str, str]] | None = None,
        use_sheet_as_suite: bool = True,
        default_case_type: str = "manual",
        auto_bind_api: bool = False,
        duplicate_strategy: str = "skip",
        strict_required: bool = False,
        actor_user_id: int = 0,
        lock_for_update: bool = False,
        issue_token: bool = True,
    ) -> ImportPreviewOut:
        """解析并校验；支持逐表独立表头行/映射、服务端签名预览摘要与无静默跳过错误回报。"""
        fmt = detect_format(filename, file_format)
        source = extract_import_source(
            fmt, payload, sheet_name=sheet_name, sheet_names=sheet_names,
            header_row=header_row, sheet_header_rows=sheet_header_rows,
        )
        sheet_mappings = resolve_per_sheet_mappings(
            source.sheets, field_mapping, sheet_field_mappings, build_field_mapping
        )
        missing_sheets = [
            s.sheet_name for s in source.sheets
            if fmt != "xmind" and "title" not in sheet_mappings.get(s.sheet_name, {}).values()
        ]
        all_missing_title = bool(source.sheets) and len(missing_sheets) == len(source.sheets)
        if missing_sheets and strict_required:
            sheet_label = "、".join(n or "默认" for n in missing_sheets)
            raise AppError(
                400,
                "MISSING_TITLE_COLUMN",
                f"导入工作表（{sheet_label}）缺少标题列（title / name / 标题），请检查表头或逐表字段映射",
            )
        if all_missing_title:
            items, case_versions, api_versions = [], [], []
        else:
            items, case_versions, api_versions = build_import_preview_items(
                db, project_id, source, sheet_mappings, file_format=fmt,
                use_sheet_as_suite=use_sheet_as_suite, default_case_type=default_case_type,
                auto_bind_api=auto_bind_api, lock_for_update=lock_for_update,
            )
        return assemble_import_preview_out(
            project_id=project_id, actor_user_id=actor_user_id, payload=payload, file_format=fmt,
            source=source, sheet_mappings=sheet_mappings, items=items,
            use_sheet_as_suite=use_sheet_as_suite, default_case_type=default_case_type,
            auto_bind_api=auto_bind_api, duplicate_strategy=duplicate_strategy,
            existing_case_versions=case_versions, resolved_api_versions=api_versions,
            issue_token=issue_token,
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
        sheet_names: list[str] | None = None,
        header_row: int | None = None,
        sheet_header_rows: dict[str, int] | None = None,
        sheet_field_mappings: dict[str, dict[str, str]] | None = None,
        use_sheet_as_suite: bool = True,
        default_case_type: str = "manual",
        auto_bind_api: bool = False,
        duplicate_strategy: str = "skip",
    ) -> ImportPreviewOut:
        require_project_role(db, auth, project_id, min_role="tester")
        if duplicate_strategy not in {"skip", "overwrite", "create_new"}:
            raise AppError(400, "INVALID_DUPLICATE_STRATEGY", "duplicate_strategy 仅支持 skip/overwrite/create_new")
        return ImportConfirmService.parse_and_validate(
            db, project_id, filename=filename, payload=payload,
            file_format=file_format, field_mapping=field_mapping, sheet_name=sheet_name,
            sheet_names=sheet_names, header_row=header_row, sheet_header_rows=sheet_header_rows,
            sheet_field_mappings=sheet_field_mappings, use_sheet_as_suite=use_sheet_as_suite,
            default_case_type=default_case_type, auto_bind_api=auto_bind_api,
            duplicate_strategy=duplicate_strategy, actor_user_id=auth.user_id, issue_token=True,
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
        sheet_names: list[str] | None = None,
        header_row: int | None = None,
        sheet_header_rows: dict[str, int] | None = None,
        sheet_field_mappings: dict[str, dict[str, str]] | None = None,
        use_sheet_as_suite: bool = True,
        default_case_type: str = "manual",
        auto_bind_api: bool = False,
        preview_digest: str | None = None,
    ) -> ImportConfirmOut:
        """执行多格式导入：强制校验服务端签名摘要、加锁复核权限与版本漂移并在单事务内落库。"""
        require_project_role(db, auth, project_id, min_role="tester")
        if duplicate_strategy not in {"skip", "overwrite", "create_new"}:
            raise AppError(400, "INVALID_DUPLICATE_STRATEGY", "duplicate_strategy 仅支持 skip/overwrite/create_new")
        if default_suite_id is not None and not db.scalar(
            select(TestSuite.id).where(
                TestSuite.id == default_suite_id, TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
            )
        ):
            raise AppError(404, "SUITE_NOT_FOUND", "默认测试套件不存在")
        issued = validate_issued_preview_digest(
            preview_digest, purpose="case_import", project_id=project_id, actor_user_id=auth.user_id,
            required_code="IMPORT_PREVIEW_DIGEST_REQUIRED", invalid_code="IMPORT_PREVIEW_DIGEST_INVALID",
            expired_code="IMPORT_PREVIEW_DIGEST_EXPIRED", mismatch_code="IMPORT_PREVIEW_DIGEST_MISMATCH",
            label="导入",
        )
        try:
            preview = ImportConfirmService.parse_and_validate(
                db, project_id, filename=filename, payload=payload,
                file_format=file_format, field_mapping=field_mapping, sheet_name=sheet_name,
                sheet_names=sheet_names, header_row=header_row, sheet_header_rows=sheet_header_rows,
                sheet_field_mappings=sheet_field_mappings, use_sheet_as_suite=use_sheet_as_suite,
                default_case_type=default_case_type, auto_bind_api=auto_bind_api,
                duplicate_strategy=duplicate_strategy, strict_required=True,
                actor_user_id=auth.user_id, lock_for_update=True, issue_token=False,
            )
            org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
            verify_import_preview_digest(
                issued.digest, preview.preview_digest, project_id=project_id, actor_user_id=auth.user_id
            )
            if not partial_success and preview.invalid_rows > 0:
                raise AppError(
                    400,
                    "IMPORT_VALIDATION_FAILED",
                    f"导入校验失败：存在 {preview.invalid_rows} 行非法数据，已按非部分成功策略中止导入",
                )
            created, updated, skipped, suites_created, created_ids, errors, skipped_items = _apply_import_items(
                db, project_id=project_id, items=preview.items, file_format=preview.file_format,
                duplicate_strategy=duplicate_strategy, default_suite_id=default_suite_id, user_id=auth.user_id,
            )
            record_audit(
                db, action="test_case.import", resource_type="test_case", resource_id=project_id,
                summary=f"{preview.file_format.upper()} 导入用例：新增 {created}，更新 {updated}，跳过 {skipped}，失败 {len(errors)}",
                actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
            )
            db.commit()
        except Exception:
            db.rollback()
            raise
        return ImportConfirmOut(
            file_format=preview.file_format, total_rows=preview.total_rows,
            created=created, updated=updated, skipped=skipped,
            suites_created=suites_created, failed=len(errors),
            partial_success=partial_success, preview_digest=issued.digest,
            created_case_ids=created_ids, errors=errors, skipped_items=skipped_items,
        )


__all__ = ["ImportConfirmService", "SuiteResolver"]
