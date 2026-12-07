"""测试用例导入行归一化、字段校验、重复识别与测试套件路径解析辅助模块。"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.test_management.models import TestSuite
from app.modules.test_management.schemas.cases import ImportRowPreview
from app.modules.test_management.services.import_parser_service import (
    MAX_TITLE_LENGTH,
    SUITE_PATH_SEPARATOR,
    VALID_CASE_TYPES,
    VALID_PRIORITIES,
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


def normalize_import_row(raw: dict[str, str], applied: dict[str, str]) -> dict[str, str]:
    norm: dict[str, str] = {}
    for src_col, target_field in applied.items():
        if target_field not in norm:
            norm[target_field] = raw.get(src_col, "")
    return norm


def parse_json_cell(raw: str, expected_type: type, default: Any) -> Any:
    text = (raw or "").strip()
    if not text:
        return default
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return default
    return parsed if isinstance(parsed, expected_type) else default


def validate_row_fields(title: str, raw_type: str, raw_priority: str) -> list[str]:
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


def detect_row_duplicate(
    title: str,
    external_id: str | None,
    by_title: dict[str, int],
    by_ext: dict[str, int],
    seen_in_file: set[str],
    seen_ext_in_file: set[str],
) -> tuple[int | None, str]:
    if external_id and external_id.lower() in by_ext:
        return by_ext[external_id.lower()], f"与项目既有外部编号 {external_id} 重复"
    if title and title.lower() in by_title:
        return by_title[title.lower()], "与项目既有同名用例重复"
    if external_id and external_id.lower() in seen_ext_in_file:
        return None, f"导入文件内部存在重复外部编号 {external_id}"
    if title and title.lower() in seen_in_file:
        return None, "导入文件内部存在重复标题"
    return None, ""


def resolve_association_links(
    requirement_key: str,
    test_point_title: str,
    *,
    req_by_key: dict[str, int],
    ambiguous_req_keys: set[str] | None = None,
    points_by_req_title: dict[tuple[int, str], int],
    points_by_title: dict[str, list[tuple[int, int]]],
) -> tuple[int | None, int | None, list[str]]:
    """按便携业务键解析同项目需求与测试点；缺失或冲突时显式记入警告，绝不静默丢弃或错绑。"""
    warnings: list[str] = []
    req_id: int | None = None
    point_id: int | None = None
    if requirement_key:
        rk_norm = requirement_key.lower()
        if ambiguous_req_keys and rk_norm in ambiguous_req_keys:
            warnings.append(f"需求键「{requirement_key}」在当前项目匹配到多条同名/同号需求存在冲突，导入后将不自动关联需求")
        else:
            req_id = req_by_key.get(rk_norm)
            if req_id is None:
                warnings.append(f"未在当前项目找到需求「{requirement_key}」，导入后将不关联需求")
    if test_point_title:
        pt_key = test_point_title.lower()
        if req_id is not None:
            point_id = points_by_req_title.get((req_id, pt_key))
            if point_id is None:
                warnings.append(f"所选需求下未找到测试点「{test_point_title}」，导入后将不关联测试点")
        else:
            matches = points_by_title.get(pt_key, [])
            if len(matches) == 1:
                point_id, req_id = matches[0]
            elif len(matches) > 1:
                warnings.append(f"测试点「{test_point_title}」存在多个同名项且未指定需求键，导入后将不自动关联")
            else:
                warnings.append(f"未在当前项目找到测试点「{test_point_title}」，导入后将不关联测试点")
    return req_id, point_id, warnings


def build_preview_item(
    row_num: int,
    raw: dict[str, str],
    applied: dict[str, str],
    *,
    by_title: dict[str, int],
    by_ext: dict[str, int],
    seen_in_file: set[str],
    seen_ext_in_file: set[str],
    native_steps_by_key: dict[str, list[dict[str, Any]]],
    req_by_key: dict[str, int] | None = None,
    ambiguous_req_keys: set[str] | None = None,
    points_by_req_title: dict[tuple[int, str], int] | None = None,
    points_by_title: dict[str, list[tuple[int, int]]] | None = None,
) -> ImportRowPreview:
    norm = normalize_import_row(raw, applied)
    title = norm.get("title", "").strip()
    raw_type = norm.get("case_type", "").strip().lower() or "manual"
    raw_priority = norm.get("priority", "").strip().upper() or "P2"
    expected_result = norm.get("expected_result", "")
    external_id = norm.get("external_id", "").strip() or None
    import_key = norm.get("import_key", "").strip()
    req_key = norm.get("requirement_key", "").strip()
    point_title = norm.get("test_point_title", "").strip()

    errors = validate_row_fields(title, raw_type, raw_priority)
    dup_case_id, dup_reason = detect_row_duplicate(
        title, external_id, by_title, by_ext, seen_in_file, seen_ext_in_file
    )
    if title:
        seen_in_file.add(title.lower())
    if external_id:
        seen_ext_in_file.add(external_id.lower())

    mapped_req_id, mapped_point_id, warnings = resolve_association_links(
        req_key,
        point_title,
        req_by_key=req_by_key or {},
        ambiguous_req_keys=ambiguous_req_keys,
        points_by_req_title=points_by_req_title or {},
        points_by_title=points_by_title or {},
    )

    if import_key and import_key in native_steps_by_key:
        steps = native_steps_by_key[import_key]
    else:
        steps = parse_steps(norm.get("steps", ""), norm.get("step_expected", ""))

    return ImportRowPreview(
        row=row_num,
        suite_path=norm.get("suite_path", "").strip(),
        title=title,
        case_type=raw_type if raw_type in VALID_CASE_TYPES else "manual",
        priority=raw_priority if raw_priority in VALID_PRIORITIES else "P2",
        category=norm.get("category", "").strip() or "functional",
        preconditions=norm.get("preconditions", ""),
        steps=steps,
        test_data=parse_json_cell(norm.get("test_data_json", ""), dict, {}),
        assertions=parse_json_cell(norm.get("assertions_json", ""), list, []),
        expected_result=expected_result,
        tags=parse_tags(norm.get("tags", "")),
        external_id=external_id,
        requirement_key=req_key,
        test_point_title=point_title,
        mapped_requirement_id=mapped_req_id,
        mapped_test_point_id=mapped_point_id,
        valid=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        duplicate_case_id=dup_case_id,
        duplicate_reason=dup_reason,
    )


def build_lossy_warning(fmt: str, *, is_native: bool, selected_sheet: str | None) -> str | None:
    if fmt == "xlsx" and is_native:
        return None
    if fmt == "xlsx":
        return f"当前为普通单表 Excel（工作表：{selected_sheet or '默认'}），整体预期结果不会自动拆分覆盖各步骤预期；建议使用平台原生双表 XLSX 实现无损往返。"
    if fmt == "csv":
        return "CSV 为展示交换格式，导入时整体预期结果不会自动覆盖各步骤预期；如需保留完整多步预期与数据引用请使用原生双表 XLSX。"
    return "XMind 为脑图展示格式，部分结构化字段（用例类型、分类、外部编号、单步数据引用）会按默认值补齐，请核对预览后再确认。"
