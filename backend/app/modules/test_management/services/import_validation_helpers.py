"""测试用例导入行归一化、字段校验、重复识别与测试套件路径解析辅助模块。"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.test_management.models import TestPoint, TestRequirement, TestSuite
from app.modules.test_management.schemas.cases import ImportRowPreview
from app.modules.test_management.services.api_case_matcher import ApiDefinitionMatcher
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


# 多列映射同一字段时的拼接策略：短文本字段用分隔符拼接，长文本字段保留来源列名换行拼接，其余取首个非空值
JOINED_FIELD_SEPARATORS = {"title": " - ", "suite_path": SUITE_PATH_SEPARATOR, "tags": ",", "step_expected": "\n"}
LABELED_TEXT_FIELDS = frozenset({"preconditions", "steps", "expected_result"})


def _merge_field_values(target: str, pairs: list[tuple[str, str]]) -> str:
    filled = [(src, val.strip()) for src, val in pairs if val and val.strip()]
    if target in JOINED_FIELD_SEPARATORS:
        return JOINED_FIELD_SEPARATORS[target].join(val for _, val in filled)
    if target in LABELED_TEXT_FIELDS:
        return "\n".join(f"[{src}] {val}" for src, val in filled)
    return filled[0][1] if filled else ""


def normalize_import_row(raw: dict[str, str], applied: dict[str, str]) -> dict[str, str]:
    """按表头顺序归一化；单列命中保持原值，多列命中同一字段时合并而非静默丢弃。"""
    grouped: dict[str, list[tuple[str, str]]] = {}
    for src_col, target_field in applied.items():
        if target_field:
            grouped.setdefault(target_field, []).append((src_col, raw.get(src_col, "")))
    return {
        target: pairs[0][1] if len(pairs) == 1 else _merge_field_values(target, pairs)
        for target, pairs in grouped.items()
    }


def prefix_suite_path(suite_path: str, prefix: str) -> str:
    """为套件路径加一级前缀目录，已以该前缀开头时不重复拼接。"""
    if not prefix:
        return suite_path
    if not suite_path:
        return prefix
    if suite_path == prefix or suite_path.startswith(f"{prefix}{SUITE_PATH_SEPARATOR}"):
        return suite_path
    return f"{prefix}{SUITE_PATH_SEPARATOR}{suite_path}"


def parse_json_cell(
    raw: str, expected_type: type, default: Any, *, field_label: str = "", warnings: list[str] | None = None
) -> Any:
    text = (raw or "").strip()
    if not text:
        return default
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        if warnings is not None and field_label:
            warnings.append(f"{field_label} 不是合法 JSON，已按空值处理")
        return default
    if not isinstance(parsed, expected_type):
        if warnings is not None and field_label:
            warnings.append(f"{field_label} JSON 类型不匹配，已按空值处理")
        return default
    return parsed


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


def load_association_maps(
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


def _resolve_portable_api_link(
    api_matcher: ApiDefinitionMatcher | None,
    *,
    api_method: str,
    api_path: str,
    warnings: list[str],
) -> tuple[int | None, str, bool]:
    """按便携接口键（api_method + api_path）在当前项目解析目标接口，跨项目缺失时显式标记未解析。"""
    if not api_path:
        return None, "", False
    label = f"{api_method} {api_path}".strip()
    if api_matcher is None:
        warnings.append(f"未在当前项目找到便携关联接口「{label}」，导入后将保留用例但不自动绑定接口")
        return None, "", True
    hits, _ = api_matcher.lookup_route(api_method or None, api_path)
    if len(hits) == 1:
        return hits[0].id, hits[0].label, False
    if len(hits) > 1:
        warnings.append(f"便携接口关联「{label}」在当前项目匹配到多个候选接口，导入后将不自动绑定")
        return None, "", True
    warnings.append(f"未在当前项目找到便携关联接口「{label}」，导入后将保留用例但不自动绑定接口")
    return None, "", True


def _match_import_row_api(
    api_matcher: ApiDefinitionMatcher | None,
    *,
    title: str,
    preconditions: str,
    steps: list[dict[str, Any]],
    warnings: list[str],
    api_method: str = "",
    api_path: str = "",
    auto_bind_api: bool = False,
) -> tuple[int | None, str, bool]:
    if api_path:
        return _resolve_portable_api_link(api_matcher, api_method=api_method, api_path=api_path, warnings=warnings)
    if not auto_bind_api or api_matcher is None:
        return None, "", False
    res = api_matcher.match_case_detailed(title=title, preconditions=preconditions, steps=steps)
    if res.api_ref is not None and res.evidence_tier != "precondition":
        return res.api_ref.id, res.api_ref.label, False
    if res.is_ambiguous:
        warnings.append("提取到的接口路径在项目接口目录中存在多个候选，导入后将不自动绑定接口")
    elif res.api_ref is not None and res.evidence_tier == "precondition":
        warnings.append("仅在前置条件中检测到接口路径，为防误绑登录/准备接口已跳过自动绑定")
    return None, "", False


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
    sheet_name: str = "",
    suite_prefix: str = "",
    default_case_type: str = "manual",
    api_matcher: ApiDefinitionMatcher | None = None,
    auto_bind_api: bool = False,
) -> ImportRowPreview:
    norm = normalize_import_row(raw, applied)
    title = norm.get("title", "").strip()
    fallback_type = default_case_type if default_case_type in VALID_CASE_TYPES else "manual"
    raw_type = norm.get("case_type", "").strip().lower() or fallback_type
    raw_priority = norm.get("priority", "").strip().upper() or "P2"
    external_id = norm.get("external_id", "").strip() or None
    import_key = norm.get("import_key", "").strip()
    req_key = norm.get("requirement_key", "").strip()
    point_title = norm.get("test_point_title", "").strip()
    api_method = norm.get("api_method", "").strip().upper()
    api_path = norm.get("api_path", "").strip()

    errors = validate_row_fields(title, raw_type, raw_priority)
    dup_case_id, dup_reason = detect_row_duplicate(
        title, external_id, by_title, by_ext, seen_in_file, seen_ext_in_file
    )
    if title:
        seen_in_file.add(title.lower())
    if external_id:
        seen_ext_in_file.add(external_id.lower())

    mapped_req_id, mapped_point_id, warnings = resolve_association_links(
        req_key, point_title, req_by_key=req_by_key or {}, ambiguous_req_keys=ambiguous_req_keys,
        points_by_req_title=points_by_req_title or {}, points_by_title=points_by_title or {},
    )
    steps = (
        native_steps_by_key[import_key]
        if import_key and import_key in native_steps_by_key
        else parse_steps(norm.get("steps", ""), norm.get("step_expected", ""))
    )
    mapped_api_id, mapped_api_label, api_unresolved = _match_import_row_api(
        api_matcher,
        title=title,
        preconditions=norm.get("preconditions", ""),
        steps=steps,
        warnings=warnings,
        api_method=api_method,
        api_path=api_path,
        auto_bind_api=auto_bind_api,
    )
    test_data = parse_json_cell(norm.get("test_data_json", ""), dict, {}, field_label="测试数据", warnings=warnings)
    assertions = parse_json_cell(norm.get("assertions_json", ""), list, [], field_label="断言配置", warnings=warnings)
    return ImportRowPreview(
        row=row_num, sheet_name=sheet_name,
        suite_path=prefix_suite_path(norm.get("suite_path", "").strip(), suite_prefix),
        title=title, case_type=raw_type if raw_type in VALID_CASE_TYPES else fallback_type,
        priority=raw_priority if raw_priority in VALID_PRIORITIES else "P2",
        category=norm.get("category", "").strip() or "functional",
        preconditions=norm.get("preconditions", ""), steps=steps,
        test_data=test_data, assertions=assertions,
        expected_result=norm.get("expected_result", ""), tags=parse_tags(norm.get("tags", "")),
        external_id=external_id, requirement_key=req_key, test_point_title=point_title,
        mapped_requirement_id=mapped_req_id, mapped_test_point_id=mapped_point_id,
        mapped_api_definition_id=mapped_api_id, mapped_api_label=mapped_api_label,
        api_method=api_method, api_path=api_path, api_link_unresolved=api_unresolved,
        valid=len(errors) == 0, errors=errors, warnings=warnings,
        duplicate_case_id=dup_case_id, duplicate_reason=dup_reason,
    )


def build_lossy_warning(fmt: str, *, is_native: bool, selected_sheet: str | None) -> str | None:
    if fmt == "xlsx" and is_native:
        return None
    if fmt == "xlsx":
        return f"当前为普通 Excel（工作表：{selected_sheet or '默认'}），整体预期结果不会自动拆分覆盖各步骤预期；建议使用平台原生双表 XLSX 实现无损往返。"
    if fmt == "csv":
        return "CSV 为展示交换格式，导入时整体预期结果不会自动覆盖各步骤预期；如需保留完整多步预期与数据引用请使用原生双表 XLSX。"
    return "XMind 为脑图展示格式，部分结构化字段（用例类型、分类、外部编号、单步数据引用）会按默认值补齐，请核对预览后再确认。"
