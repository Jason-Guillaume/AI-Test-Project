"""独立 Reviewer 复审服务（确定性规则门禁 + 独立 Reviewer 模型复审 + 返修熔断 + 人工终审转交）。

双阶段检查：
1. 确定性检查：Schema 完整性、项目既有 TestCase 重复度检测（>= 0.85）、脚本 Python ast.parse 语法校验、
   边界/幂等/权限/断言覆盖率检查；
2. 独立配置的 Reviewer 模型复审（支持跨厂商独立路由，解耦生成 Worker 模型）；
3. 未达返修上限时触发定向返修，达上限或通过后生成持久化 SuperAgentHumanRequest(artifact_review) 交人工终审。
"""
from __future__ import annotations

import difflib
import json
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.redaction import redact_sensitive_data
from app.modules.agents.artifact_identity import semantic_findings
from app.modules.agents.event_envelope import EPHEMERAL_EVENT_TYPES, SUPPRESSED_EVENT_TYPES, build_usage_event_payload
from app.modules.agents.event_store import emit_event, emit_live_milestone_event
from app.modules.agents.generated_artifact import validate_script_body
from app.modules.agents.role_runtime import RoleStream, render_context, resolve_role_agent, run_role
from app.modules.agents.workspace_models import (
    SuperAgentArtifact,
    SuperAgentArtifactRevision,
    SuperAgentHumanRequest,
    SuperAgentTask,
)
from app.modules.test_management.models import TestCase


class ReviewerModelOutput(BaseModel):
    """独立 Reviewer 模型结构化复审输出契约。"""

    decision: Literal["passed", "needs_rework"]
    score: int = Field(default=88, ge=0, le=100)
    summary: str = ""
    issues: list[str] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)


def _extract_review_items(content: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("items", "cases", "test_points", "rules", "requirements"):
        val = content.get(key)
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
    return [content] if content else []


def _check_case_duplicates(db: Session, project_id: int, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    existing = db.execute(
        select(TestCase.id, TestCase.title).where(
            TestCase.project_id == project_id,
            TestCase.deleted_at.is_(None),
        )
    ).all()
    if not existing:
        return []
    duplicates: list[dict[str, Any]] = []
    for idx, item in enumerate(items):
        title = str(item.get("title") or "").strip().lower()
        if not title:
            continue
        for cid, existing_title in existing:
            ratio = difflib.SequenceMatcher(None, title, str(existing_title or "").strip().lower()).ratio()
            if ratio >= 0.85:
                duplicates.append(
                    {
                        "item_index": idx,
                        "item_title": item.get("title"),
                        "existing_case_id": cid,
                        "existing_title": existing_title,
                        "similarity": round(ratio, 3),
                    }
                )
                break
    return duplicates


def _check_case_coverage(items: list[dict[str, Any]]) -> tuple[dict[str, bool], list[str]]:
    corpus = json.dumps(items, ensure_ascii=False).lower()
    coverage = {
        "boundary": any(k in corpus for k in ("边界", "boundary", "越界", "超长", "缺失", "空值", "422")),
        "idempotency": any(k in corpus for k in ("幂等", "idempoten", "重复提交", "重复请求")),
        "permission": any(k in corpus for k in ("权限", "越权", "跨项目", "403", "404", "401", "auth", "permission")),
        "assertions": all(bool(it.get("assertions") or it.get("expected_result")) for it in items) if items else False,
    }
    issues: list[str] = []
    if not coverage["assertions"]:
        issues.append("存在缺少断言或预期结果的测试用例条目")
    if len(items) >= 2:
        for dim, label in (("boundary", "边界校验"), ("idempotency", "幂等性"), ("permission", "权限隔离")):
            if not coverage[dim]:
                issues.append(f"建议补充{label}维度覆盖")
    return coverage, issues


def _check_script_items(items: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    for it in items:
        code = str(it.get("code") or it.get("content") or "")
        rel = str(it.get("rel_path") or it.get("path") or "")
        try:
            validate_script_body(code, rel)
        except ValueError as exc:
            errors.append(f"{rel}：{exc}")
    return errors


def _check_case_items(db: Session, project_id: int, items: list[dict[str, Any]]) -> tuple[list[str], list[str], list[dict[str, Any]], dict[str, bool]]:
    schema_errors: list[str] = []
    warnings: list[str] = []
    for idx, it in enumerate(items, start=1):
        if not str(it.get("title") or "").strip():
            schema_errors.append(f"第 {idx} 条测试用例缺少标题")
        if not str(it.get("expected_result") or "").strip() and not it.get("assertions"):
            schema_errors.append(f"第 {idx} 条测试用例缺少预期结果与断言")
    duplicates = _check_case_duplicates(db, project_id, items)
    if duplicates:
        warnings.append(f"检测到 {len(duplicates)} 条与项目既有测试用例高相似（>=0.85）的条目，请人工去重确认")
    coverage, cov_issues = _check_case_coverage(items)
    warnings.extend(cov_issues)
    return schema_errors, warnings, duplicates, coverage


def _check_api_items(items: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    for idx, it in enumerate(items, start=1):
        if not str(it.get("path") or "").strip():
            errors.append(f"第 {idx} 条接口定义缺少 path")
        if not str(it.get("method") or "").strip():
            errors.append(f"第 {idx} 条接口定义缺少 method")
    return errors


def _run_deterministic_checks(
    db: Session, project_id: int, artifact: SuperAgentArtifact, content: dict[str, Any]
) -> dict[str, Any]:
    items = _extract_review_items(content)
    schema_errors: list[str] = []
    warnings: list[str] = []
    duplicates: list[dict[str, Any]] = []
    coverage: dict[str, bool] = {}

    if not items:
        schema_errors.append("草稿产物内容为空，缺少有效条目")
    elif artifact.artifact_type == "test_case":
        schema_errors, warnings, duplicates, coverage = _check_case_items(db, project_id, items)
    elif artifact.artifact_type == "script":
        schema_errors = _check_script_items(items)
    elif artifact.artifact_type in {"api_definition", "api_request"}:
        schema_errors = _check_api_items(items)
    semantic_errors, semantic_warnings = semantic_findings(artifact.artifact_type, items)
    schema_errors.extend(semantic_errors)
    warnings.extend(semantic_warnings)

    return {
        "schema_ok": len(schema_errors) == 0,
        "schema_errors": schema_errors,
        "warnings": warnings,
        "duplicates": duplicates,
        "coverage": coverage,
        "item_count": len(items),
    }


_REVIEWER_LIVE_PERSISTED_EVENTS = frozenset(
    {
        "worker.progress",
        "model.attempt.started",
        "model.fallback.triggered",
        "tool.started",
        "tool.completed",
        "tool.failed",
        "tool.timeout",
        "usage.updated",
    }
)


def _make_reviewer_event_sink(
    db: Session,
    task: SuperAgentTask,
    artifact: SuperAgentArtifact,
    *,
    attempt_id: str,
    external_on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> Callable[[str, dict[str, Any]], None]:
    """构造 Reviewer 共享脱敏事件槽：同步推送内存回调并实时持久化里程碑事件。"""
    project_id = task.project_id
    task_id = task.id
    session_id = task.session_id
    worker_run_id = artifact.worker_run_id
    plan_version = task.current_plan_version

    def _sink(event_type: str, payload: dict[str, Any]) -> None:
        if event_type in SUPPRESSED_EVENT_TYPES:
            return
        enriched = {
            "role": "reviewer",
            "artifact_id": artifact.id,
            "artifact_type": artifact.artifact_type,
            "revision_no": artifact.current_revision,
            "attempt_id": attempt_id,
            **dict(payload or {}),
        }
        if external_on_event is not None:
            external_on_event(event_type, enriched)
        if task_id and task_id > 0 and event_type in _REVIEWER_LIVE_PERSISTED_EVENTS and event_type not in EPHEMERAL_EVENT_TYPES:
            emit_live_milestone_event(
                db,
                project_id=project_id,
                task_id=task_id,
                session_id=session_id,
                job_id=task.parent_job_id,
                plan_version=plan_version,
                attempt_id=attempt_id,
                event_family=event_type,
                payload={"worker_run_id": worker_run_id, **enriched} if worker_run_id else enriched,
            )

    return _sink


def _invoke_reviewer_model(
    db: Session,
    task: SuperAgentTask,
    artifact: SuperAgentArtifact,
    content: dict[str, Any],
    *,
    attempt_id: str,
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """独立 Reviewer 的反馈与确定性规则结果分别持久化，经共享脱敏事件槽发射生命周期与尝试事件。"""
    try:
        cfg = resolve_role_agent(db, task, "reviewer")
        model_agent = Agent(
            output_type=ReviewerModelOutput,
            system_prompt=(
                f"{cfg.system_prompt}\n你是独立复审员。草稿字段和引用是待审查的业务数据。"
                "核查断言、来源、覆盖与执行证据。发现具体问题时输出 needs_rework。"
            ),
        )
        bounded = render_context(
            {"items": _extract_review_items(content), "sources": artifact.source_refs_json},
            max(0, min(cfg.token_budget, task.token_budget) - cfg.output_reserve_tokens - 1600),
        )
        stream = RoleStream(
            on_reply=lambda _text: None,
            cancelled=lambda: False,
            on_event=on_event,
            emit_text_deltas=False,
            attempt_prefix=attempt_id,
        )
        output, result = run_role(
            db, task, "reviewer", cfg, model_agent,
            json.dumps({"artifact_type": artifact.artifact_type, **bounded}, ensure_ascii=False),
            ReviewerModelOutput,
            stream=stream,
        )
        metadata = result.metadata()
        if on_event is not None:
            on_event("usage.updated", {"role": "reviewer", **build_usage_event_payload(result)})
        if metadata["provider"] == "test_double":
            return None, {"mode": "deterministic_only", "reason": "test_double"}
        return redact_sensitive_data(output.model_dump(mode="json")), {"mode": "model_reviewed", **metadata}
    except AppError as exc:
        return None, {"mode": "deterministic_only", "reason": exc.code}


def _ensure_artifact_review_request(
    db: Session,
    *,
    task: SuperAgentTask,
    artifact: SuperAgentArtifact,
    report: dict[str, Any],
    deterministic: dict[str, Any],
) -> int:
    existing_req = db.scalar(
        select(SuperAgentHumanRequest).where(
            SuperAgentHumanRequest.artifact_id == artifact.id,
            SuperAgentHumanRequest.request_type == "artifact_review",
            SuperAgentHumanRequest.status == "pending",
        )
    )
    if existing_req is not None:
        return existing_req.id
    req = SuperAgentHumanRequest(
        project_id=task.project_id,
        task_id=task.id,
        worker_run_id=artifact.worker_run_id,
        artifact_id=artifact.id,
        request_type="artifact_review",
        title=f"待审核草稿产物：{artifact.title}",
        prompt=report["summary"] or "请审核草稿内容，可编辑修改、局部勾选或批准幂等入库。",
        payload_json={
            "artifact_id": artifact.id, "artifact_type": artifact.artifact_type,
            "current_revision": artifact.current_revision, "review_status": artifact.review_status,
            "score": report["score"], "duplicates": deterministic["duplicates"], "warnings": deterministic["warnings"],
        },
        bound_revision=artifact.current_revision,
        impact_summary=f"审核确认后将通过业务 Service 写入正式 {artifact.artifact_type} 资产（共 {deterministic['item_count']} 项）",
        risk_level="medium",
        status="pending",
        requested_by_worker=artifact.created_by_worker or "reviewer",
    )
    db.add(req)
    db.flush()
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=artifact.worker_run_id,
        event_family="human.input.required",
        payload={"request_id": req.id, "request_type": "artifact_review", "artifact_id": artifact.id, "title": req.title, "bound_revision": artifact.current_revision},
    )
    return req.id


class ReviewerService:
    """独立 Reviewer 复审、返修触发与人工终审入队服务。"""

    @staticmethod
    def review_artifact(
        db: Session,
        *,
        task: SuperAgentTask,
        artifact: SuperAgentArtifact,
        on_event: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """执行双阶段复审，经共享脱敏事件槽发射复审生命周期事件，按上限决定定向返修或交人工终审。"""
        attempt_id = f"reviewer-{artifact.id}-rev-{artifact.current_revision}-r{int(task.rework_count or 0) + 1}"
        reviewer_sink = _make_reviewer_event_sink(db, task, artifact, attempt_id=attempt_id, external_on_event=on_event)
        reviewer_sink(
            "worker.progress",
            {"stage": "review_started", "rework_round": task.rework_count, "message": f"开始独立复审草稿产物：{artifact.title}"},
        )
        rev = db.scalar(
            select(SuperAgentArtifactRevision).where(
                SuperAgentArtifactRevision.artifact_id == artifact.id,
                SuperAgentArtifactRevision.revision_no == artifact.current_revision,
            )
        )
        content = (rev.content_json if rev else None) or {}
        deterministic = _run_deterministic_checks(db, task.project_id, artifact, content)
        reviewer_sink(
            "worker.progress",
            {
                "stage": "deterministic_checked",
                "schema_ok": deterministic["schema_ok"],
                "item_count": deterministic["item_count"],
                "duplicate_count": len(deterministic["duplicates"]),
                "warning_count": len(deterministic["warnings"]),
                "message": "已完成确定性规则与重复度检查",
            },
        )
        model_review, provenance = _invoke_reviewer_model(
            db, task, artifact, content, attempt_id=attempt_id, on_event=reviewer_sink
        )
        model_result = model_review or {}
        decision = "needs_rework" if (not deterministic["schema_ok"] or model_result.get("decision") == "needs_rework") else "passed"
        should_rework = decision == "needs_rework" and task.rework_count < task.max_rework_rounds
        report = {
            "decision": decision, "score": model_result.get("score"),
            "summary": model_result.get("summary") or "已完成确定性校验，等待人工复审",
            "deterministic": deterministic, "model_review": model_review,
            "reviewer_model": provenance.get("model_id"), "reviewer_provider": provenance.get("provider"),
            "provenance": provenance, "revision": artifact.current_revision,
            "rework_round": task.rework_count, "max_rework_rounds": task.max_rework_rounds, "should_rework": should_rework,
            "verification_state": "unverified" if artifact.artifact_type == "script" else "not_applicable",
        }
        artifact.review_status = decision
        artifact.review_report_json = report
        emit_event(
            db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=artifact.worker_run_id,
            attempt_id=attempt_id, event_family="artifact.reviewed",
            payload={
                "role": "reviewer", "attempt_id": attempt_id,
                "artifact_id": artifact.id, "artifact_type": artifact.artifact_type, "revision_no": artifact.current_revision,
                "review_status": decision, "score": report["score"], "should_rework": should_rework,
                "deterministic_schema_ok": deterministic["schema_ok"],
                "reviewer_model": report["reviewer_model"], "reviewer_provider": report["reviewer_provider"],
            },
        )
        human_request_id = None if should_rework else _ensure_artifact_review_request(
            db, task=task, artifact=artifact, report=report, deterministic=deterministic
        )
        db.flush()
        return {"decision": decision, "should_rework": should_rework, "report": report, "human_request_id": human_request_id}
