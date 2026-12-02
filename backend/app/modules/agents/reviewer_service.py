"""独立 Reviewer 复审服务（确定性规则门禁 + 独立 Reviewer 模型复审 + 返修熔断 + 人工终审转交）。

双阶段检查：
1. 确定性检查：Schema 完整性、项目既有 TestCase 重复度检测（>= 0.85）、脚本 Python ast.parse 语法校验、
   边界/幂等/权限/断言覆盖率检查；
2. 独立配置的 Reviewer 模型复审（支持跨厂商独立路由，解耦生成 Worker 模型）；
3. 未达返修上限时触发定向返修，达上限或通过后生成持久化 SuperAgentHumanRequest(artifact_review) 交人工终审。
"""
from __future__ import annotations

import ast
import asyncio
import difflib
import json
from typing import Any

from pydantic import BaseModel, Field
from pydantic_ai import Agent
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.agents.event_store import emit_event
from app.modules.agents.model_center import ModelCenterService
from app.modules.agents.models import ModelConfig
from app.modules.agents.workspace_models import (
    SuperAgentArtifact,
    SuperAgentArtifactRevision,
    SuperAgentHumanRequest,
    SuperAgentTask,
)
from app.modules.test_management.models import TestCase


class ReviewerModelOutput(BaseModel):
    """独立 Reviewer 模型结构化复审输出契约。"""

    decision: str = "passed"  # passed / needs_rework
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
    for idx, it in enumerate(items, start=1):
        code = str(it.get("code") or it.get("content") or "")
        rel = str(it.get("rel_path") or it.get("path") or "script.py")
        if not code.strip():
            errors.append(f"第 {idx} 个脚本文件 {rel} 内容为空")
        elif rel.endswith(".py"):
            try:
                ast.parse(code)
            except SyntaxError as exc:
                errors.append(f"脚本 {rel} 存在 Python 语法错误（第 {exc.lineno} 行）：{exc.msg}")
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

    return {
        "schema_ok": len(schema_errors) == 0,
        "schema_errors": schema_errors,
        "warnings": warnings,
        "duplicates": duplicates,
        "coverage": coverage,
        "item_count": len(items),
    }


def _invoke_reviewer_model(
    db: Session,
    reviewer_model_cfg: ModelConfig | None,
    *,
    artifact: SuperAgentArtifact,
    content: dict[str, Any],
    deterministic: dict[str, Any],
) -> tuple[dict[str, Any], str, str]:
    """使用独立配置的 Reviewer 模型执行语义复审；未配置外部密钥时使用确定性规则结论并如实标记来源。"""
    if reviewer_model_cfg is not None and reviewer_model_cfg.provider != "test_double":
        try:
            model = ModelCenterService.build_real_pydantic_model(db, reviewer_model_cfg)
            agent: Agent[None, ReviewerModelOutput] = Agent(
                model=model,
                output_type=ReviewerModelOutput,
                system_prompt="你是独立测试质量复审专家（Reviewer）。请严格审校结构化草稿产物的完整性、边界/幂等/权限覆盖与可执行性。",
            )
            prompt = (
                f"产物类型：{artifact.artifact_type}\n标题：{artifact.title}\n"
                f"确定性检查：{json.dumps(deterministic, ensure_ascii=False)}\n"
                f"草稿内容：{json.dumps(content, ensure_ascii=False)[:4000]}"
            )
            res = asyncio.run(agent.run(prompt))
            out: ReviewerModelOutput = res.output
            usage = res.usage()
            in_t = int(getattr(usage, "input_tokens", 0) or 0)
            out_t = int(getattr(usage, "output_tokens", 0) or 0)
            ModelCenterService.record_model_usage(
                reviewer_model_cfg, input_tokens=in_t, output_tokens=out_t, usage_source="provider" if (in_t + out_t) > 0 else "estimated"
            )
            return out.model_dump(mode="json"), reviewer_model_cfg.model_id, reviewer_model_cfg.provider
        except Exception as exc:  # noqa: BLE001
            fallback_note = f"独立 Reviewer 模型调用降级为确定性规则复审：{exc}"
            return (
                {
                    "decision": "needs_rework" if deterministic["schema_errors"] else "passed",
                    "score": 60 if deterministic["schema_errors"] else 86,
                    "summary": fallback_note,
                    "issues": deterministic["schema_errors"],
                    "suggestions": deterministic["warnings"],
                },
                reviewer_model_cfg.model_id,
                f"{reviewer_model_cfg.provider}:fallback_deterministic",
            )

    has_err = bool(deterministic["schema_errors"])
    score = 55 if has_err else max(75, 95 - 5 * len(deterministic["warnings"]))
    provider_label = reviewer_model_cfg.provider if reviewer_model_cfg else "deterministic_reviewer"
    model_label = reviewer_model_cfg.model_id if reviewer_model_cfg else "rule-reviewer-v1"
    return (
        {
            "decision": "needs_rework" if has_err else "passed",
            "score": score,
            "summary": "发现必填项或语法问题，建议定向返修" if has_err else "确定性规则与覆盖度复审通过，可进入人工终审签字入库",
            "issues": deterministic["schema_errors"],
            "suggestions": deterministic["warnings"],
        },
        model_label,
        provider_label,
    )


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
    def review_artifact(db: Session, *, task: SuperAgentTask, artifact: SuperAgentArtifact) -> dict[str, Any]:
        """执行双阶段复审，落库 review_report_json，按上限决定定向返修或交人工终审。"""
        rev = db.scalar(
            select(SuperAgentArtifactRevision).where(
                SuperAgentArtifactRevision.artifact_id == artifact.id,
                SuperAgentArtifactRevision.revision_no == artifact.current_revision,
            )
        )
        content = (rev.content_json if rev else None) or {}
        deterministic = _run_deterministic_checks(db, task.project_id, artifact, content)
        model_chain = ModelCenterService.resolve_role_model_chain(
            db, task.organization_id, role="reviewer", team_snapshot=task.effective_team_snapshot_json or {}, routing_tag="review",
        )
        model_review, reviewer_model, reviewer_provider = _invoke_reviewer_model(
            db, model_chain[0] if model_chain else None, artifact=artifact, content=content, deterministic=deterministic
        )
        decision = "needs_rework" if (not deterministic["schema_ok"] or model_review.get("decision") == "needs_rework") else "passed"
        should_rework = decision == "needs_rework" and task.rework_count < task.max_rework_rounds

        report = {
            "decision": decision, "score": model_review.get("score", 85), "summary": model_review.get("summary", ""),
            "deterministic": deterministic, "model_review": model_review, "reviewer_model": reviewer_model,
            "reviewer_provider": reviewer_provider, "rework_round": task.rework_count,
            "max_rework_rounds": task.max_rework_rounds, "should_rework": should_rework,
        }
        artifact.review_status = decision
        artifact.review_report_json = report
        emit_event(
            db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=artifact.worker_run_id,
            event_family="artifact.reviewed",
            payload={
                "artifact_id": artifact.id, "artifact_type": artifact.artifact_type, "revision_no": artifact.current_revision,
                "review_status": decision, "score": report["score"], "should_rework": should_rework,
                "reviewer_model": reviewer_model, "reviewer_provider": reviewer_provider,
            },
        )
        human_request_id = None if should_rework else _ensure_artifact_review_request(
            db, task=task, artifact=artifact, report=report, deterministic=deterministic
        )
        db.flush()
        return {"decision": decision, "should_rework": should_rework, "report": report, "human_request_id": human_request_id}
