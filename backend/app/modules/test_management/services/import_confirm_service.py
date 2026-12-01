"""测试用例导入校验预览与确认入库服务。"""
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
from app.modules.test_management.services.common import build_case_snapshot
from app.modules.test_management.services.import_parser_service import (
    MAX_TITLE_LENGTH,
    SUITE_PATH_SEPARATOR,
    VALID_CASE_TYPES,
    VALID_PRIORITIES,
    build_field_mapping,
    detect_format,
    extract_raw_rows,
    parse_steps,
    parse_tags,
)


class SuiteResolver:
    """按 `Parent / Child` 路径自动查找或创建树形测试套件并缓存。"""

    def __init__(self, db: Session, project_id: int) -> None:
        self._db = db
        self._project_id = project_id
        self._cache: dict[tuple[int | None, str], TestSuite] = {}
        self.suites_created = 0

    def resolve(self, path: str) -> TestSuite | None:
        names = [part.strip() for part in (path or "").split(SUITE_PATH_SEPARATOR) if part.strip()]
        if not names:
            return None
        parent: TestSuite | None = None
        for name in names:
            parent = self._child(parent, name)
        return parent

    def _child(self, parent: TestSuite | None, name: str) -> TestSuite:
        parent_id = parent.id if parent else None
        key = (parent_id, name)
        if key not in self._cache:
            found = self._db.scalar(
                select(TestSuite).where(
                    TestSuite.project_id == self._project_id,
                    TestSuite.parent_id == parent_id,
                    TestSuite.name == name,
                    TestSuite.deleted_at.is_(None),
                )
            )
            if found is None:
                siblings = self._db.scalars(
                    select(TestSuite.id).where(
                        TestSuite.project_id == self._project_id,
                        TestSuite.parent_id == parent_id,
                        TestSuite.deleted_at.is_(None),
                    )
                ).all()
                found = TestSuite(
                    project_id=self._project_id,
                    parent_id=parent_id,
                    name=name,
                    sort_order=len(siblings) + 1,
                )
                self._db.add(found)
                self._db.flush()
                self.suites_created += 1
            self._cache[key] = found
        return self._cache[key]


def _normalize_row(raw: dict[str, str], applied: dict[str, str]) -> dict[str, str]:
    norm: dict[str, str] = {}
    for src_col, target_field in applied.items():
        if target_field not in norm:
            norm[target_field] = raw.get(src_col, "").strip()
    return norm


def _validate_row_fields(title: str, raw_type: str, raw_priority: str) -> list[str]:
    errors: list[str] = []
    if not title:
        errors.append("用例标题不能为空")
    elif len(title) > MAX_TITLE_LENGTH:
        errors.append(f"用例标题长度不能超过 {MAX_TITLE_LENGTH} 字符")
    if raw_type not in VALID_CASE_TYPES:
        errors.append(f"不支持的用例类型：{raw_type}（允许值：{', '.join(sorted(VALID_CASE_TYPES))}）")
    if raw_priority not in VALID_PRIORITIES:
        errors.append(f"不支持的优先级：{raw_priority}（允许值：P0/P1/P2/P3）")
    return errors


def _detect_row_duplicate(
    title: str,
    external_id: str | None,
    by_title: dict[str, int],
    by_ext: dict[str, int],
    seen_in_file: set[str],
) -> tuple[int | None, str]:
    if external_id and external_id.lower() in by_ext:
        return by_ext[external_id.lower()], f"与项目既有外部编号 {external_id} 重复"
    if title and title.lower() in by_title:
        return by_title[title.lower()], "与项目既有同名用例重复"
    if title and title.lower() in seen_in_file:
        return None, "导入文件内部存在重复标题"
    return None, ""


def _build_preview_item(
    row_num: int,
    raw: dict[str, str],
    applied: dict[str, str],
    by_title: dict[str, int],
    by_ext: dict[str, int],
    seen_in_file: set[str],
) -> ImportRowPreview:
    norm = _normalize_row(raw, applied)
    title = norm.get("title", "").strip()
    raw_type = norm.get("case_type", "").strip().lower() or "manual"
    raw_priority = norm.get("priority", "").strip().upper() or "P2"
    expected_result = norm.get("expected_result", "").strip()
    external_id = norm.get("external_id", "").strip() or None

    errors = _validate_row_fields(title, raw_type, raw_priority)
    dup_case_id, dup_reason = _detect_row_duplicate(title, external_id, by_title, by_ext, seen_in_file)
    if title:
        seen_in_file.add(title.lower())

    return ImportRowPreview(
        row=row_num,
        suite_path=norm.get("suite_path", "").strip(),
        title=title,
        case_type=raw_type if raw_type in VALID_CASE_TYPES else "manual",
        priority=raw_priority if raw_priority in VALID_PRIORITIES else "P2",
        category=norm.get("category", "").strip() or "functional",
        preconditions=norm.get("preconditions", "").strip(),
        steps=parse_steps(norm.get("steps", ""), expected_result),
        expected_result=expected_result,
        tags=parse_tags(norm.get("tags", "")),
        external_id=external_id,
        valid=len(errors) == 0,
        errors=errors,
        duplicate_case_id=dup_case_id,
        duplicate_reason=dup_reason,
    )


def _overwrite_existing_case(
    db: Session,
    *,
    project_id: int,
    item: ImportRowPreview,
    resolver: SuiteResolver,
    file_format: str,
    user_id: int,
) -> bool:
    existing = db.scalar(
        select(TestCase).where(
            TestCase.id == item.duplicate_case_id,
            TestCase.project_id == project_id,
            TestCase.deleted_at.is_(None),
        )
    )
    if existing is None:
        return False
    suite = resolver.resolve(item.suite_path)
    if suite is not None:
        existing.suite_id = suite.id
    existing.case_type = item.case_type
    existing.priority = item.priority
    existing.category = item.category
    existing.preconditions = item.preconditions
    existing.steps = item.steps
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
    case = TestCase(
        project_id=project_id, suite_id=suite.id if suite else default_suite_id,
        external_id=item.external_id, title=item.title, category=item.category,
        case_type=item.case_type, priority=item.priority, preconditions=item.preconditions,
        steps=item.steps, expected_result=item.expected_result, tags=item.tags, created_by=user_id,
    )
    db.add(case)
    db.flush()
    db.add(
        TestCaseRevision(
            case_id=case.id, version=1, snapshot=build_case_snapshot(case),
            changed_by=user_id, change_note=f"从 {file_format} 导入创建",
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
    for item in items:
        if not item.valid:
            errors.append({"row": item.row, "title": item.title, "errors": item.errors})
            continue
        is_dup = item.duplicate_case_id is not None or bool(item.duplicate_reason)
        if is_dup and duplicate_strategy == "skip":
            skipped += 1
            continue
        if is_dup and duplicate_strategy == "overwrite" and item.duplicate_case_id is not None:
            if _overwrite_existing_case(
                db, project_id=project_id, item=item, resolver=resolver,
                file_format=file_format, user_id=user_id,
            ):
                updated += 1
                continue
        case_id = _create_imported_case(
            db, project_id=project_id, item=item, resolver=resolver,
            default_suite_id=default_suite_id, file_format=file_format, user_id=user_id,
        )
        created += 1
        created_ids.append(case_id)
    return created, updated, skipped, resolver.suites_created, created_ids, errors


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
    ) -> ImportPreviewOut:
        fmt = detect_format(filename, file_format)
        headers, raw_rows = extract_raw_rows(fmt, payload)
        applied = build_field_mapping(headers, field_mapping)
        if fmt != "xmind" and "title" not in applied.values():
            raise AppError(400, "MISSING_TITLE_COLUMN", "导入文件缺少标题列（title / name / 标题），请检查表头或字段映射")

        existing_cases = db.scalars(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
        ).all()
        by_title = {c.title.strip().lower(): c.id for c in existing_cases}
        by_ext = {c.external_id.strip().lower(): c.id for c in existing_cases if c.external_id}
        seen_in_file: set[str] = set()

        items = [
            _build_preview_item(row_num, raw, applied, by_title, by_ext, seen_in_file)
            for row_num, raw in raw_rows
        ]
        valid_rows = sum(1 for item in items if item.valid)
        duplicate_rows = sum(1 for item in items if item.duplicate_case_id is not None or item.duplicate_reason)
        return ImportPreviewOut(
            file_format=fmt,  # type: ignore[arg-type]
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
    ) -> ImportPreviewOut:
        require_project_role(db, auth, project_id, min_role="tester")
        return ImportConfirmService.parse_and_validate(
            db,
            project_id,
            filename=filename,
            payload=payload,
            file_format=file_format,
            field_mapping=field_mapping,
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
    ) -> ImportConfirmOut:
        """执行多格式导入：支持字段映射、校验、重复策略（skip/overwrite/create_new）及部分成功策略。"""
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
            db, project_id, filename=filename, payload=payload, file_format=file_format, field_mapping=field_mapping
        )
        if not partial_success and preview.invalid_rows > 0:
            raise AppError(
                400,
                "IMPORT_VALIDATION_FAILED",
                f"导入校验失败：存在 {preview.invalid_rows} 行非法数据，已按非部分成功策略中止导入",
            )

        created, updated, skipped, suites_created, created_ids, errors = _apply_import_items(
            db,
            project_id=project_id,
            items=preview.items,
            file_format=preview.file_format,
            duplicate_strategy=duplicate_strategy,
            default_suite_id=default_suite_id,
            user_id=auth.user_id,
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
