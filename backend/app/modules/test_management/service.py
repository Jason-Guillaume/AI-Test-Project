"""测试管理向后兼容门面（保留供跨模块调用方如 agents 模块平滑调用）。

原 725 行单体服务已按业务职责拆分至 `services/` 子包：
- requirement_service: 需求、测试范围树、测试策略、覆盖率
- point_service: 测试点管理
- case_service: 测试用例 CRUD、版本快照/回滚、复制、批量操作
- import_export_service: CSV / Excel / XMind 导入预览与导出、JUnit 导入
- generation_service: 测试点/用例生成批次、草稿重复识别、审核与入库
- scenario_service: 可编排业务场景与流程执行
- suite_service / case_run_service: 目录执行、用例直接运行、手工结果登记与失败重跑（测试计划已下线）
- recycle_bin_service: 软删除回收站与资源恢复
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.modules.test_management.services.case_service import CaseService
from app.modules.test_management.services.import_export_service import ImportExportService
from app.modules.test_management.services.scenario_service import ScenarioService
from app.modules.test_management.services.suite_service import SuiteService


class TestManagementService:
    """跨模块向后兼容门面类（保持原方法签名不变）。"""

    list_suites = SuiteService.list_suites
    create_suite = SuiteService.create_suite
    execute_suite = SuiteService.execute_suite

    list_scenarios = ScenarioService.list_scenarios
    create_scenario = ScenarioService.create_scenario
    execute_scenario = ScenarioService.execute_scenario

    list_cases = CaseService.list_cases
    create_case = CaseService.create_case
    update_case = CaseService.update_case
    review_case = CaseService.review_case
    archive_case = CaseService.archive_case
    batch_update_cases = CaseService.batch_update_cases
    batch_delete_cases = CaseService.batch_delete_cases


    import_junit_xml = ImportExportService.import_junit_xml

    @staticmethod
    def export_cases_excel(db: Session, auth: AuthContext, project_id: int) -> bytes:
        data, _, _ = ImportExportService.export_cases(db, auth, project_id, file_format="xlsx")
        return data

    @staticmethod
    def import_cases_excel(db: Session, auth: AuthContext, project_id: int, content: bytes) -> dict[str, int]:
        # 旧入口同样遵循预览摘要契约：先签发受限作用域 preview_digest，再原子确认导入
        preview = ImportExportService.preview_import(
            db,
            auth,
            project_id,
            filename="legacy.xlsx",
            payload=content,
            file_format="xlsx",
            duplicate_strategy="create_new",
        )
        res = ImportExportService.confirm_import(
            db,
            auth,
            project_id,
            filename="legacy.xlsx",
            payload=content,
            file_format="xlsx",
            duplicate_strategy="create_new",
            partial_success=True,
            preview_digest=preview.preview_digest,
        )
        return {"imported": res.created}
