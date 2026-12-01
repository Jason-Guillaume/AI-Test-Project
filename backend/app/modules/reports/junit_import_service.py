"""安全 JUnit XML 导入服务（防 XXE、幂等去重、严格格式校验、失败明细与统一结果转换）。

参考 jamofer/testjam (c23f6767, MIT) `result_imports.py` 的 defusedxml 解析模式，
统一接入 V2 公共 TestRun / TestResult / Artifact / Report 协议。
"""
from __future__ import annotations

import hashlib

import defusedxml.ElementTree as DefusedET
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.models import TestResult, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.reports.schemas import JUnitImportFailureDetail, JUnitImportResponse
from app.modules.system.service import record_audit

MAX_JUNIT_XML_BYTES = 10 * 1024 * 1024  # 10MB


class JUnitImportService:
    """安全 JUnit XML 导入与幂等转换服务。"""

    @staticmethod
    def _build_response(
        db: Session,
        *,
        run: TestRun,
        report: Report,
        idempotency_key: str,
        reused: bool,
    ) -> JUnitImportResponse:
        rows = db.scalars(select(TestResult).where(TestResult.run_id == run.id).order_by(TestResult.id.asc())).all()
        failures = [
            JUnitImportFailureDetail(
                case_title=r.case_title,
                status=r.status,
                error_message=r.error_message,
                duration_ms=r.duration_ms,
            )
            for r in rows
            if r.status in {"failed", "error", "blocked"}
        ]
        pass_rate = float((run.summary_json or {}).get("pass_rate", 0.0))
        return JUnitImportResponse(
            idempotent_reused=reused,
            idempotency_key=idempotency_key,
            run_id=run.id,
            report_id=report.id,
            run_status=run.status,
            total_count=run.total_count,
            passed_count=run.passed_count,
            failed_count=run.failed_count,
            blocked_count=run.blocked_count,
            skipped_count=run.skipped_count,
            cancelled_count=run.cancelled_count,
            duration_ms=run.duration_ms,
            pass_rate=pass_rate,
            failures=failures,
        )

    @staticmethod
    def _find_existing_import(
        db: Session, *, project_id: int, effective_key: str
    ) -> JUnitImportResponse | None:
        """幂等校验：若已存在同键导入记录则直接复用。"""
        existing_run = db.scalar(
            select(TestRun).where(
                TestRun.project_id == project_id,
                TestRun.import_idempotency_key == effective_key,
            )
        )
        if existing_run is None:
            return None
        existing_report = db.scalar(
            select(Report).where(Report.run_id == existing_run.id, Report.project_id == project_id)
        )
        if existing_report is None:
            return None
        return JUnitImportService._build_response(
            db, run=existing_run, report=existing_report, idempotency_key=effective_key, reused=True
        )

    @staticmethod
    def _parse_junit_testcases(xml_bytes: bytes) -> list:
        """使用 defusedxml 安全解析并提取全部 <testcase> 节点（防御 XXE/实体扩展）。"""
        try:
            root = DefusedET.fromstring(xml_bytes)
        except Exception as exc:  # noqa: BLE001
            raise AppError(400, "INVALID_JUNIT_XML", f"JUnit XML 安全解析失败：{exc}") from exc

        tag_name = root.tag.split("}")[-1].lower()
        if tag_name not in {"testsuite", "testsuites"}:
            raise AppError(
                400, "INVALID_JUNIT_ROOT", f"非标准 JUnit XML 根节点：<{root.tag}>（仅支持 testsuite 或 testsuites）"
            )

        testcases = list(root.iter("testcase"))
        if not testcases:
            raise AppError(400, "EMPTY_JUNIT_TESTCASES", "JUnit XML 中未包含任何 <testcase> 执行结果")
        return testcases

    @staticmethod
    def _record_testcase_result(db: Session, run: TestRun, tc) -> None:
        """解析单条 <testcase> 并写入统一 TestResult。"""
        classname = (tc.get("classname") or "").strip()
        name = (tc.get("name") or "").strip()
        if not name:
            raise AppError(400, "INVALID_JUNIT_TESTCASE", "存在缺少 name 属性的 <testcase> 节点")
        case_title = f"{classname}::{name}" if classname else name
        try:
            duration_ms = max(0, int(float(tc.get("time") or 0) * 1000))
        except ValueError as exc:
            raise AppError(400, "INVALID_JUNIT_TIME", f"用例 {case_title} 的 time 属性格式非法") from exc

        failure = tc.find("failure")
        error = tc.find("error")
        skipped = tc.find("skipped")
        system_out = (tc.findtext("system-out") or "")[:2000]

        if failure is not None or error is not None:
            elem = failure if failure is not None else error
            assert elem is not None
            err_type = elem.get("type") or ("failure" if failure is not None else "error")
            err_msg = elem.get("message") or ""
            err_body = (elem.text or "").strip()
            combined = f"[{err_type}] {err_msg}".strip()
            if err_body and err_body not in combined:
                combined = f"{combined}\n{err_body}".strip()
            ExecutionService.add_result(
                db,
                run=run,
                case_title=case_title[:255],
                status="failed",
                duration_ms=duration_ms,
                actual_result=system_out,
                error_message=combined[:4000],
                metrics_json={"classname": classname, "failure_type": err_type},
            )
        elif skipped is not None:
            skip_msg = (skipped.get("message") or skipped.text or "").strip()
            status_val = "blocked" if "blocked" in skip_msg.lower() else "skipped"
            ExecutionService.add_result(
                db,
                run=run,
                case_title=case_title[:255],
                status=status_val,
                duration_ms=duration_ms,
                actual_result=skip_msg[:2000],
                metrics_json={"classname": classname},
            )
        else:
            ExecutionService.add_result(
                db,
                run=run,
                case_title=case_title[:255],
                status="passed",
                duration_ms=duration_ms,
                actual_result=system_out,
                metrics_json={"classname": classname},
            )

    @staticmethod
    def _finalize_and_create_report(
        db: Session,
        auth: AuthContext,
        *,
        org_id: int,
        project_id: int,
        run: TestRun,
        xml_bytes: bytes,
        filename: str,
        report_type: str,
        effective_key: str,
    ) -> Report:
        """保存原始 XML 产物、汇总运行结论并创建统一测试报告与审计日志。"""
        xml_art = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run.id,
            kind="report",
            filename=filename or "junit.xml",
            content=xml_bytes,
            content_type="application/xml",
        )
        ExecutionService.finalize_run(
            db,
            run,
            summary_extra={
                "source": "junit_xml",
                "idempotency_key": effective_key,
                "junit_artifact_id": xml_art.id,
            },
        )
        rep = Report(
            project_id=project_id,
            run_id=run.id,
            report_type=report_type,
            title=f"JUnit 报告：{run.name}",
            summary_json=run.summary_json,
            created_by=auth.user_id,
        )
        db.add(rep)
        db.flush()
        record_audit(
            db,
            action="report.junit_import",
            resource_type="report",
            resource_id=rep.id,
            summary=f"导入 JUnit XML：{run.name}（共 {run.total_count} 条，结论 {run.status}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        return rep

    @staticmethod
    def import_junit_xml(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        xml_bytes: bytes,
        filename: str = "junit.xml",
        run_name: str = "JUnit XML 导入",
        report_type: str = "local_pipeline",
        idempotency_key: str | None = None,
    ) -> JUnitImportResponse:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        if not xml_bytes or len(xml_bytes) > MAX_JUNIT_XML_BYTES:
            raise AppError(400, "INVALID_JUNIT_SIZE", "JUnit XML 内容为空或超过 10MB 上限")

        digest = hashlib.sha256(xml_bytes).hexdigest()
        effective_key = (idempotency_key or f"junit:{project_id}:{digest}")[:128]

        reused = JUnitImportService._find_existing_import(db, project_id=project_id, effective_key=effective_key)
        if reused is not None:
            return reused

        testcases = JUnitImportService._parse_junit_testcases(xml_bytes)
        run = ExecutionService.create_run(
            db,
            org_id=org_id,
            project_id=project_id,
            run_type="ci_import",
            name=run_name.strip() or "JUnit XML 导入",
            user_id=auth.user_id,
        )
        run.import_idempotency_key = effective_key

        for tc in testcases:
            JUnitImportService._record_testcase_result(db, run, tc)

        rep = JUnitImportService._finalize_and_create_report(
            db,
            auth,
            org_id=org_id,
            project_id=project_id,
            run=run,
            xml_bytes=xml_bytes,
            filename=filename,
            report_type=report_type,
            effective_key=effective_key,
        )
        db.commit()
        db.refresh(run)
        db.refresh(rep)
        return JUnitImportService._build_response(
            db, run=run, report=rep, idempotency_key=effective_key, reused=False
        )
