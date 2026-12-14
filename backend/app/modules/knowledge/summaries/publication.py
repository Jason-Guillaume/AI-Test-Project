"""摘要事务发布围栏、确定性全局锁序与复用子摘要重校验模块（IC02/IC06）。

全局确定性锁序（严禁颠倒，与 cancel_summary_job / execution 恢复严格对齐）：
1. `Job`（`SELECT ... FOR UPDATE`）— 核验 `claim_token` / `attempt_no` / `lease_expires_at` / `cancel_requested`；
2. `pg_advisory_xact_lock(scope)` — 串行化作用域内修订分配与 `is_current` 切换；
3. `KnowledgeSummary`（`SELECT ... FOR UPDATE`）— 复核实时源清单哈希、来源可见性与复用子摘要状态。
过期或失联 Worker 触发 `fenced` 时立即退出，严禁修改任何 `KnowledgeSummary` 记录。
"""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.modules.execution.engine import ExecutionContext
from app.modules.execution.models import Job
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.engine import SummaryRunResult
from app.modules.knowledge.summaries.manifest import (
    TaskSnap,
    compute_live_manifest_hash,
    compute_live_scope_membership_digest,
)
from app.modules.knowledge.summaries.visibility import is_summary_source_visible

_EXCLUDED_REUSE_REVIEW = frozenset({"rejected"})
_EXCLUDED_REUSE_VERIFICATION = frozenset({"ambiguous_legacy"})


def acquire_scope_advisory_lock(db: Session, project_id: int, scope_type: str, scope_key: str) -> None:
    """获取作用域级 PostgreSQL 事务咨询锁，串行化修订分配与 `is_current` 原子发布。"""
    digest = hashlib.sha256(f"ksum_scope:{int(project_id)}:{scope_type}:{scope_key}".encode()).digest()[:8]
    lock_id = int.from_bytes(digest, byteorder="big", signed=True)
    db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id})


def revalidate_reused_children(
    db: Session,
    project_id: int,
    reused_children: list[dict[str, Any]] | None,
) -> tuple[bool, str]:
    """在发布事务内逐一重验已复用子摘要的修订号、版本、投影与审核/可见性状态。"""
    if not reused_children:
        return True, ""
    for item in reused_children:
        if not isinstance(item, dict) or item.get("summary_id") is None:
            return False, "复用子摘要元数据缺失"
        child = db.get(KnowledgeSummary, int(item["summary_id"]))
        if child is None or child.project_id != project_id:
            return False, f"复用子摘要 #{item.get('summary_id')} 不存在或跨项目"
        if not child.is_current or child.generation_status not in ("ready", "partial"):
            return False, f"复用子摘要 #{child.id} 已不再是有效当前修订"
        if int(child.revision_number) != int(item.get("revision_number") or 0):
            return False, f"复用子摘要 #{child.id} 修订号已漂移"
        if item.get("document_version") is not None and child.document_version != int(item["document_version"]):
            return False, f"复用子摘要 #{child.id} 对应文档版本已变更"
        if item.get("projection_revision") and child.projection_revision != str(item["projection_revision"]):
            return False, f"复用子摘要 #{child.id} 对应阅读投影已变更"
        if child.review_status in _EXCLUDED_REUSE_REVIEW:
            return False, f"复用子摘要 #{child.id} 已被人工驳回"
        if str(child.verification_status or "") in _EXCLUDED_REUSE_VERIFICATION:
            return False, f"复用子摘要 #{child.id} 处于遗留歧义验证态"
        if not is_summary_source_visible(db, child, project_id):
            return False, f"复用子摘要 #{child.id} 底层源文档或知识库已删除"
    return True, ""


def _check_job_fence_locked(
    db: Session,
    job: Job | None,
    result: SummaryRunResult,
    ctx: ExecutionContext,
) -> str | None:
    """在已持有 `Job FOR UPDATE` 行锁的前提下校验所有权、租约与取消态。"""
    if job is None:
        return "fenced"
    stale_claim = bool(ctx.claim_token and job.claim_token != ctx.claim_token)
    stale_attempt = bool(ctx.attempt_no and job.attempt_no != ctx.attempt_no)
    if stale_claim or stale_attempt:
        return "fenced"
    if job.cancel_requested or job.status == "cancelled" or ctx.is_cancel_requested() or result.status == "cancelled":
        return "cancelled"
    if job.lease_expires_at is not None:
        lease_exp = job.lease_expires_at if job.lease_expires_at.tzinfo else job.lease_expires_at.replace(tzinfo=UTC)
        if lease_exp < datetime.now(UTC):
            return "fenced"
    if job.status != "running" or not ctx.verify_ownership(db):
        return "fenced"
    return None


def _validate_source_and_children(
    db: Session,
    job: Job,
    row: KnowledgeSummary,
    task: TaskSnap,
    reused_children: list[dict[str, Any]] | None,
) -> str | None:
    """在作用域锁与行锁内校验源可见性、实时清单哈希、成员漂移与复用子摘要。"""
    live_hash, err = compute_live_manifest_hash(db, row)
    if (
        not is_summary_source_visible(db, row, row.project_id)
        or err
        or live_hash != task.expected_manifest_hash
        or row.input_manifest_hash != task.expected_manifest_hash
    ):
        return err or "生成期间源文档已删除或阅读投影发生变更，围栏已拒绝发布"
    frozen_digest = str((job.payload or {}).get("frozen_manifest_digest") or "")
    if frozen_digest and "all_members" in (row.source_manifest_json or {}):
        live_scope_digest = compute_live_scope_membership_digest(db, row)
        if live_scope_digest and live_scope_digest != frozen_digest:
            return "多批次运行期间授权成员集合已发生漂移，围栏已拒绝发布"
    children_ok, child_err = revalidate_reused_children(db, row.project_id, reused_children)
    if not children_ok:
        return child_err
    return None


def _apply_published_payload(
    db: Session,
    row: KnowledgeSummary,
    task: TaskSnap,
    result: SummaryRunResult,
    reused_children: list[dict[str, Any]] | None,
) -> str:
    """校验覆盖度真值并原子切换作用域内 `is_current=True`。"""
    assert result.payload is not None
    if result.coverage_processed <= 0:
        row.is_current, row.generation_status = False, "failed"
        row.failure_category = result.failure_category or "empty_coverage"
        row.failure_message = result.failure_message or "有效处理单元数为 0，禁止发布为就绪摘要"
        row.coverage_processed, row.coverage_total = 0, max(result.coverage_total, task.total_authorized)
        row.usage_json = result.usage
        return "failed"

    prior = db.scalar(
        select(KnowledgeSummary)
        .where(
            KnowledgeSummary.project_id == row.project_id,
            KnowledgeSummary.scope_type == row.scope_type,
            KnowledgeSummary.scope_key == row.scope_key,
            KnowledgeSummary.is_current.is_(True),
            KnowledgeSummary.id != row.id,
        )
        .with_for_update()
    )
    if prior is not None and prior.revision_number > row.revision_number:
        row.is_current, row.generation_status = False, "stale"
        row.stale_reason = f"已存在更新修订 v{prior.revision_number}，旧修订 v{row.revision_number} 已拦截"
        return "superseded_fenced"
    if prior is not None:
        prior.is_current = False
        db.flush()
        row.supersedes_summary_id = prior.id

    eff_total = max(int(result.coverage_total or 0), int(result.payload.coverage.total_units or 0))
    eff_proc = int(result.coverage_processed or 0)
    must_partial = (
        result.status == "partial"
        or bool(result.payload.coverage.is_partial)
        or int(task.remaining_count or 0) > 0
        or (eff_total > 0 and eff_proc < eff_total)
    )
    pub_status = "partial" if must_partial else "ready"
    if reused_children:
        manifest = dict(row.source_manifest_json or {})
        manifest["reused_children"] = list(reused_children)
        row.source_manifest_json = manifest

    row.is_current, row.generation_status = True, pub_status
    row.verification_status = result.payload.verification_status or "unverified"
    row.review_status = "not_reviewed"
    row.summary_json = result.payload.model_dump(mode="json")
    row.summary_text = result.summary_text
    row.coverage_processed, row.coverage_total = eff_proc, eff_total
    row.usage_json = result.usage
    return pub_status


def publish_summary_revision(
    task: TaskSnap,
    result: SummaryRunResult,
    ctx: ExecutionContext,
    *,
    budget_snapshot: dict[str, Any] | None = None,
    reused_children: list[dict[str, Any]] | None = None,
) -> str:
    """Phase 3：按 `Job FOR UPDATE -> scope advisory lock -> KnowledgeSummary FOR UPDATE` 原子发布。"""
    with SessionLocal() as db:
        job = db.scalar(select(Job).where(Job.id == ctx.job_id).with_for_update())
        fence_outcome = _check_job_fence_locked(db, job, result, ctx)
        if fence_outcome == "fenced":
            return "fenced"

        acquire_scope_advisory_lock(db, task.project_id, task.scope_type, task.scope_key)
        row = db.scalar(
            select(KnowledgeSummary).where(KnowledgeSummary.id == task.summary_id).with_for_update()
        )
        if row is None or row.job_id != ctx.job_id:
            return "fenced"

        if fence_outcome == "cancelled":
            if row.generation_status in ("queued", "running"):
                row.generation_status, row.is_current = "cancelled", False
                row.failure_category, row.failure_message = "cancelled", "任务已取消，围栏已拦截发布"
            if job is not None and budget_snapshot is not None:
                job.usage_json = dict(budget_snapshot)
            db.commit()
            return "cancelled"

        assert job is not None
        if budget_snapshot is not None:
            job.usage_json = dict(budget_snapshot)

        stale_reason = _validate_source_and_children(db, job, row, task, reused_children)
        if stale_reason is not None:
            row.generation_status, row.is_current = "stale", False
            row.stale_reason = stale_reason[:200]
            db.commit()
            return "stale_fenced"

        if result.status in ("ready", "partial") and result.payload is not None:
            outcome = _apply_published_payload(db, row, task, result, reused_children)
            db.commit()
            return outcome

        row.is_current, row.generation_status = False, "failed"
        row.failure_category = result.failure_category or "summary_failed"
        row.failure_message = (result.failure_message or "摘要生成失败")[:500]
        row.coverage_processed, row.coverage_total = result.coverage_processed, result.coverage_total
        row.usage_json = result.usage
        db.commit()
        return "failed"
