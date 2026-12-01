"""测试用例多格式导出（Excel / CSV / XMind）与 JUnit XML 导入服务。"""
from __future__ import annotations

import csv
import io
import json
import zipfile
from typing import Any

import defusedxml.ElementTree as DefusedET
import openpyxl
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.test_management.models import TestCase, TestSuite
from app.modules.test_management.services.import_parser_service import (
    DEFAULT_SUITE_NAME,
    SUITE_PATH_SEPARATOR,
)

EXPORT_HEADERS = ["ID", "套件", "标题", "类型", "分类", "优先级", "前置条件", "步骤", "预期结果", "标签", "外部编号", "评审状态"]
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


def _build_export_rows(cases: list[TestCase], suite_paths: dict[int, str]) -> list[list[Any]]:
    return [
        [
            c.id,
            suite_paths.get(c.suite_id, "") if c.suite_id else "",
            c.title,
            c.case_type,
            c.category,
            c.priority,
            c.preconditions,
            "\n".join(str(s.get("action") or s.get("name") or "") for s in (c.steps or []) if isinstance(s, dict)),
            c.expected_result,
            ",".join(c.tags or []),
            c.external_id or "",
            c.review_status,
        ]
        for c in cases
    ]


def _export_xlsx(project_id: int, rows: list[list[Any]]) -> tuple[bytes, str, str]:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "TestCases"
    ws.append(EXPORT_HEADERS)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return (
        buf.getvalue(),
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        f"project_{project_id}_cases.xlsx",
    )


def _export_csv(project_id: int, rows: list[list[Any]]) -> tuple[bytes, str, str]:
    sio = io.StringIO()
    writer = csv.writer(sio)
    writer.writerow(EXPORT_HEADERS)
    writer.writerows(rows)
    return sio.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8", f"project_{project_id}_cases.csv"


def _build_xmind_case_node(case: TestCase) -> dict[str, Any]:
    children: list[dict[str, str]] = []
    if case.preconditions:
        children.append({"id": f"pre-{case.id}", "title": f"前置：{case.preconditions}"})
    for idx, st in enumerate(case.steps or [], start=1):
        if isinstance(st, dict) and st.get("action"):
            children.append({"id": f"st-{case.id}-{idx}", "title": f"步骤：{st['action']}"})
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


def _export_xmind(project_id: int, cases: list[TestCase], suite_paths: dict[int, str]) -> tuple[bytes, str, str]:
    grouped: dict[str, list[TestCase]] = {}
    for c in cases:
        spath = suite_paths.get(c.suite_id, DEFAULT_SUITE_NAME) if c.suite_id else DEFAULT_SUITE_NAME
        grouped.setdefault(spath, []).append(c)

    suite_nodes = [
        {
            "id": f"suite-{abs(hash(spath))}",
            "title": spath,
            "children": {"attached": [_build_xmind_case_node(c) for c in scases]},
        }
        for spath, scases in grouped.items()
    ]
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
    """测试用例多格式导出与 JUnit XML 导入服务。"""

    @staticmethod
    def export_cases(
        db: Session, auth: AuthContext, project_id: int, *, file_format: str = "xlsx"
    ) -> tuple[bytes, str, str]:
        """导出测试用例为 Excel (.xlsx)、CSV (.csv) 或 XMind (.xmind)。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        fmt = file_format.lower()
        if fmt not in {"xlsx", "csv", "xmind"}:
            raise AppError(400, "UNSUPPORTED_EXPORT_FORMAT", "导出格式仅支持 xlsx、csv 或 xmind")
        cases = list(
            db.scalars(
                select(TestCase)
                .where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
                .order_by(TestCase.id.asc())
            ).all()
        )
        suite_paths = build_suite_path_map(db, project_id)
        if fmt == "xlsx":
            return _export_xlsx(project_id, _build_export_rows(cases, suite_paths))
        if fmt == "csv":
            return _export_csv(project_id, _build_export_rows(cases, suite_paths))
        return _export_xmind(project_id, cases, suite_paths)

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
                    db,
                    run=run,
                    case_title=name,
                    status="failed",
                    duration_ms=duration_ms,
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
