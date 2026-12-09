"""测试用例导入与批量匹配预览的服务端 HMAC 摘要签发、TTL 校验及预览组装模块。"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import AppError
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.cases import ImportPreviewOut, ImportRowPreview, ImportSheetPreviewOut
from app.modules.test_management.services.api_case_matcher import ApiDefinitionMatcher
from app.modules.test_management.services.import_parser_service import ImportSource
from app.modules.test_management.services.import_validation_helpers import (
    build_lossy_warning,
    build_preview_item,
    load_association_maps,
)
from app.modules.test_management.services.xlsx_sheet_reader import SheetData

PREVIEW_DIGEST_TTL_SECONDS = 900
_MAX_PREVIEW_TOKENS = 4096
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_LOCK = threading.RLock()


@dataclass
class IssuedPreviewToken:
    """服务端签发的预览快照绑定记录（含操作者、项目、状态哈希、TTL 与幂等结果）。"""

    digest: str
    purpose: str
    project_id: int
    actor_user_id: int
    state_hash: str
    nonce: str
    issued_at: float
    expires_at: float
    selection_locked: bool = False
    locked_selection_hash: str = ""
    applied_selection_hash: str | None = None
    applied_case_state: dict[int, tuple[int, int | None, str]] | None = None
    applied_response: dict[str, Any] | None = None


_PREVIEW_TOKEN_STORE: OrderedDict[str, IssuedPreviewToken] = OrderedDict()


def _sign_preview_envelope(
    purpose: str, project_id: int, actor_user_id: int, state_hash: str, nonce: str, issued_at: int, expires_at: int
) -> str:
    payload = json.dumps(
        {"p": purpose, "pid": int(project_id), "uid": int(actor_user_id), "sh": state_hash, "n": nonce, "iat": issued_at, "exp": expires_at},
        sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    key = (settings.SECRET_KEY or "dev-preview-fallback-key").encode("utf-8")
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


def _prune_expired_tokens(now: float) -> None:
    for k in [k for k, rec in _PREVIEW_TOKEN_STORE.items() if now > rec.expires_at]:
        _PREVIEW_TOKEN_STORE.pop(k, None)
    while len(_PREVIEW_TOKEN_STORE) >= _MAX_PREVIEW_TOKENS:
        _PREVIEW_TOKEN_STORE.popitem(last=False)


def issue_preview_digest(
    *, purpose: str, project_id: int, actor_user_id: int, state_hash: str,
    ttl_seconds: int | None = None, selection_locked: bool = False, locked_selection_hash: str = "",
) -> tuple[str, str]:
    """签发绑定项目、操作者、状态哈希与 TTL 的服务端 HMAC 预览摘要（64 位十六进制）。"""
    now = time.time()
    ttl = max(1, int(ttl_seconds if ttl_seconds is not None else PREVIEW_DIGEST_TTL_SECONDS))
    issued_int, expires_at = int(now), now + ttl
    nonce = secrets.token_hex(16)
    digest = _sign_preview_envelope(purpose, project_id, actor_user_id, state_hash, nonce, issued_int, int(expires_at))
    record = IssuedPreviewToken(
        digest=digest, purpose=purpose, project_id=project_id, actor_user_id=actor_user_id,
        state_hash=state_hash, nonce=nonce, issued_at=float(issued_int), expires_at=expires_at,
        selection_locked=selection_locked, locked_selection_hash=locked_selection_hash,
    )
    with _TOKEN_LOCK:
        _prune_expired_tokens(now)
        _PREVIEW_TOKEN_STORE[digest] = record
    return digest, datetime.fromtimestamp(expires_at, tz=UTC).isoformat()


def validate_issued_preview_digest(
    raw_digest: str | None, *, purpose: str, project_id: int, actor_user_id: int,
    required_code: str, invalid_code: str, expired_code: str, mismatch_code: str, label: str,
) -> IssuedPreviewToken:
    """强制校验服务端签发的 preview_digest（严禁空值放行、防伪造、防跨项目/跨用户与超时重放）。"""
    if raw_digest is None or not str(raw_digest).strip():
        raise AppError(400, required_code, f"必须先执行预览并携带服务端签发的 preview_digest 后才能确认{label}")
    cleaned = str(raw_digest).strip().lower()
    if not _HEX64_RE.match(cleaned):
        raise AppError(422, invalid_code, f"{label}预览摘要格式无效，请重新预览")

    now = time.time()
    with _TOKEN_LOCK:
        rec = _PREVIEW_TOKEN_STORE.get(cleaned)
        if rec is None:
            raise AppError(409, invalid_code, f"{label}预览摘要无效或未经服务端签发，请重新预览")
        expected_sig = _sign_preview_envelope(
            rec.purpose, rec.project_id, rec.actor_user_id, rec.state_hash, rec.nonce, int(rec.issued_at), int(rec.expires_at)
        )
        if not hmac.compare_digest(expected_sig, cleaned):
            _PREVIEW_TOKEN_STORE.pop(cleaned, None)
            raise AppError(409, invalid_code, f"{label}预览摘要签名校验失败，请重新预览")
        if rec.purpose != purpose or rec.project_id != project_id or rec.actor_user_id != actor_user_id:
            raise AppError(409, mismatch_code, f"{label}预览摘要与当前项目或操作者不匹配，请重新预览")
        if now > rec.expires_at:
            _PREVIEW_TOKEN_STORE.pop(cleaned, None)
            raise AppError(409, expired_code, f"{label}预览快照已过期，请重新预览后再确认")
        return rec


def record_preview_token_applied(
    digest: str, *, selection_hash: str, case_state: dict[int, tuple[int, int | None, str]], response_data: dict[str, Any]
) -> None:
    """记录首次成功确认后的终态快照，支持同摘要同参数在无外部漂移下的确定性幂等重试。"""
    with _TOKEN_LOCK:
        rec = _PREVIEW_TOKEN_STORE.get(digest)
        if rec is not None:
            rec.applied_selection_hash = selection_hash
            rec.applied_case_state = dict(case_state)
            rec.applied_response = dict(response_data)


def compute_import_preview_digest(
    *, project_id: int, actor_user_id: int = 0, payload: bytes, file_format: str,
    selected_sheets: Sequence[str], sheet_header_rows: Mapping[str, int],
    sheet_mappings: Mapping[str, Mapping[str, str]], use_sheet_as_suite: bool,
    default_case_type: str, auto_bind_api: bool, duplicate_strategy: str,
    existing_case_versions: Sequence[tuple[int, int]] = (), resolved_api_versions: Sequence[tuple[int, int]] = (),
) -> str:
    """生成锁定文件内容、操作者、逐表表头行/映射、策略及目标用例/接口版本的规范化状态哈希。"""
    canonical: dict[str, Any] = {
        "project_id": project_id, "actor_user_id": int(actor_user_id),
        "file_sha256": hashlib.sha256(payload).hexdigest(), "file_format": file_format,
        "selected_sheets": list(selected_sheets),
        "sheet_header_rows": {k: int(sheet_header_rows[k]) for k in sorted(sheet_header_rows)},
        "sheet_mappings": {s: {c: str(v) for c, v in sorted(m.items())} for s, m in sorted(sheet_mappings.items())},
        "use_sheet_as_suite": bool(use_sheet_as_suite), "default_case_type": str(default_case_type),
        "auto_bind_api": bool(auto_bind_api), "duplicate_strategy": str(duplicate_strategy),
        "existing_case_versions": [[int(cid), int(ver)] for cid, ver in sorted(existing_case_versions)],
        "resolved_api_versions": [[int(aid), int(ver)] for aid, ver in sorted(resolved_api_versions)],
    }
    return hashlib.sha256(json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def verify_import_preview_digest(
    expected_digest: str | None, actual_state_hash: str, *, project_id: int | None = None, actor_user_id: int | None = None
) -> IssuedPreviewToken | None:
    """确认阶段强制校验服务端签发的导入预览摘要，缺失/空/失效/过期/漂移一律拒绝。"""
    if project_id is not None and actor_user_id is not None:
        rec = validate_issued_preview_digest(
            expected_digest, purpose="case_import", project_id=project_id, actor_user_id=actor_user_id,
            required_code="IMPORT_PREVIEW_DIGEST_REQUIRED", invalid_code="IMPORT_PREVIEW_DIGEST_INVALID",
            expired_code="IMPORT_PREVIEW_DIGEST_EXPIRED", mismatch_code="IMPORT_PREVIEW_DIGEST_MISMATCH", label="导入",
        )
        if not hmac.compare_digest(rec.state_hash, actual_state_hash):
            raise AppError(409, "IMPORT_PREVIEW_DIGEST_MISMATCH", "导入预览快照已失效（文件、映射、策略或目标用例/接口已变更），请重新预览后再确认导入")
        return rec
    if expected_digest is None or not expected_digest.strip():
        raise AppError(400, "IMPORT_PREVIEW_DIGEST_REQUIRED", "必须先执行导入预览并携带 preview_digest 后才能确认导入")
    if not hmac.compare_digest(expected_digest.strip().lower(), actual_state_hash.lower()):
        raise AppError(409, "IMPORT_PREVIEW_DIGEST_MISMATCH", "导入预览快照已失效（文件、所选工作表、逐表映射或重复策略已变更），请重新预览后再确认导入")
    return None


def build_sheet_preview_summaries(
    sheets: Sequence[SheetData], sheet_mappings: Mapping[str, dict[str, str]], items: Sequence[ImportRowPreview], *, file_format: str
) -> tuple[list[ImportSheetPreviewOut], list[str], dict[str, str]]:
    """汇总各工作表的表头、示例值、映射、缺必填列与行数统计。"""
    items_by_sheet: dict[str, list[ImportRowPreview]] = {}
    for item in items:
        items_by_sheet.setdefault(item.sheet_name, []).append(item)
    summaries: list[ImportSheetPreviewOut] = []
    merged_mapping: dict[str, str] = {}
    sheets_missing_title: list[str] = []
    for sheet in sheets:
        applied = sheet_mappings.get(sheet.sheet_name, {})
        for col, target in applied.items():
            merged_mapping.setdefault(col, target)
        missing = [] if file_format == "xmind" or "title" in applied.values() else ["title"]
        if missing:
            sheets_missing_title.append(sheet.sheet_name)
        sheet_items = items_by_sheet.get(sheet.sheet_name, [])
        valid_count = sum(1 for it in sheet_items if it.valid)
        dup_count = sum(1 for it in sheet_items if it.duplicate_case_id is not None or it.duplicate_reason)
        summaries.append(
            ImportSheetPreviewOut(
                sheet_name=sheet.sheet_name, header_row=sheet.header_row,
                headers=list(sheet.headers), sample_values=dict(sheet.sample_values),
                applied_mapping=dict(applied), missing_required_fields=missing,
                total_rows=len(sheet_items), valid_rows=valid_count,
                invalid_rows=len(sheet_items) - valid_count, duplicate_rows=dup_count,
            )
        )
    top_missing = ["title"] if sheets and len(sheets_missing_title) == len(sheets) else (
        ["title"] if sheets_missing_title and not items else []
    )
    return summaries, top_missing, merged_mapping


def build_import_preview_items(
    db: Session, project_id: int, source: ImportSource, sheet_mappings: Mapping[str, dict[str, str]], *,
    file_format: str, use_sheet_as_suite: bool, default_case_type: str = "manual",
    auto_bind_api: bool = False, lock_for_update: bool = False,
) -> tuple[list[ImportRowPreview], list[tuple[int, int]], list[tuple[int, int]]]:
    """按逐表映射校验解析；确认阶段可对既有活跃用例加行锁，并返回目标用例与接口版本快照。"""
    case_stmt = (
        select(TestCase.id, TestCase.title, TestCase.external_id, TestCase.version)
        .where(TestCase.project_id == project_id, TestCase.deleted_at.is_(None))
        .order_by(TestCase.id.asc())
    )
    existing_rows = db.execute(case_stmt.with_for_update() if lock_for_update else case_stmt).all()
    by_title = {title.strip().lower(): cid for cid, title, _, _ in existing_rows}
    by_ext = {ext.strip().lower(): cid for cid, _, ext, _ in existing_rows if ext}
    ver_by_id = {int(cid): int(ver or 1) for cid, _, _, ver in existing_rows}
    req_by_key, ambiguous_req_keys, points_by_req_title, points_by_title = load_association_maps(db, project_id)
    needs_api_matcher = auto_bind_api or any("api_path" in m.values() for m in sheet_mappings.values())
    api_matcher = ApiDefinitionMatcher.from_db(db, project_id) if needs_api_matcher else None
    seen_in_file: set[str] = set()
    seen_ext_in_file: set[str] = set()
    suite_by_sheet = use_sheet_as_suite and len(source.selected_sheets) > 1

    items: list[ImportRowPreview] = []
    for sheet in source.sheets:
        applied = sheet_mappings.get(sheet.sheet_name, {})
        missing_sheet_title = file_format != "xmind" and "title" not in applied.values()
        for row_num, raw in sheet.rows:
            if missing_sheet_title:
                items.append(ImportRowPreview(row=row_num, sheet_name=sheet.sheet_name, valid=False, errors=[f"工作表「{sheet.sheet_name or '默认'}」缺少标题列映射（title / 标题）"]))
                continue
            items.append(
                build_preview_item(
                    row_num, raw, applied, by_title=by_title, by_ext=by_ext,
                    seen_in_file=seen_in_file, seen_ext_in_file=seen_ext_in_file,
                    native_steps_by_key=source.native_steps, req_by_key=req_by_key,
                    ambiguous_req_keys=ambiguous_req_keys, points_by_req_title=points_by_req_title,
                    points_by_title=points_by_title, sheet_name=sheet.sheet_name,
                    suite_prefix=sheet.sheet_name if suite_by_sheet else "",
                    default_case_type=default_case_type, api_matcher=api_matcher, auto_bind_api=auto_bind_api,
                )
            )
    matched_case_ids = {it.duplicate_case_id for it in items if it.duplicate_case_id is not None}
    case_versions = [(cid, ver_by_id[cid]) for cid in sorted(matched_case_ids) if cid in ver_by_id]
    api_versions: list[tuple[int, int]] = []
    if api_matcher is not None:
        matched_api_ids = {it.mapped_api_definition_id for it in items if it.mapped_api_definition_id is not None}
        api_versions = [(aid, ref.version) for aid in sorted(matched_api_ids) if (ref := api_matcher.get_ref(aid)) is not None]
    return items, case_versions, api_versions


def assemble_import_preview_out(
    *, project_id: int, actor_user_id: int = 0, payload: bytes, file_format: str, source: ImportSource,
    sheet_mappings: Mapping[str, dict[str, str]], items: list[ImportRowPreview], use_sheet_as_suite: bool,
    default_case_type: str, auto_bind_api: bool, duplicate_strategy: str,
    existing_case_versions: Sequence[tuple[int, int]] = (), resolved_api_versions: Sequence[tuple[int, int]] = (),
    issue_token: bool = True,
) -> ImportPreviewOut:
    """组装完整导入预览响应（含逐表汇总、服务端签发 HMAC 摘要与 TTL）。"""
    sheet_previews, top_missing, merged_mapping = build_sheet_preview_summaries(source.sheets, sheet_mappings, items, file_format=file_format)
    state_hash = compute_import_preview_digest(
        project_id=project_id, actor_user_id=actor_user_id, payload=payload, file_format=file_format,
        selected_sheets=source.selected_sheets, sheet_header_rows={s.sheet_name: s.header_row for s in source.sheets},
        sheet_mappings=sheet_mappings, use_sheet_as_suite=use_sheet_as_suite, default_case_type=default_case_type,
        auto_bind_api=auto_bind_api, duplicate_strategy=duplicate_strategy,
        existing_case_versions=existing_case_versions, resolved_api_versions=resolved_api_versions,
    )
    digest, expires_at = (
        issue_preview_digest(purpose="case_import", project_id=project_id, actor_user_id=actor_user_id, state_hash=state_hash)
        if issue_token and actor_user_id > 0
        else (state_hash, None)
    )
    valid_rows = sum(1 for item in items if item.valid)
    duplicate_rows = sum(1 for item in items if item.duplicate_case_id is not None or item.duplicate_reason)
    unresolved_api_links = sum(1 for item in items if item.api_link_unresolved)
    selected_sheet = source.selected_sheets[0] if source.selected_sheets else None
    return ImportPreviewOut(
        file_format=file_format, available_sheets=source.available_sheets, selected_sheet=selected_sheet,  # type: ignore[arg-type]
        selected_sheets=source.selected_sheets, header_row=source.header_row, sheet_previews=sheet_previews,
        is_native_format=source.is_native,
        lossy_warning=build_lossy_warning(file_format, is_native=source.is_native, selected_sheet="、".join(source.selected_sheets) or None),
        detected_headers=source.headers, sample_values=source.sample_values, applied_mapping=merged_mapping,
        missing_required_fields=top_missing, preview_digest=digest, preview_expires_at=expires_at,
        duplicate_strategy=duplicate_strategy, unresolved_api_links=unresolved_api_links,
        total_rows=len(items), valid_rows=valid_rows, invalid_rows=len(items) - valid_rows,
        duplicate_rows=duplicate_rows, items=items,
    )
