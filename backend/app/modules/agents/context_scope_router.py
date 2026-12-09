"""完整资源范围解析预览、分页详情读取与分片编排重试独立路由（供主控挂载至 superagent_router）。

职责边界：
- POST /projects/{project_id}/superagent/context/preview：服务端真实范围计数、排除/拒绝/过期原因与分片预估；
- POST /projects/{project_id}/superagent/context/details：按页鉴权读取清单资产详情并复核版本；
- GET  /projects/{project_id}/superagent/tasks/{task_id}/partitions：查询分片执行状态、逐资产账本与合并覆盖率；
- POST /projects/{project_id}/superagent/tasks/{task_id}/partitions/retry-failed：仅重试失败分片且保留成功产物。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.agents.context_manifest import HARD_MAX_SELECTION_ITEMS
from app.modules.agents.context_partitioner import (
    DEFAULT_PARTITION_TOKEN_BUDGET,
    merge_partition_outputs,
    retry_failed_partitions,
)
from app.modules.agents.context_resolver import (
    preview_context_scope,
    read_context_details_paged,
    resolve_page_context,
)
from app.modules.agents.context_scope_resolver import DEFAULT_MAX_CONTEXT_SCOPE
from app.modules.agents.dag_scheduler import launch_dag_scheduler
from app.modules.agents.task_control_service import _load_task_checked

context_scope_router = APIRouter()


class ContextScopePreviewRequest(BaseModel):
    """资源范围预览请求体（兼容前端 ContextPickerPopover 组装的 page_context 结构）。"""

    page_context: dict[str, Any] = Field(default_factory=dict)
    max_scope: int = Field(default=DEFAULT_MAX_CONTEXT_SCOPE, ge=1, le=500)
    hard_limit: int = Field(default=HARD_MAX_SELECTION_ITEMS, ge=1, le=20000)
    partition_token_budget: int = Field(default=DEFAULT_PARTITION_TOKEN_BUDGET, ge=1024, le=100000)


class ContextScopeDetailsRequest(BaseModel):
    """分页读取清单资产详情请求体（支持传入 page_context 或已签发 manifest entries）。"""

    page_context: dict[str, Any] | None = None
    entries: list[dict[str, Any]] = Field(default_factory=list)
    expected_revisions: dict[str, Any] | None = None
    resource_type: str | None = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=100)
    hard_limit: int = Field(default=HARD_MAX_SELECTION_ITEMS, ge=1, le=20000)


class PartitionRetryRequest(BaseModel):
    """失败分片重试请求体（留空则自动重试全部失败分片）。"""

    partition_ids: list[str] | None = None


@context_scope_router.post("/projects/{project_id}/superagent/context/preview")
def preview_scope(
    project_id: int,
    body: ContextScopePreviewRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """服务端权威范围解析预览：返回真实 matched/rejected/stale/excluded 计数与分片估算，绝不复制完整契约或密钥。"""
    return preview_context_scope(
        db,
        auth,
        project_id,
        body.page_context,
        max_scope=body.max_scope,
        hard_limit=body.hard_limit,
        partition_token_budget=body.partition_token_budget,
    )


@context_scope_router.post("/projects/{project_id}/superagent/context/details")
def read_scope_details(
    project_id: int,
    body: ContextScopeDetailsRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """按页读取清单资产脱敏详情，并在读取阶段再次校验项目权限与服务端实时版本。"""
    entries = list(body.entries)
    expected_revs = body.expected_revisions
    if not entries and body.page_context is not None:
        resolved = resolve_page_context(db, auth, project_id, body.page_context, hard_limit=body.hard_limit)
        entries = list(resolved["manifest"]["entries"])
        if expected_revs is None:
            expected_revs = dict(resolved["manifest"]["revisions"])
    return read_context_details_paged(
        db,
        auth,
        project_id,
        entries,
        page=body.page,
        page_size=body.page_size,
        resource_type=body.resource_type,
        expected_revisions=expected_revs,
    )


@context_scope_router.get("/projects/{project_id}/superagent/tasks/{task_id}/partitions")
def get_task_partitions(
    project_id: int,
    task_id: int,
    status_filter: str | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """查询任务的分片执行列表、逐资产状态账本（分页）与确定性合并覆盖率报告。"""
    task = _load_task_checked(db, auth, project_id, task_id, min_role="viewer")
    page_ctx = task.page_context_json or {}
    p_state = page_ctx.get("partition_state")
    if not isinstance(p_state, dict):
        return {
            "task_id": task.id,
            "partitioned": False,
            "total_assets": 0,
            "total_partitions": 0,
            "partitions": [],
            "assets": [],
            "assets_total": 0,
            "page": page,
            "page_size": page_size,
            "merge_result": None,
        }

    ledger = p_state.get("asset_ledger") or {}
    all_assets = [ledger[k] for k in sorted(ledger.keys())]
    if status_filter:
        all_assets = [a for a in all_assets if a.get("status") == status_filter]
    start = (page - 1) * page_size
    paged_assets = all_assets[start : start + page_size]
    merge_res = page_ctx.get("partition_merge") or merge_partition_outputs(dict(p_state))
    return {
        "task_id": task.id,
        "partitioned": True,
        "selection_digest": p_state.get("selection_digest") or "",
        "manifest_fingerprint": p_state.get("manifest_fingerprint") or "",
        "total_assets": int(p_state.get("total_assets") or len(ledger)),
        "total_partitions": int(p_state.get("total_partitions") or len(p_state.get("partitions") or [])),
        "partitions": [
            {k: v for k, v in part.items() if k != "item_refs"}
            for part in (p_state.get("partitions") or [])
        ],
        "assets": paged_assets,
        "assets_total": len(all_assets),
        "page": page,
        "page_size": page_size,
        "merge_result": merge_res,
    }


@context_scope_router.post("/projects/{project_id}/superagent/tasks/{task_id}/partitions/retry-failed")
def retry_task_failed_partitions(
    project_id: int,
    task_id: int,
    body: PartitionRetryRequest | None = None,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """仅重试失败分片并保留成功分片与既有产物，随后重新拉起后台 DAG 调度器。"""
    res = retry_failed_partitions(
        db,
        auth,
        project_id,
        task_id,
        partition_ids=body.partition_ids if body else None,
    )
    launch_dag_scheduler(task_id, auth)
    return res
