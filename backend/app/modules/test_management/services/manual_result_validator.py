"""手工执行结果步骤级强校验与附件授权核验（C2）。

严格基于启动时冻结在 TestResult.metrics_json["step_snapshot"] 中的不可变步骤快照校验：
- 步骤索引必须在有效范围内且不可重复；
- 预期结果与操作描述只读源自快照，实际观察结果独立存盘；
- 最终提交（final）时：存在必选失败/阻塞/未执行步骤时禁止提交总体 passed；零步骤用例须提供明确实际结论；
  skipped 必须提供跳过原因且绝不计为通过；
- 草稿保存（draft）保留部分进展并保持结果状态为 unexecuted，不计入验证通过证据。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.execution.models import Artifact
from app.modules.test_management.schemas.execution import ManualResultUpdate

_VALID_STEP_STATUSES = frozenset({"passed", "failed", "blocked", "skipped", "not_run"})


def validate_attachment_artifacts(
    db: Session, *, project_id: int, run_id: int, artifact_ids: list[int]
) -> list[int]:
    """核验附件 ID 均归属当前项目与运行，绝不接受跨项目或原始存储路径。"""
    unique_ids = list(dict.fromkeys(int(a) for a in artifact_ids))
    if not unique_ids:
        return []
    found = set(
        db.scalars(
            select(Artifact.id).where(
                Artifact.project_id == project_id,
                Artifact.run_id == run_id,
                Artifact.id.in_(unique_ids),
            )
        ).all()
    )
    missing = [aid for aid in unique_ids if aid not in found]
    if missing:
        raise AppError(404, "ATTACHMENT_ARTIFACT_NOT_FOUND", f"附件产物不存在或无权访问：{missing}")
    return unique_ids


def _validate_step_entries(
    step_snapshot: list[dict[str, Any]], body: ManualResultUpdate
) -> tuple[list[dict[str, Any]], dict[int, str], list[dict[str, Any]]]:
    step_count = len(step_snapshot)
    seen: set[int] = set()
    step_errors: list[dict[str, Any]] = []
    submitted_map: dict[int, Any] = {}

    for sr in body.step_results:
        if sr.index in seen:
            step_errors.append({"index": sr.index, "message": f"步骤索引 #{sr.index + 1} 重复提交"})
            continue
        seen.add(sr.index)
        if sr.index < 0 or sr.index >= step_count:
            step_errors.append({"index": sr.index, "message": f"步骤索引 {sr.index} 超出快照范围（共 {step_count} 步）"})
            continue
        if sr.status not in _VALID_STEP_STATUSES:
            step_errors.append({"index": sr.index, "message": f"不支持的步骤状态：{sr.status}"})
            continue
        if sr.status == "skipped" and not (sr.skip_reason.strip() or sr.actual.strip()):
            step_errors.append({"index": sr.index, "message": f"步骤 #{sr.index + 1} 标记跳过时必须填写跳过原因"})
            continue
        submitted_map[sr.index] = sr

    if step_errors:
        raise AppError(
            422,
            "MANUAL_STEP_VALIDATION_FAILED",
            step_errors[0]["message"],
            details={"step_errors": step_errors},
        )

    step_logs: list[dict[str, Any]] = []
    status_by_idx: dict[int, str] = {}
    for idx, spec in enumerate(step_snapshot):
        sr = submitted_map.get(idx)
        st_status = sr.status if sr is not None else "not_run"
        status_by_idx[idx] = st_status
        step_logs.append({
            "index": idx,
            "action": str(spec.get("action") or spec.get("step") or ""),
            "expected": str(spec.get("expected") or ""),
            "required": bool(spec.get("required", True)),
            "status": st_status,
            "actual": sr.actual.strip() if sr is not None else "",
            "skip_reason": sr.skip_reason.strip() if sr is not None else "",
        })
    return step_logs, status_by_idx, step_errors


def _validate_final_overall_status(
    step_snapshot: list[dict[str, Any]],
    status_by_idx: dict[int, str],
    body: ManualResultUpdate,
) -> None:
    if body.status == "unexecuted":
        return
    if body.status == "skipped":
        if not body.comment.strip():
            raise AppError(422, "MANUAL_SKIP_REASON_REQUIRED", "标记用例为跳过时必须填写跳过原因")
        return

    if not step_snapshot:
        if not body.actual_result.strip():
            raise AppError(
                422,
                "MANUAL_OBSERVATION_REQUIRED",
                "无步骤用例提交最终结论时必须填写实际观察结果（actual_result）",
            )
        return

    req_indices = [idx for idx, spec in enumerate(step_snapshot) if bool(spec.get("required", True))]
    req_statuses = {idx: status_by_idx.get(idx, "not_run") for idx in req_indices}

    if body.status == "passed":
        offending: list[dict[str, Any]] = []
        for idx, st in req_statuses.items():
            if st != "passed":
                offending.append({"index": idx, "status": st, "message": f"必选步骤 #{idx + 1} 状态为 {st}，无法提交总体通过"})
        if offending:
            raise AppError(
                422,
                "MANUAL_STATUS_STEP_CONFLICT",
                offending[0]["message"],
                details={"step_errors": offending},
            )
    elif body.status == "failed":
        has_fail_or_note = any(st == "failed" for st in status_by_idx.values()) or bool(
            body.comment.strip() or body.actual_result.strip()
        )
        if not has_fail_or_note:
            raise AppError(422, "MANUAL_FAILURE_DETAIL_REQUIRED", "提交失败结论时至少需标记失败步骤或填写失败说明")
    elif body.status == "blocked":
        has_block_or_note = any(st == "blocked" for st in status_by_idx.values()) or bool(
            body.comment.strip() or body.actual_result.strip()
        )
        if not has_block_or_note:
            raise AppError(422, "MANUAL_BLOCKED_DETAIL_REQUIRED", "提交阻塞结论时至少需标记阻塞步骤或填写阻塞原因")


def validate_manual_submission(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    step_snapshot: list[dict[str, Any]],
    body: ManualResultUpdate,
) -> tuple[list[dict[str, Any]], list[int], dict[str, int]]:
    """校验手工步骤证据与附件，返回 (step_logs, artifact_ids, progress_stats)。"""
    artifact_ids = validate_attachment_artifacts(
        db, project_id=project_id, run_id=run_id, artifact_ids=body.attachment_artifact_ids
    )
    step_logs, status_by_idx, _ = _validate_step_entries(step_snapshot, body)
    if body.submission_mode == "final":
        _validate_final_overall_status(step_snapshot, status_by_idx, body)

    req_indices = [idx for idx, spec in enumerate(step_snapshot) if bool(spec.get("required", True))]
    progress = {
        "required_total": len(req_indices),
        "required_completed": sum(1 for i in req_indices if status_by_idx.get(i) in {"passed", "failed", "blocked", "skipped"}),
        "passed_steps": sum(1 for s in status_by_idx.values() if s == "passed"),
        "failed_steps": sum(1 for s in status_by_idx.values() if s == "failed"),
        "blocked_steps": sum(1 for s in status_by_idx.values() if s == "blocked"),
        "pending_steps": sum(1 for s in status_by_idx.values() if s == "not_run"),
    }
    return step_logs, artifact_ids, progress
