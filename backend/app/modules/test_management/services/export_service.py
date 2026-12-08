"""测试用例多格式导出（原生双表 XLSX / 公式安全 CSV / 嵌套套件 XMind）、范围计数、模板下载与 JUnit 导入。"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from typing import Any

import defusedxml.ElementTree as DefusedET
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.api_testing.models import ApiDefinition
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.test_management.models import TestCase, TestPoint, TestRequirement, TestSuite
from app.modules.test_management.services.import_parser_service import (
    DEFAULT_SUITE_NAME,
    SUITE_PATH_SEPARATOR,
)
from app.modules.test_management.services.native_workbook import (
    build_native_xlsx,
    build_template_csv,
    build_template_xlsx,
    sanitize_csv_cell,
)

EXPORT_HEADERS = [
    "ID",
    "套件",
    "标题",
    "类型",
    "分类",
    "优先级",
    "前置条件",
    "步骤",
    "步骤预期",
    "预期结果",
    "测试数据",
    "标签",
    "外部编号",
    "接口方法",
    "接口路径",
    "评审状态",
]
VALID_EXPORT_SCOPES = frozenset({"selected", "filtered", "all"})
PRIORITY_TO_MARKER = {"P0": 1, "P1": 2, "P2": 3, "P3": 4}


def build_suite_path_map(db: Session, project_id: int) -> dict[int, str]:
    """构建项目内全部测试套件 ID 到完整层级路径的映射。"""
    suites = db.scalars(
        select(TestSuite).where(TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None))
    ).all()
    by_id = {s.id: s for s in suites}
    paths: dict[int, str] = {}
    for sid in by_id:
        parts: list[str] = []
        cur: int | None = sid
        visited: set[int] = set()
        while cur is not None and cur in by_id and cur not in visited:
            visited.add(cur)
            parts.append(by_id[cur].name)
            cur = by_id[cur].parent_id
        paths[sid] = SUITE_PATH_SEPARATOR.join(reversed(parts))
    return paths


def resolve_descendant_suite_ids(db: Session, project_id: int, root_suite_id: int) -> list[int]:
    """递归解析某套件及其全部后代套件 ID（内置防环保护）。"""
    rows = db.execute(
        select(TestSuite.id, TestSuite.parent_id).where(
            TestSuite.project_id == project_id, TestSuite.deleted_at.is_(None)
        )
    ).all()
    children_map: dict[int | None, list[int]] = {}
    for sid, pid in rows:
        children_map.setdefault(pid, []).append(sid)
    result: list[int] = []
    stack = [root_suite_id]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        result.append(cur)
        stack.extend(children_map.get(cur, []))
    return result


def _build_export_filter_conditions(
    db: Session,
    project_id: int,
    *,
    scope: str | None = None,
    case_ids: list[int] | None = None,
    suite_id: int | None = None,
    include_descendants: bool = True,
    keyword: str | None = None,
    case_type: str | None = None,
    priority: str | None = None,
    review_status: str | None = None,
    requirement_id: int | None = None,
    api_definition_id: int | None = None,
    category: str | None = None,
    include_archived: bool = False,
) -> list[Any]:
    if scope is not None and scope not in VALID_EXPORT_SCOPES:
        raise AppError(400, "INVALID_EXPORT_SCOPE", "导出范围 scope 仅支持 selected、filtered 或 all")
    conds: list[Any] = [TestCase.project_id == project_id, TestCase.deleted_at.is_(None)]
    if not include_archived:
        conds.append(TestCase.archived_at.is_(None))
    if scope == "selected":
        if not case_ids:
            raise AppError(400, "EXPORT_SELECTION_REQUIRED", "按已选范围（selected）导出时必须提供至少一条用例 ID")
        conds.append(TestCase.id.in_(case_ids))
        return conds
    if scope == "all":
        return conds
    if case_ids:
        conds.append(TestCase.id.in_(case_ids))
    if suite_id is not None:
        ids = resolve_descendant_suite_ids(db, project_id, suite_id) if include_descendants else [suite_id]
        conds.append(TestCase.suite_id.in_(ids))
    if keyword and keyword.strip():
        conds.append(TestCase.title.ilike(f"%{keyword.strip()}%"))
    if case_type:
        conds.append(TestCase.case_type == case_type)
    if priority:
        conds.append(TestCase.priority == priority)
    if review_status:
        conds.append(TestCase.review_status == review_status)
    if requirement_id is not None:
        conds.append(TestCase.requirement_id == requirement_id)
    if api_definition_id is not None:
        conds.append(TestCase.api_definition_id == api_definition_id)
    if category:
        conds.append(TestCase.category == category)
    return conds


def _load_portable_api_links(
    db: Session, project_id: int, cases: list[TestCase]
) -> dict[int, tuple[str, str]]:
    api_ids = {c.api_definition_id for c in cases if c.api_definition_id is not None}
    if not api_ids:
        return {}
    rows = db.execute(
        select(ApiDefinition.id, ApiDefinition.method, ApiDefinition.path).where(
            ApiDefinition.project_id == project_id,
            ApiDefinition.id.in_(api_ids),
            ApiDefinition.deleted_at.is_(None),
        )
    ).all()
    return {r[0]: (str(r[1] or ""), str(r[2] or "")) for r in rows}


def _build_csv_rows(
    cases: list[TestCase], suite_paths: dict[int, str], api_links: dict[int, tuple[str, str]]
) -> list[list[str]]:
    rows: list[list[str]] = []
    for c in cases:
        steps = [s for s in (c.steps or []) if isinstance(s, dict)]
        step_actions = "\n".join(str(s.get("action") or s.get("name") or "") for s in steps)
        step_expected = "\n".join(str(s.get("expected") or "") for s in steps)
        test_data_text = json.dumps(c.test_data or {}, ensure_ascii=False) if c.test_data else ""
        api_method, api_path = api_links.get(c.api_definition_id, ("", "")) if c.api_definition_id else ("", "")
        rows.append(
            [
                sanitize_csv_cell(c.id),
                sanitize_csv_cell(suite_paths.get(c.suite_id, "") if c.suite_id else ""),
                sanitize_csv_cell(c.title),
                sanitize_csv_cell(c.case_type),
                sanitize_csv_cell(c.category),
                sanitize_csv_cell(c.priority),
                sanitize_csv_cell(c.preconditions),
                sanitize_csv_cell(step_actions),
                sanitize_csv_cell(step_expected),
                sanitize_csv_cell(c.expected_result),
                sanitize_csv_cell(test_data_text),
                sanitize_csv_cell(",".join(c.tags or [])),
                sanitize_csv_cell(c.external_id or ""),
                sanitize_csv_cell(api_method),
                sanitize_csv_cell(api_path),
                sanitize_csv_cell(c.review_status),
            ]
        )
    return rows


def _export_csv(
    project_id: int, cases: list[TestCase], suite_paths: dict[int, str], api_links: dict[int, tuple[str, str]]
) -> tuple[bytes, str, str]:
    sio = io.StringIO()
    writer = csv.writer(sio)
    writer.writerow(EXPORT_HEADERS)
    writer.writerows(_build_csv_rows(cases, suite_paths, api_links))
    return sio.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8", f"project_{project_id}_cases.csv"


def _build_xmind_case_node(case: TestCase) -> dict[str, Any]:
    children: list[dict[str, str]] = []
    if case.preconditions:
        children.append({"id": f"pre-{case.id}", "title": f"前置：{case.preconditions}"})
    for idx, st in enumerate(case.steps or [], start=1):
        if isinstance(st, dict) and st.get("action"):
            children.append({"id": f"st-{case.id}-{idx}", "title": f"步骤：{st['action']}"})
            if st.get("expected"):
                children.append({"id": f"ste-{case.id}-{idx}", "title": f"预期：{st['expected']}"})
    if case.expected_result:
        children.append({"id": f"exp-{case.id}", "title": f"预期：{case.expected_result}"})
    node: dict[str, Any] = {
        "id": f"case-{case.id}",
        "title": case.title,
        "labels": case.tags or [],
        "markers": [{"markerId": f"priority-{PRIORITY_TO_MARKER.get(case.priority, 3)}"}],
    }
    if children:
        node["children"] = {"attached": children}
    return node


def _insert_nested_xmind_topic(root_children: list[dict[str, Any]], path_parts: list[str], case_node: dict[str, Any]) -> None:
    cur_list = root_children
    for idx, part in enumerate(path_parts):
        existing = next((n for n in cur_list if n.get("title") == part and not str(n.get("id", "")).startswith("case-")), None)
        if existing is None:
            existing = {"id": f"suite-{abs(hash(tuple(path_parts[: idx + 1])))}", "title": part, "children": {"attached": []}}
            cur_list.append(existing)
        cur_list = existing.setdefault("children", {}).setdefault("attached", [])
    cur_list.append(case_node)


def _export_xmind(project_id: int, cases: list[TestCase], suite_paths: dict[int, str]) -> tuple[bytes, str, str]:
    suite_nodes: list[dict[str, Any]] = []
    for c in cases:
        spath = suite_paths.get(c.suite_id, DEFAULT_SUITE_NAME) if c.suite_id else DEFAULT_SUITE_NAME
        parts = [p.strip() for p in spath.split(SUITE_PATH_SEPARATOR) if p.strip()] or [DEFAULT_SUITE_NAME]
        _insert_nested_xmind_topic(suite_nodes, parts, _build_xmind_case_node(c))

    content_json = [
        {
            "id": f"sheet-{project_id}",
            "class": "sheet",
            "title": f"Project {project_id} TestCases",
            "rootTopic": {
                "id": f"root-{project_id}",
                "title": f"项目 #{project_id} 测试用例集",
                "children": {"attached": suite_nodes},
            },
        }
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("content.json", json.dumps(content_json, ensure_ascii=False, indent=2))
        zf.writestr("metadata.json", json.dumps({"creator": {"name": "AI-Test-Project V2"}}, ensure_ascii=False))
    return buf.getvalue(), "application/vnd.xmind.workbook", f"project_{project_id}_cases.xmind"


class ExportService:
    """测试用例多格式导出、范围计数、模板下载与 JUnit XML 导入服务。"""

    @staticmethod
    def count_export_cases(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        scope: str | None = None,
        case_ids: list[int] | None = None,
        suite_id: int | None = None,
        include_descendants: bool = True,
        keyword: str | None = None,
        case_type: str | None = None,
        priority: str | None = None,
        review_status: str | None = None,
        requirement_id: int | None = None,
        api_definition_id: int | None = None,
        category: str | None = None,
        include_archived: bool = False,
    ) -> int:
        require_project_role(db, auth, project_id, min_role="viewer")
        conds = _build_export_filter_conditions(
            db, project_id, scope=scope, case_ids=case_ids, suite_id=suite_id,
            include_descendants=include_descendants, keyword=keyword, case_type=case_type,
            priority=priority, review_status=review_status, requirement_id=requirement_id,
            api_definition_id=api_definition_id, category=category, include_archived=include_archived,
        )
        return int(db.scalar(select(func.count()).select_from(TestCase).where(*conds)) or 0)

    @staticmethod
    def export_cases(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        file_format: str = "xlsx",
        scope: str | None = None,
        case_ids: list[int] | None = None,
        suite_id: int | None = None,
        include_descendants: bool = True,
        keyword: str | None = None,
        case_type: str | None = None,
        priority: str | None = None,
        review_status: str | None = None,
        requirement_id: int | None = None,
        api_definition_id: int | None = None,
        category: str | None = None,
        include_archived: bool = False,
    ) -> tuple[bytes, str, str]:
        """按授权范围（selected / filtered / all）导出全量测试用例并附便携接口关联列。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        fmt = file_format.lower()
        if fmt not in {"xlsx", "csv", "xmind"}:
            raise AppError(400, "UNSUPPORTED_EXPORT_FORMAT", "导出格式仅支持 xlsx、csv 或 xmind")
        conds = _build_export_filter_conditions(
            db, project_id, scope=scope, case_ids=case_ids, suite_id=suite_id,
            include_descendants=include_descendants, keyword=keyword, case_type=case_type,
            priority=priority, review_status=review_status, requirement_id=requirement_id,
            api_definition_id=api_definition_id, category=category, include_archived=include_archived,
        )
        cases = list(db.scalars(select(TestCase).where(*conds).order_by(TestCase.id.asc())).all())
        suite_paths = build_suite_path_map(db, project_id)
        api_links = _load_portable_api_links(db, project_id, cases)
        scope_desc = (
            "all"
            if scope == "all"
            else (f"selected:{len(case_ids)}" if (scope == "selected" or case_ids) else (f"suite:{suite_id}" if suite_id else "filtered"))
        )
        if fmt == "xlsx":
            req_rows = db.scalars(
                select(TestRequirement).where(TestRequirement.project_id == project_id, TestRequirement.deleted_at.is_(None))
            ).all()
            point_rows = db.scalars(
                select(TestPoint).where(TestPoint.project_id == project_id, TestPoint.deleted_at.is_(None))
            ).all()
            req_keys = {r.id: (r.code.strip() if r.code and r.code.strip() else r.title) for r in req_rows}
            point_titles = {p.id: p.title for p in point_rows}
            raw = build_native_xlsx(
                project_id, cases, suite_paths, scope_summary=scope_desc,
                requirement_keys=req_keys, point_titles=point_titles, api_links=api_links,
            )
            return raw, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", f"project_{project_id}_cases.xlsx"
        if fmt == "csv":
            return _export_csv(project_id, cases, suite_paths, api_links)
        return _export_xmind(project_id, cases, suite_paths)

    @staticmethod
    def download_template(db: Session, auth: AuthContext, project_id: int, *, file_format: str = "xlsx") -> tuple[bytes, str, str]:
        require_project_role(db, auth, project_id, min_role="viewer")
        fmt = file_format.lower()
        if fmt == "xlsx":
            return build_template_xlsx(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "test_cases_native_template.xlsx"
        if fmt == "csv":
            return build_template_csv(), "text/csv; charset=utf-8", "test_cases_template.csv"
        raise AppError(400, "UNSUPPORTED_TEMPLATE_FORMAT", "模板格式仅支持 xlsx 或 csv")

    @staticmethod
    def import_junit_xml(
        db: Session, auth: AuthContext, project_id: int, xml_bytes: bytes, run_name: str = "CI JUnit 导入"
    ) -> TestRunOut:
        """复用 TestJam defusedxml 安全解析 JUnit XML 并写入统一 TestRun / TestResult。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        try:
            root = DefusedET.fromstring(xml_bytes)
        except Exception as exc:  # noqa: BLE001
            raise AppError(400, "INVALID_JUNIT_XML", f"JUnit XML 解析失败：{exc}") from exc

        run = ExecutionService.create_run(
            db, org_id=org_id, project_id=project_id, run_type="ci_import", name=run_name, user_id=auth.user_id
        )
        for tc in root.iter("testcase"):
            name = tc.get("name") or "unnamed"
            duration_ms = int(float(tc.get("time") or 0) * 1000)
            failure = tc.find("failure")
            error = tc.find("error")
            skipped = tc.find("skipped")
            if failure is not None or error is not None:
                elem = failure if failure is not None else error
                ExecutionService.add_result(
                    db, run=run, case_title=name, status="failed", duration_ms=duration_ms,
                    error_message=(elem.get("message") or elem.text or "")[:2000],
                )
            elif skipped is not None:
                ExecutionService.add_result(db, run=run, case_title=name, status="skipped", duration_ms=duration_ms)
            else:
                ExecutionService.add_result(db, run=run, case_title=name, status="passed", duration_ms=duration_ms)

        ExecutionService.finalize_run(db, run)
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)
