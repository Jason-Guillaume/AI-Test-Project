"""完整逻辑资源范围清单（SelectionManifest）与 Prompt 组装预算解耦模块。

核心不变量：
- 逻辑选择清单（Manifest）保存全部已授权合法资产的安全引用与精简元数据，绝不静默丢弃或复制完整契约/密钥；
- 请求匹配总量超过显式硬上限（HARD_MAX_SELECTION_ITEMS）时抛出 422 显式拒绝，禁止静默切片；
- Prompt 内联窗口组装与完整逻辑清单完全解耦：超出单轮 Prompt 预算的资产保留在 Manifest 中并标注 requires_partitioning=True；
- 在选定、执行与分页明细读取三阶段均强制执行服务端权限与版本一致性复核。
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext, resolve_project_context
from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.context_scope_resolver import compute_selection_digest

MANIFEST_SCHEMA_VERSION = "e1.v1"
HARD_MAX_SELECTION_ITEMS = 5000
DEFAULT_PROMPT_TOKEN_BUDGET = 12000

# 仅允许进入 Manifest 的精简安全索引字段（严禁复制 headers/cookies/auth_config/body_content/response_schema/steps 等）
_SAFE_MANIFEST_EXTRA_KEYS = (
    "method",
    "path",
    "case_type",
    "priority",
    "review_status",
    "code",
    "category",
    "severity",
    "status",
    "defect_key",
    "report_type",
    "rel_path",
    "api_definition_id",
    "requirement_id",
)


def extract_folder_id(item: dict[str, Any]) -> int | None:
    """提取资产所属目录/套件 ID（供确定性分片按目录聚合）。"""
    for key in ("folder_id", "collection_id", "suite_id", "local_project_id"):
        val = item.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    return None


def estimate_item_detail_tokens(item: dict[str, Any]) -> int:
    """估算单条资产展开详情后的合理 Token 预算占用（含安全下界）。"""
    base_by_type = {
        "api_definition": 320,
        "test_case": 220,
        "requirement": 260,
        "test_point": 140,
        "scenario": 360,
        "script": 400,
        "knowledge_document": 380,
        "knowledge_section": 300,
        "report": 280,
    }
    rt = str(item.get("resource_type") or "")
    base = base_by_type.get(rt, 180)
    title_tok = estimate_tokens_marked(str(item.get("title") or "")[:160])
    extra = 0
    if item.get("path"):
        extra += estimate_tokens_marked(str(item["path"])[:200])
    return max(64, base + title_tok + extra)


def to_safe_manifest_entry(item: dict[str, Any]) -> dict[str, Any]:
    """将已鉴权资产裁剪为仅含安全引用与精简索引元数据的 Manifest 条目（零完整契约/密钥复制）。"""
    folder_id = extract_folder_id(item)
    entry: dict[str, Any] = {
        "resource_type": str(item.get("resource_type") or ""),
        "id": int(item.get("id") or 0),
        "title": str(item.get("title") or "")[:160],
        "version": item.get("version"),
        "folder_id": folder_id,
        "estimated_budget": estimate_item_detail_tokens(item),
    }
    for key in _SAFE_MANIFEST_EXTRA_KEYS:
        val = item.get(key)
        if val is not None and val != "":
            entry[key] = str(val)[:200] if isinstance(val, str) else val
    return redact_sensitive_data(entry)


def canonical_sort_key(item: dict[str, Any]) -> tuple[str, int, int]:
    """确定性排序键：(resource_type, folder_id or 0, id)。"""
    folder_id = extract_folder_id(item)
    return (
        str(item.get("resource_type") or ""),
        folder_id if folder_id is not None else 0,
        int(item.get("id") or 0),
    )


def enforce_selection_hard_limit(matched_count: int, *, hard_limit: int = HARD_MAX_SELECTION_ITEMS) -> None:
    """显式上界拒绝校验：匹配数超过硬上限时直接抛出 422，绝不静默截断。"""
    limit = max(1, int(hard_limit))
    if matched_count > limit:
        raise AppError(
            422,
            "CONTEXT_SCOPE_LIMIT_EXCEEDED",
            f"当前选择共匹配 {matched_count} 项资产，超出单次显式上限（{limit} 项）；请缩小目录范围或增加筛选条件后重试。",
            details={"matched_count": matched_count, "hard_limit": limit},
        )


def compute_manifest_fingerprint(
    *,
    project_id: int,
    typed_resource_ids: dict[str, list[int]],
    directory_scopes: list[dict[str, Any]],
    exclusions: dict[str, Any],
    selection_digest: str,
) -> str:
    """计算包含项目、类型化 ID、目录范围、排除项与选区摘要的确定性 SHA-256 指纹。"""
    payload = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "project_id": project_id,
        "typed_resource_ids": {k: sorted(v) for k, v in sorted(typed_resource_ids.items())},
        "directory_scopes": directory_scopes,
        "exclusions": exclusions,
        "selection_digest": selection_digest,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:32]


def _build_exclusions_payload(
    exclusions: set[tuple[str, int]], scope_summary: list[dict[str, Any]]
) -> dict[str, Any]:
    by_type: dict[str, list[int]] = {}
    for rt, rid in sorted(exclusions):
        by_type.setdefault(rt, []).append(int(rid))
    excluded_folders: dict[str, list[int]] = {}
    for sc in scope_summary:
        f_ids = sc.get("excluded_folder_ids") or []
        if not f_ids:
            continue
        ftype = "test_suite" if sc.get("resource_type") == "test_case" else "api_collection"
        merged = sorted(set(excluded_folders.get(ftype, [])) | {int(x) for x in f_ids})
        excluded_folders[ftype] = merged
    return {
        "resource_ids": by_type,
        "folder_ids": excluded_folders,
        "total_excluded_resources": sum(len(v) for v in by_type.values()),
        "total_excluded_folders": sum(len(v) for v in excluded_folders.values()),
    }


def _count_reasons(records: list[dict[str, Any]], default_reason: str) -> dict[str, int]:
    counter = Counter(str(r.get("reason") or default_reason) for r in records)
    return dict(sorted(counter.items()))


def build_selection_manifest(
    *,
    project_id: int,
    all_matched: list[dict[str, Any]],
    rejected_ids: list[dict[str, Any]],
    stale_details: list[dict[str, Any]],
    exclusions: set[tuple[str, int]],
    scope_summary: list[dict[str, Any]],
    inlined_count: int,
    deferred_count: int,
    hard_limit: int = HARD_MAX_SELECTION_ITEMS,
) -> dict[str, Any]:
    """构建完整逻辑选择清单（Manifest），保留全部合法资产精简安全引用与精确审计统计。"""
    ordered = sorted(all_matched, key=canonical_sort_key)
    entries = [to_safe_manifest_entry(it) for it in ordered]
    typed_ids: dict[str, list[int]] = {}
    by_type: dict[str, int] = {}
    revisions: dict[str, Any] = {}
    for entry in entries:
        rt = entry["resource_type"]
        rid = entry["id"]
        typed_ids.setdefault(rt, []).append(rid)
        by_type[rt] = by_type.get(rt, 0) + 1
        revisions[f"{rt}:{rid}"] = entry.get("version")

    selection_digest = compute_selection_digest(ordered)
    exclusions_payload = _build_exclusions_payload(exclusions, scope_summary)
    fingerprint = compute_manifest_fingerprint(
        project_id=project_id,
        typed_resource_ids=typed_ids,
        directory_scopes=scope_summary,
        exclusions=exclusions_payload,
        selection_digest=selection_digest,
    )
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "project_id": project_id,
        "selection_digest": selection_digest,
        "fingerprint": fingerprint,
        "hard_limit": hard_limit,
        "typed_resource_ids": typed_ids,
        "directory_scopes": scope_summary,
        "exclusions": exclusions_payload,
        "revisions": revisions,
        "entries": entries,
        "by_resource_type": by_type,
        "counts": {
            "matched": len(entries),
            "inlined": inlined_count,
            "deferred": deferred_count,
            "rejected": len(rejected_ids),
            "stale": len(stale_details),
            "excluded": exclusions_payload["total_excluded_resources"],
            "excluded_folders": exclusions_payload["total_excluded_folders"],
        },
        "rejected_reasons": _count_reasons(rejected_ids, "cross_project_or_not_found"),
        "stale_reasons": _count_reasons(stale_details, "revision_mismatch"),
        "requires_partitioning": deferred_count > 0,
    }


def assemble_prompt_window(
    all_matched: list[dict[str, Any]],
    *,
    item_budget: int,
    token_budget: int | None = None,
) -> tuple[list[dict[str, Any]], int, bool, int]:
    """将完整逻辑清单与单轮 Prompt 预算解耦：按条目上限与可选 Token 预算挑选内联明细，绝不删除逻辑清单。

    返回 (inlined_items, deferred_count, requires_partitioning, estimated_inlined_tokens)。
    """
    max_items = max(1, int(item_budget))
    inlined: list[dict[str, Any]] = []
    used_tokens = 0
    for item in all_matched:
        if len(inlined) >= max_items:
            break
        item_tok = estimate_item_detail_tokens(item)
        if token_budget is not None and inlined and used_tokens + item_tok > token_budget:
            break
        inlined.append(item)
        used_tokens += item_tok
    deferred_count = max(0, len(all_matched) - len(inlined))
    return inlined, deferred_count, deferred_count > 0, used_tokens


def verify_manifest_access_and_versions(
    db: Session,
    auth: AuthContext,
    project_id: int,
    entries: list[dict[str, Any]],
    query_group: Callable[[Session, int, str, list[int]], tuple[list[dict[str, Any]], list[dict[str, Any]]]],
    *,
    min_role: str = "viewer",
    expected_revisions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在执行或明细读取阶段再次校验项目权限与服务端实时版本，识别失效/删除/漂移资产。"""
    resolve_project_context(db, auth, project_id, min_role=min_role)
    grouped: dict[str, list[int]] = {}
    recorded_ver: dict[tuple[str, int], Any] = {}
    for entry in entries:
        rt = str(entry.get("resource_type") or "").strip()
        rid = entry.get("id")
        if not rt or not isinstance(rid, int) or isinstance(rid, bool):
            continue
        grouped.setdefault(rt, []).append(rid)
        key_str = f"{rt}:{rid}"
        if expected_revisions is not None and key_str in expected_revisions:
            recorded_ver[(rt, rid)] = expected_revisions[key_str]
        elif entry.get("version") is not None:
            recorded_ver[(rt, rid)] = entry.get("version")

    valid_items: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    for rt, raw_ids in grouped.items():
        found, rej = query_group(db, project_id, rt, list(dict.fromkeys(raw_ids)))
        rejected.extend(rej)
        for item in found:
            key = (rt, int(item["id"]))
            exp = recorded_ver.get(key)
            if exp is not None and str(item.get("version")) != str(exp):
                stale.append({
                    "resource_type": rt,
                    "id": item["id"],
                    "reason": "revision_mismatch",
                    "client_revision": exp,
                    "server_revision": item.get("version"),
                })
            else:
                valid_items.append(item)

    return {
        "valid_items": redact_sensitive_data(valid_items),
        "rejected": rejected,
        "stale": stale,
        "is_fresh": len(rejected) == 0 and len(stale) == 0,
    }


def read_manifest_details_paged(
    db: Session,
    auth: AuthContext,
    project_id: int,
    entries: list[dict[str, Any]],
    query_group: Callable[[Session, int, str, list[int]], tuple[list[dict[str, Any]], list[dict[str, Any]]]],
    *,
    page: int = 1,
    page_size: int = 50,
    resource_type: str | None = None,
    expected_revisions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """分页读取 Manifest 资产详情（强制复核权限、项目归属与版本一致性，返回脱敏明细）。"""
    resolve_project_context(db, auth, project_id, min_role="viewer")
    filtered = [
        e for e in entries
        if not resource_type or str(e.get("resource_type") or "") == resource_type
    ]
    safe_page = max(1, int(page))
    safe_size = min(max(1, int(page_size)), 100)
    total = len(filtered)
    start = (safe_page - 1) * safe_size
    page_entries = filtered[start : start + safe_size]

    verified = verify_manifest_access_and_versions(
        db, auth, project_id, page_entries, query_group,
        min_role="viewer", expected_revisions=expected_revisions,
    )
    return {
        "project_id": project_id,
        "page": safe_page,
        "page_size": safe_size,
        "total": total,
        "items": verified["valid_items"],
        "rejected": verified["rejected"],
        "stale": verified["stale"],
        "is_fresh": verified["is_fresh"],
    }
