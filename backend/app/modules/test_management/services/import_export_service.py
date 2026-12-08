"""测试用例多格式（CSV / Excel / XMind）导入导出与 JUnit XML 导入门面服务。

源码复用自 jamofer/testjam (c23f6767, MIT) `services/case_csv_import.py` 与 `defusedxml` JUnit 解析，
并按导入解析、导入确认、导出服务拆分，保留原模块对外导出向后兼容。
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.modules.execution.schemas import TestRunOut
from app.modules.test_management.schemas.cases import ImportConfirmOut, ImportPreviewOut
from app.modules.test_management.services.export_service import ExportService, build_suite_path_map
from app.modules.test_management.services.import_confirm_service import ImportConfirmService, SuiteResolver
from app.modules.test_management.services.import_parser_service import (
    CANDIDATE_DELIMITERS,
    COLUMN_ALIASES,
    DEFAULT_SUITE_NAME,
    MAX_TITLE_LENGTH,
    SNIFF_SAMPLE_CHARS,
    SUITE_PATH_SEPARATOR,
    TAG_SEPARATORS,
    VALID_CASE_TYPES,
    VALID_PRIORITIES,
    build_field_mapping,
    decode_csv,
    detect_format,
    extract_raw_rows_csv,
    extract_raw_rows_xlsx,
    extract_raw_rows_xmind,
    parse_steps,
    parse_tags,
    sniff_dialect,
)

# 兼容原模块内部符号引用
_SuiteResolver = SuiteResolver
_decode_csv = decode_csv
_sniff_dialect = sniff_dialect
_parse_tags = parse_tags
_parse_steps = parse_steps
_detect_format = detect_format
_extract_raw_rows_csv = extract_raw_rows_csv
_extract_raw_rows_xlsx = extract_raw_rows_xlsx
_extract_raw_rows_xmind = extract_raw_rows_xmind


class ImportExportService:
    """多格式测试用例导入预览/确认/导出与 JUnit XML 导入服务。"""

    @staticmethod
    def _build_mapping(headers: list[str], custom_mapping: dict[str, str] | None) -> dict[str, str]:
        return build_field_mapping(headers, custom_mapping)

    @staticmethod
    def _parse_and_validate(
        db: Session,
        project_id: int,
        *,
        filename: str,
        payload: bytes,
        file_format: str | None = None,
        field_mapping: dict[str, str] | None = None,
    ) -> ImportPreviewOut:
        return ImportConfirmService.parse_and_validate(
            db,
            project_id,
            filename=filename,
            payload=payload,
            file_format=file_format,
            field_mapping=field_mapping,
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
        return ImportConfirmService.preview_import(
            db,
            auth,
            project_id,
            filename=filename,
            payload=payload,
            file_format=file_format,
            field_mapping=field_mapping,
            sheet_name=sheet_name,
            sheet_names=sheet_names,
            header_row=header_row,
            sheet_header_rows=sheet_header_rows,
            sheet_field_mappings=sheet_field_mappings,
            use_sheet_as_suite=use_sheet_as_suite,
            default_case_type=default_case_type,
            auto_bind_api=auto_bind_api,
            duplicate_strategy=duplicate_strategy,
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
        return ImportConfirmService.confirm_import(
            db,
            auth,
            project_id,
            filename=filename,
            payload=payload,
            file_format=file_format,
            field_mapping=field_mapping,
            duplicate_strategy=duplicate_strategy,
            partial_success=partial_success,
            default_suite_id=default_suite_id,
            sheet_name=sheet_name,
            sheet_names=sheet_names,
            header_row=header_row,
            sheet_header_rows=sheet_header_rows,
            sheet_field_mappings=sheet_field_mappings,
            use_sheet_as_suite=use_sheet_as_suite,
            default_case_type=default_case_type,
            auto_bind_api=auto_bind_api,
            preview_digest=preview_digest,
        )

    @staticmethod
    def _suite_path_map(db: Session, project_id: int) -> dict[int, str]:
        return build_suite_path_map(db, project_id)

    @staticmethod
    def count_export_cases(db: Session, auth: AuthContext, project_id: int, **kwargs: object) -> int:
        return ExportService.count_export_cases(db, auth, project_id, **kwargs)  # type: ignore[arg-type]

    @staticmethod
    def export_cases(
        db: Session, auth: AuthContext, project_id: int, *, file_format: str = "xlsx", **kwargs: object
    ) -> tuple[bytes, str, str]:
        return ExportService.export_cases(db, auth, project_id, file_format=file_format, **kwargs)  # type: ignore[arg-type]

    @staticmethod
    def download_template(
        db: Session, auth: AuthContext, project_id: int, *, file_format: str = "xlsx"
    ) -> tuple[bytes, str, str]:
        return ExportService.download_template(db, auth, project_id, file_format=file_format)

    @staticmethod
    def import_junit_xml(
        db: Session, auth: AuthContext, project_id: int, xml_bytes: bytes, run_name: str = "CI JUnit 导入"
    ) -> TestRunOut:
        return ExportService.import_junit_xml(db, auth, project_id, xml_bytes, run_name=run_name)


__all__ = [
    "CANDIDATE_DELIMITERS",
    "COLUMN_ALIASES",
    "DEFAULT_SUITE_NAME",
    "ExportService",
    "ImportConfirmService",
    "ImportExportService",
    "MAX_TITLE_LENGTH",
    "SNIFF_SAMPLE_CHARS",
    "SUITE_PATH_SEPARATOR",
    "SuiteResolver",
    "TAG_SEPARATORS",
    "VALID_CASE_TYPES",
    "VALID_PRIORITIES",
]
