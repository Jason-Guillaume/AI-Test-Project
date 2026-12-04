"""缺陷批量导入（Excel/CSV）与批量导出（Excel）服务。"""
from __future__ import annotations

import csv
import io

import openpyxl
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.defects.defect_service import DefectService
from app.modules.defects.models import Defect, DefectComment
from app.modules.defects.schemas import DefectImportResult, DefectImportRowError
from app.modules.system.service import record_audit

VALID_CATEGORIES = {"functional", "api", "ui", "security", "performance"}
VALID_SEVERITIES = {"critical", "high", "medium", "low"}
VALID_PRIORITIES = {"P0", "P1", "P2", "P3"}

_HEADER_ALIAS_MAP: dict[str, str] = {
    "标题": "title",
    "缺陷标题": "title",
    "title": "title",
    "模块": "module_name",
    "所属模块": "module_name",
    "module_name": "module_name",
    "类型": "category",
    "缺陷类型": "category",
    "category": "category",
    "严重程度": "severity",
    "severity": "severity",
    "优先级": "priority",
    "priority": "priority",
    "复现步骤": "reproduction_steps",
    "reproduction_steps": "reproduction_steps",
    "实际结果": "actual_result",
    "actual_result": "actual_result",
    "预期结果": "expected_result",
    "expected_result": "expected_result",
    "修复记录": "fix_record",
    "fix_record": "fix_record",
}


class DefectIOService:
    """缺陷批量导入与 Excel 导出服务。"""

    @staticmethod
    def export_excel(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        defect_ids: list[int] | None = None,
        status_filter: str | None = None,
        severity: str | None = None,
        priority: str | None = None,
        keyword: str | None = None,
    ) -> bytes:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(Defect).where(Defect.project_id == project_id, Defect.deleted_at.is_(None))
        if defect_ids:
            stmt = stmt.where(Defect.id.in_(defect_ids))
        if status_filter:
            stmt = stmt.where(Defect.status == status_filter)
        if severity:
            stmt = stmt.where(Defect.severity == severity)
        if priority:
            stmt = stmt.where(Defect.priority == priority)
        if keyword and keyword.strip():
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(Defect.title.ilike(pattern), Defect.defect_key.ilike(pattern)))
        rows = db.scalars(stmt.order_by(Defect.id.desc())).all()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Defects"
        headers = ["编号", "标题", "模块", "类型", "严重程度", "优先级", "状态", "复现步骤", "实际结果", "预期结果", "修复记录"]
        for c_idx, val in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=c_idx)
            cell.value = val
            cell.data_type = "s"
            cell.number_format = "@"
        for r_idx, d in enumerate(rows, start=2):
            vals = [
                d.defect_key, d.title, d.module_name, d.category, d.severity, d.priority,
                d.status, d.reproduction_steps, d.actual_result, d.expected_result, d.fix_record,
            ]
            for c_idx, val in enumerate(vals, start=1):
                cell = ws.cell(row=r_idx, column=c_idx)
                cell.value = "" if val is None else str(val)
                cell.data_type = "s"
                cell.number_format = "@"
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    @staticmethod
    def _parse_rows(filename: str, content: bytes) -> list[dict[str, str]]:
        lower = filename.lower()
        raw_rows: list[list[str]] = []
        if lower.endswith(".csv"):
            text = content.decode("utf-8-sig", errors="replace")
            reader = csv.reader(io.StringIO(text))
            raw_rows = [[str(cell).strip() for cell in row] for row in reader]
        elif lower.endswith(".xlsx"):
            wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
            ws = wb.active
            for row in ws.iter_rows(values_only=True):
                raw_rows.append([str(cell).strip() if cell is not None else "" for cell in row])
        else:
            raise AppError(400, "UNSUPPORTED_IMPORT_FORMAT", "仅支持 .xlsx 或 .csv 格式导入")

        if len(raw_rows) < 2:
            raise AppError(400, "EMPTY_IMPORT_FILE", "导入文件缺少表头或数据行")

        header_map: dict[int, str] = {}
        for idx, col in enumerate(raw_rows[0]):
            canonical = _HEADER_ALIAS_MAP.get(col.strip()) or _HEADER_ALIAS_MAP.get(col.strip().lower())
            if canonical:
                header_map[idx] = canonical
        if "title" not in header_map.values():
            raise AppError(400, "MISSING_TITLE_COLUMN", "导入文件必须包含「标题」或「title」列")

        parsed: list[dict[str, str]] = []
        for row in raw_rows[1:]:
            if not any(cell.strip() for cell in row):
                continue
            item: dict[str, str] = {}
            for idx, field in header_map.items():
                item[field] = row[idx].strip() if idx < len(row) else ""
            parsed.append(item)
        return parsed

    @staticmethod
    def import_defects(
        db: Session, auth: AuthContext, project_id: int, *, filename: str, content: bytes
    ) -> DefectImportResult:
        """批量导入缺陷：逐行校验枚举与必填字段，合法行批量入库，错误行返回精确行号与原因。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        parsed_rows = DefectIOService._parse_rows(filename, content)

        created_keys: list[str] = []
        errors: list[DefectImportRowError] = []

        for idx, row in enumerate(parsed_rows, start=2):
            title = row.get("title", "")
            if len(title) < 2:
                errors.append(DefectImportRowError(row_number=idx, reason="标题不能为空且长度至少 2 个字符"))
                continue

            category = (row.get("category") or "functional").lower()
            severity = (row.get("severity") or "medium").lower()
            priority = (row.get("priority") or "P2").upper()
            if category not in VALID_CATEGORIES:
                errors.append(DefectImportRowError(row_number=idx, reason=f"不支持的缺陷类型：{category}"))
                continue
            if severity not in VALID_SEVERITIES:
                errors.append(DefectImportRowError(row_number=idx, reason=f"不支持的严重程度：{severity}"))
                continue
            if priority not in VALID_PRIORITIES:
                errors.append(DefectImportRowError(row_number=idx, reason=f"不支持的优先级：{priority}"))
                continue

            key = DefectService.next_defect_key(db, project_id)
            defect = Defect(
                project_id=project_id,
                defect_key=key,
                title=title[:255],
                module_name=row.get("module_name", "")[:120],
                category=category,
                severity=severity,
                priority=priority,
                status="待确认",
                reproduction_steps=row.get("reproduction_steps", ""),
                actual_result=row.get("actual_result", ""),
                expected_result=row.get("expected_result", ""),
                fix_record=row.get("fix_record", ""),
                reporter_user_id=auth.user_id,
            )
            db.add(defect)
            db.flush()
            db.add(
                DefectComment(
                    defect_id=defect.id,
                    author_user_id=auth.user_id,
                    author_name=auth.username,
                    content=f"批量导入创建缺陷 {defect.defect_key}（来源：{filename}）",
                    is_system_event=True,
                    event_type="created",
                )
            )
            created_keys.append(key)

        record_audit(
            db,
            action="defect.batch_import",
            resource_type="defect",
            resource_id=project_id,
            summary=f"批量导入缺陷：成功 {len(created_keys)} 条，失败 {len(errors)} 条",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        return DefectImportResult(
            total_rows=len(parsed_rows),
            created_count=len(created_keys),
            failed_count=len(errors),
            created_keys=created_keys,
            errors=errors,
        )
