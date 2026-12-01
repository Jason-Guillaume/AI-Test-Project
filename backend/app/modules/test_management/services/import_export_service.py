"""测试用例多格式（CSV / Excel / XMind）导入导出与 JUnit XML 导入服务。

源码复用自 jamofer/testjam (c23f6767, MIT) `services/case_csv_import.py` 与 `defusedxml` JUnit 解析，
并扩展支持 Excel (.xlsx)、XMind (.xmind)、自定义字段映射、导入预览、重复识别、失败明细与部分成功策略。
"""
from __future__ import annotations

import csv
import io
import json
import re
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
from app.modules.system.service import record_audit
from app.modules.test_management.models import TestCase, TestCaseRevision, TestSuite
from app.modules.test_management.schemas.cases import (
    ImportConfirmOut,
    ImportPreviewOut,
    ImportRowPreview,
)
from app.modules.test_management.services.common import build_case_snapshot

# 复用自 TestJam case_csv_import.py 的核心解析常量
DEFAULT_SUITE_NAME = "Imported"
SUITE_PATH_SEPARATOR = "/"
TAG_SEPARATORS = re.compile(r"[,;，；]")
CANDIDATE_DELIMITERS = ",;\t"
SNIFF_SAMPLE_CHARS = 4096
MAX_TITLE_LENGTH = 255
VALID_CASE_TYPES = {"manual", "api", "web", "script", "scenario"}
VALID_PRIORITIES = {"P0", "P1", "P2", "P3"}

COLUMN_ALIASES: dict[str, str] = {
    "name": "title",
    "title": "title",
    "标题": "title",
    "用例标题": "title",
    "用例名称": "title",
    "suite": "suite_path",
    "section": "suite_path",
    "module": "suite_path",
    "套件": "suite_path",
    "所属模块": "suite_path",
    "目录": "suite_path",
    "case_type": "case_type",
    "type": "case_type",
    "类型": "case_type",
    "用例类型": "case_type",
    "priority": "priority",
    "优先级": "priority",
    "category": "category",
    "分类": "category",
    "preconditions": "preconditions",
    "前置条件": "preconditions",
    "steps": "steps",
    "步骤": "steps",
    "测试步骤": "steps",
    "expected": "expected_result",
    "expected_result": "expected_result",
    "expected_results": "expected_result",
    "预期结果": "expected_result",
    "tags": "tags",
    "标签": "tags",
    "external_id": "external_id",
    "外部编号": "external_id",
    "用例编号": "external_id",
}


class _SuiteResolver:
    """复用自 TestJam `_SuiteResolver`：按 `Parent / Child` 路径自动查找或创建树形测试套件并缓存。"""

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


def _decode_csv(payload: bytes) -> str:
    """复用自 TestJam `_decode`：兼容 UTF-8 BOM 与 Windows 编码。"""
    try:
        return payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        return payload.decode("gb18030", errors="replace")


def _sniff_dialect(text: str) -> type[csv.Dialect]:
    """复用自 TestJam `_dialect`：自动嗅探分隔符。"""
    header = text[:SNIFF_SAMPLE_CHARS].splitlines()[0] if text.strip() else ""
    try:
        return csv.Sniffer().sniff(header, delimiters=CANDIDATE_DELIMITERS)
    except csv.Error:
        return csv.excel


def _parse_tags(raw: str) -> list[str]:
    return [t.strip() for t in TAG_SEPARATORS.split(raw or "") if t.strip()]


def _parse_steps(raw_steps: str, raw_expected: str) -> list[dict[str, Any]]:
    actions = [line.strip() for line in (raw_steps or "").splitlines() if line.strip()]
    expected = [line.strip() for line in (raw_expected or "").splitlines() if line.strip()]
    if not actions:
        return []
    return [
        {
            "order": idx,
            "action": act,
            "expected": expected[idx - 1] if idx <= len(expected) else "",
        }
        for idx, act in enumerate(actions, start=1)
    ]


def _detect_format(filename: str, explicit_format: str | None = None) -> str:
    if explicit_format and explicit_format.lower() in {"csv", "xlsx", "xmind"}:
        return explicit_format.lower()
    lower = (filename or "").lower()
    if lower.endswith(".csv"):
        return "csv"
    if lower.endswith(".xmind"):
        return "xmind"
    if lower.endswith((".xlsx", ".xlsm")):
        return "xlsx"
    raise AppError(400, "UNSUPPORTED_IMPORT_FORMAT", "仅支持 csv、xlsx 或 xmind 格式文件")


def _extract_raw_rows_csv(payload: bytes) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    text = _decode_csv(payload)
    try:
        reader = csv.DictReader(io.StringIO(text), dialect=_sniff_dialect(text))
        headers = [h.strip() for h in (reader.fieldnames or []) if h and h.strip()]
        rows: list[tuple[int, dict[str, str]]] = []
        for idx, row in enumerate(reader, start=2):
            cleaned = {(k or "").strip(): str(v or "").strip() for k, v in row.items() if k}
            if any(cleaned.values()):
                rows.append((idx, cleaned))
        return headers, rows
    except csv.Error as exc:
        raise AppError(400, "INVALID_CSV_FILE", f"CSV 文件解析失败：{exc}") from exc


def _extract_raw_rows_xlsx(payload: bytes) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    try:
        wb = openpyxl.load_workbook(io.BytesIO(payload), data_only=True)
        ws = wb.active
    except Exception as exc:  # noqa: BLE001
        raise AppError(400, "INVALID_EXCEL_FILE", f"Excel 文件解析失败：{exc}") from exc

    all_rows = list(ws.iter_rows(values_only=True))
    if not all_rows:
        return [], []
    headers = [str(h).strip() if h is not None else "" for h in all_rows[0]]
    rows: list[tuple[int, dict[str, str]]] = []
    for idx, values in enumerate(all_rows[1:], start=2):
        row_dict: dict[str, str] = {}
        for col_i, header in enumerate(headers):
            if not header:
                continue
            val = values[col_i] if col_i < len(values) else ""
            row_dict[header] = "" if val is None else str(val).strip()
        if any(row_dict.values()):
            rows.append((idx, row_dict))
    return [h for h in headers if h], rows


def _extract_raw_rows_xmind(payload: bytes) -> tuple[list[str], list[tuple[int, dict[str, str]]]]:
    """安全解析 XMind 压缩包（支持 XMind Zen `content.json` 与传统 `content.xml`，XML 走 defusedxml）。

    约定思维导图层级：根节点（项目/模块）→ 中间节点（测试套件路径）→ 用例节点（或带 `步骤/预期` 子节点）。
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise AppError(400, "INVALID_XMIND_FILE", "无效的 XMind 压缩包文件") from exc

    headers = ["suite_path", "title", "priority", "preconditions", "steps", "expected_result", "tags"]
    rows: list[tuple[int, dict[str, str]]] = []

    def _walk_json_topic(topic: dict[str, Any], path: list[str]) -> None:
        title = str(topic.get("title") or "").strip()
        children = (topic.get("children") or {}).get("attached") or []
        labels = topic.get("labels") or []
        markers = [str(m.get("markerId") or "") for m in (topic.get("markers") or [])]
        priority = "P2"
        for m in markers:
            if "priority-1" in m:
                priority = "P0"
            elif "priority-2" in m:
                priority = "P1"
            elif "priority-3" in m:
                priority = "P2"
            elif "priority-4" in m:
                priority = "P3"
        notes = ((topic.get("notes") or {}).get("plain") or {}).get("content", "")

        if not children:
            if title:
                rows.append(
                    (
                        len(rows) + 1,
                        {
                            "suite_path": SUITE_PATH_SEPARATOR.join(path),
                            "title": title,
                            "priority": priority,
                            "preconditions": str(notes).strip(),
                            "steps": "",
                            "expected_result": "",
                            "tags": ",".join(str(x) for x in labels),
                        },
                    )
                )
            return

        # 若所有子节点均无孙节点且标题以 "预期:"/"步骤:" 开头，则当前节点视为用例节点
        leaf_children = [c for c in children if not ((c.get("children") or {}).get("attached") or [])]
        if len(leaf_children) == len(children) and any(
            str(c.get("title") or "").strip().startswith(("步骤:", "步骤：", "预期:", "预期：", "前置:", "前置："))
            for c in children
        ):
            steps_list: list[str] = []
            expected_list: list[str] = []
            pre_list: list[str] = [str(notes).strip()] if str(notes).strip() else []
            for c in children:
                ct = str(c.get("title") or "").strip()
                if ct.startswith(("步骤:", "步骤：")):
                    steps_list.append(ct.split(":", 1)[-1].split("：", 1)[-1].strip())
                elif ct.startswith(("预期:", "预期：")):
                    expected_list.append(ct.split(":", 1)[-1].split("：", 1)[-1].strip())
                elif ct.startswith(("前置:", "前置：")):
                    pre_list.append(ct.split(":", 1)[-1].split("：", 1)[-1].strip())
            rows.append(
                (
                    len(rows) + 1,
                    {
                        "suite_path": SUITE_PATH_SEPARATOR.join(path),
                        "title": title,
                        "priority": priority,
                        "preconditions": "\n".join(pre_list),
                        "steps": "\n".join(steps_list),
                        "expected_result": "\n".join(expected_list),
                        "tags": ",".join(str(x) for x in labels),
                    },
                )
            )
            return

        next_path = [*path, title] if title else path
        for child in children:
            _walk_json_topic(child, next_path)

    with zf:
        names = set(zf.namelist())
        if "content.json" in names:
            sheets = json.loads(zf.read("content.json").decode("utf-8"))
            for sheet in sheets if isinstance(sheets, list) else []:
                root_topic = sheet.get("rootTopic")
                if isinstance(root_topic, dict):
                    root_children = (root_topic.get("children") or {}).get("attached") or []
                    root_title = str(root_topic.get("title") or "").strip()
                    for child in root_children:
                        _walk_json_topic(child, [root_title] if root_title else [])
        elif "content.xml" in names:
            root = DefusedET.fromstring(zf.read("content.xml"))
            for topic in root.iter():
                if topic.tag.endswith("topic"):
                    title_elem = next((c for c in topic if c.tag.endswith("title")), None)
                    sub_topics = [
                        st for c in topic if c.tag.endswith("children") for ts in c for st in ts if st.tag.endswith("topic")
                    ]
                    if not sub_topics and title_elem is not None and (title_elem.text or "").strip():
                        rows.append(
                            (
                                len(rows) + 1,
                                {
                                    "suite_path": DEFAULT_SUITE_NAME,
                                    "title": (title_elem.text or "").strip(),
                                    "priority": "P2",
                                    "preconditions": "",
                                    "steps": "",
                                    "expected_result": "",
                                    "tags": "",
                                },
                            )
                        )
        else:
            raise AppError(400, "INVALID_XMIND_CONTENT", "XMind 文件缺少 content.json 或 content.xml")

    return headers, rows


class ImportExportService:
    """多格式测试用例导入预览/确认/导出与 JUnit XML 导入服务。"""

    @staticmethod
    def _build_mapping(headers: list[str], custom_mapping: dict[str, str] | None) -> dict[str, str]:
        mapping: dict[str, str] = {}
        custom_lower = {k.strip().lower(): v.strip() for k, v in (custom_mapping or {}).items() if k and v}
        for h in headers:
            hl = h.strip().lower()
            if hl in custom_lower:
                mapping[h] = custom_lower[hl]
            elif hl in COLUMN_ALIASES:
                mapping[h] = COLUMN_ALIASES[hl]
        return mapping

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
        fmt = _detect_format(filename, file_format)
        if fmt == "csv":
            headers, raw_rows = _extract_raw_rows_csv(payload)
        elif fmt == "xlsx":
            headers, raw_rows = _extract_raw_rows_xlsx(payload)
        else:
            headers, raw_rows = _extract_raw_rows_xmind(payload)

        applied = ImportExportService._build_mapping(headers, field_mapping)
        if fmt != "xmind" and "title" not in applied.values():
            raise AppError(400, "MISSING_TITLE_COLUMN", "导入文件缺少标题列（title / name / 标题），请检查表头或字段映射")

        # 预加载当前项目已有用例用于重复识别（按标题和 external_id）
        existing_cases = db.scalars(
            select(TestCase).where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
        ).all()
        by_title = {c.title.strip().lower(): c.id for c in existing_cases}
        by_ext = {c.external_id.strip().lower(): c.id for c in existing_cases if c.external_id}
        seen_in_file: set[str] = set()

        items: list[ImportRowPreview] = []
        valid_rows = 0
        invalid_rows = 0
        duplicate_rows = 0

        for row_num, raw in raw_rows:
            norm: dict[str, str] = {}
            for src_col, target_field in applied.items():
                if target_field not in norm:
                    norm[target_field] = raw.get(src_col, "").strip()

            title = norm.get("title", "").strip()
            raw_type = norm.get("case_type", "").strip().lower() or "manual"
            raw_priority = norm.get("priority", "").strip().upper() or "P2"
            category = norm.get("category", "").strip() or "functional"
            suite_path = norm.get("suite_path", "").strip()
            preconditions = norm.get("preconditions", "").strip()
            expected_result = norm.get("expected_result", "").strip()
            steps = _parse_steps(norm.get("steps", ""), expected_result)
            tags = _parse_tags(norm.get("tags", ""))
            external_id = norm.get("external_id", "").strip() or None

            errors: list[str] = []
            if not title:
                errors.append("用例标题不能为空")
            elif len(title) > MAX_TITLE_LENGTH:
                errors.append(f"用例标题长度不能超过 {MAX_TITLE_LENGTH} 字符")
            if raw_type not in VALID_CASE_TYPES:
                errors.append(f"不支持的用例类型：{raw_type}（允许值：{', '.join(sorted(VALID_CASE_TYPES))}）")
            if raw_priority not in VALID_PRIORITIES:
                errors.append(f"不支持的优先级：{raw_priority}（允许值：P0/P1/P2/P3）")

            dup_case_id: int | None = None
            dup_reason = ""
            if external_id and external_id.lower() in by_ext:
                dup_case_id = by_ext[external_id.lower()]
                dup_reason = f"与项目既有外部编号 {external_id} 重复"
            elif title and title.lower() in by_title:
                dup_case_id = by_title[title.lower()]
                dup_reason = "与项目既有同名用例重复"
            elif title and title.lower() in seen_in_file:
                dup_reason = "导入文件内部存在重复标题"

            if title:
                seen_in_file.add(title.lower())

            is_valid = len(errors) == 0
            if is_valid:
                valid_rows += 1
            else:
                invalid_rows += 1
            if dup_case_id is not None or dup_reason:
                duplicate_rows += 1

            items.append(
                ImportRowPreview(
                    row=row_num,
                    suite_path=suite_path,
                    title=title,
                    case_type=raw_type if raw_type in VALID_CASE_TYPES else "manual",
                    priority=raw_priority if raw_priority in VALID_PRIORITIES else "P2",
                    category=category,
                    preconditions=preconditions,
                    steps=steps,
                    expected_result=expected_result,
                    tags=tags,
                    external_id=external_id,
                    valid=is_valid,
                    errors=errors,
                    duplicate_case_id=dup_case_id,
                    duplicate_reason=dup_reason,
                )
            )

        return ImportPreviewOut(
            file_format=fmt,  # type: ignore[arg-type]
            detected_headers=headers,
            applied_mapping=applied,
            total_rows=len(items),
            valid_rows=valid_rows,
            invalid_rows=invalid_rows,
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
        return ImportExportService._parse_and_validate(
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

        preview = ImportExportService._parse_and_validate(
            db,
            project_id,
            filename=filename,
            payload=payload,
            file_format=file_format,
            field_mapping=field_mapping,
        )
        if not partial_success and preview.invalid_rows > 0:
            raise AppError(
                400,
                "IMPORT_VALIDATION_FAILED",
                f"导入校验失败：存在 {preview.invalid_rows} 行非法数据，已按非部分成功策略中止导入",
            )

        resolver = _SuiteResolver(db, project_id)
        created = 0
        updated = 0
        skipped = 0
        errors: list[dict[str, Any]] = []
        created_ids: list[int] = []

        for item in preview.items:
            if not item.valid:
                errors.append({"row": item.row, "title": item.title, "errors": item.errors})
                continue

            if item.duplicate_case_id is not None or item.duplicate_reason:
                if duplicate_strategy == "skip":
                    skipped += 1
                    continue
                if duplicate_strategy == "overwrite" and item.duplicate_case_id is not None:
                    existing = db.scalar(
                        select(TestCase).where(
                            TestCase.id == item.duplicate_case_id,
                            TestCase.project_id == project_id,
                            TestCase.deleted_at.is_(None),
                        )
                    )
                    if existing is not None:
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
                                changed_by=auth.user_id,
                                change_note=f"从 {preview.file_format} 导入覆盖更新",
                            )
                        )
                        updated += 1
                        continue

            suite = resolver.resolve(item.suite_path)
            case = TestCase(
                project_id=project_id,
                suite_id=suite.id if suite else default_suite_id,
                external_id=item.external_id,
                title=item.title,
                category=item.category,
                case_type=item.case_type,
                priority=item.priority,
                preconditions=item.preconditions,
                steps=item.steps,
                expected_result=item.expected_result,
                tags=item.tags,
                created_by=auth.user_id,
            )
            db.add(case)
            db.flush()
            db.add(
                TestCaseRevision(
                    case_id=case.id,
                    version=1,
                    snapshot=build_case_snapshot(case),
                    changed_by=auth.user_id,
                    change_note=f"从 {preview.file_format} 导入创建",
                )
            )
            created += 1
            created_ids.append(case.id)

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
            file_format=preview.file_format,
            total_rows=preview.total_rows,
            created=created,
            updated=updated,
            skipped=skipped,
            suites_created=resolver.suites_created,
            failed=len(errors),
            partial_success=partial_success,
            created_case_ids=created_ids,
            errors=errors,
        )

    @staticmethod
    def _suite_path_map(db: Session, project_id: int) -> dict[int, str]:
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

    @staticmethod
    def export_cases(
        db: Session, auth: AuthContext, project_id: int, *, file_format: str = "xlsx"
    ) -> tuple[bytes, str, str]:
        """导出测试用例为 Excel (.xlsx)、CSV (.csv) 或 XMind (.xmind)。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        fmt = file_format.lower()
        cases = db.scalars(
            select(TestCase)
            .where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
            .order_by(TestCase.id.asc())
        ).all()
        suite_paths = ImportExportService._suite_path_map(db, project_id)

        headers = ["ID", "套件", "标题", "类型", "分类", "优先级", "前置条件", "步骤", "预期结果", "标签", "外部编号", "评审状态"]
        rows = [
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

        if fmt == "xlsx":
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "TestCases"
            ws.append(headers)
            for r in rows:
                ws.append(r)
            buf = io.BytesIO()
            wb.save(buf)
            return (
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                f"project_{project_id}_cases.xlsx",
            )

        if fmt == "csv":
            sio = io.StringIO()
            writer = csv.writer(sio)
            writer.writerow(headers)
            writer.writerows(rows)
            return sio.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8", f"project_{project_id}_cases.csv"

        if fmt == "xmind":
            grouped: dict[str, list[TestCase]] = {}
            for c in cases:
                spath = suite_paths.get(c.suite_id, DEFAULT_SUITE_NAME) if c.suite_id else DEFAULT_SUITE_NAME
                grouped.setdefault(spath, []).append(c)

            suite_nodes: list[dict[str, Any]] = []
            for spath, scases in grouped.items():
                case_nodes = []
                for c in scases:
                    children = []
                    if c.preconditions:
                        children.append({"id": f"pre-{c.id}", "title": f"前置：{c.preconditions}"})
                    for idx, st in enumerate(c.steps or [], start=1):
                        if isinstance(st, dict) and st.get("action"):
                            children.append({"id": f"st-{c.id}-{idx}", "title": f"步骤：{st['action']}"})
                    if c.expected_result:
                        children.append({"id": f"exp-{c.id}", "title": f"预期：{c.expected_result}"})
                    node: dict[str, Any] = {
                        "id": f"case-{c.id}",
                        "title": c.title,
                        "labels": c.tags or [],
                        "markers": [{"markerId": f"priority-{ {'P0':1,'P1':2,'P2':3,'P3':4}.get(c.priority, 3) }"}],
                    }
                    if children:
                        node["children"] = {"attached": children}
                    case_nodes.append(node)
                suite_nodes.append(
                    {
                        "id": f"suite-{abs(hash(spath))}",
                        "title": spath,
                        "children": {"attached": case_nodes},
                    }
                )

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

        raise AppError(400, "UNSUPPORTED_EXPORT_FORMAT", "导出格式仅支持 xlsx、csv 或 xmind")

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
