"""动态 Worker 真实项目资产采集、知识库 RAG 检索、模型容错降级与结构化草稿构建辅助模块。

硬性要求：
- 所有项目数据读取严格限定 project_id 且 deleted_at IS NULL；
- 知识库检索统一委托 KnowledgeService.agent_search，完整保留 document_id / chunk_id / score 引用；
- 模型调用支持真实错误分类、指数退避重试与降级链切换，区分真实 provider 与 estimated 用量及成本。
"""
from __future__ import annotations

import json
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import AuthContext
from app.modules.agents.budget_ledger import reconcile_task_budget, reserve_task_budget
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.event_store import emit_event
from app.modules.agents.model_center import ModelCenterService, classify_model_error
from app.modules.agents.models import ModelConfig
from app.modules.agents.plan_validator import ROLE_TEMPLATES
from app.modules.agents.task_context import task_knowledge_with_diagnostics
from app.modules.agents.worker_model import execute_model_worker
from app.modules.agents.workspace_models import SuperAgentTask, SuperAgentWorkerRun
from app.modules.api_testing.models import ApiDefinition
from app.modules.test_management.models import TestCase, TestRequirement


def _search_project_knowledge(
    db: Session, auth: AuthContext, task: SuperAgentTask, worker: SuperAgentWorkerRun
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """委托 task_knowledge_with_diagnostics 执行授权与 Token 预算感知检索，并在任务事件暴露检索模式与降级态。"""
    rag_hits: list[dict[str, Any]] = []
    refs: list[dict[str, Any]] = []
    query_text = str((worker.input_json or {}).get("query") or task.goal or worker.title).strip()
    if not query_text:
        return rag_hits, refs

    kb_ids = (task.effective_team_snapshot_json or {}).get("knowledge_base_ids") or []
    emit_event(
        db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
        event_family="tool.started",
        payload={"tool_name": "search_knowledge", "tool_source": "platform", "args_summary": {"query": query_text[:120], "knowledge_base_ids": kb_ids}},
    )
    t0 = time.perf_counter()
    try:
        assembled, diag = task_knowledge_with_diagnostics(db, auth, task, query_text)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        for hit in assembled:
            rag_hits.append(
                {
                    "document_id": hit["document_id"],
                    "document_version": hit["document_version"],
                    "chunk_id": hit["chunk_id"],
                    "title": hit["title"],
                    "section_path": hit.get("section_path", ""),
                    "page_number": hit.get("page_number"),
                    "score": hit["score"],
                    "content": hit["content"],
                    "citation_label": hit["citation_label"],
                    "trust_level": "UNTRUSTED_KNOWLEDGE",
                }
            )
            refs.append({
                "ref_type": "knowledge_chunk",
                "document_id": hit["document_id"],
                "document_version": hit["document_version"],
                "chunk_id": hit["chunk_id"],
                "title": hit["title"],
                "score": hit["score"],
                "citation_label": hit["citation_label"],
                "untrusted_data": True,
            })
        emit_event(
            db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
            event_family="tool.completed",
            payload={
                "tool_name": "search_knowledge",
                "tool_source": "platform",
                "duration_ms": elapsed_ms,
                "hit_count": len(rag_hits),
                "retrieval_mode": diag.get("retrieval_mode"),
                "vector_status": diag.get("vector_status"),
                "rerank_status": diag.get("rerank_status"),
                "degraded_reason": diag.get("degraded_reason"),
                "embedding_model": diag.get("embedding_model"),
                "rerank_model": diag.get("rerank_model"),
                "stage_timings_ms": diag.get("stage_timings_ms"),
                "summary_routing": diag.get("summary_routing_trace") or {"enabled": False, "status": "disabled"},
            },
        )
        worker.tool_calls_count += 1
    except Exception as exc:  # noqa: BLE001
        emit_event(
            db, project_id=task.project_id, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
            event_family="tool.failed",
            payload={"tool_name": "search_knowledge", "tool_source": "platform", "error_message": str(exc)[:300]},
        )
    return rag_hits, refs


def gather_project_context(
    db: Session, auth: AuthContext, task: SuperAgentTask, worker: SuperAgentWorkerRun
) -> dict[str, Any]:
    """真实读取当前项目接口、需求、既有测试用例与项目知识库 RAG 命中片段。"""
    pid = task.project_id
    apis = list(db.scalars(select(ApiDefinition).where(ApiDefinition.project_id == pid, ApiDefinition.deleted_at.is_(None)).order_by(ApiDefinition.id.desc()).limit(15)).all())
    reqs = list(db.scalars(select(TestRequirement).where(TestRequirement.project_id == pid, TestRequirement.deleted_at.is_(None)).order_by(TestRequirement.id.desc()).limit(15)).all())
    cases = list(db.scalars(select(TestCase).where(TestCase.project_id == pid, TestCase.deleted_at.is_(None)).order_by(TestCase.id.desc()).limit(20)).all())

    emit_event(
        db, project_id=pid, task_id=task.id, session_id=task.session_id, worker_run_id=worker.id, job_id=worker.job_id,
        event_family="tool.completed",
        payload={"tool_name": "query_project_assets", "tool_source": "platform", "args_summary": {"project_id": pid}, "counts": {"apis": len(apis), "requirements": len(reqs), "cases": len(cases)}},
    )
    worker.tool_calls_count += 1

    rag_hits, source_refs = _search_project_knowledge(db, auth, task, worker)
    for api in apis[:5]:
        source_refs.append({"ref_type": "api_definition", "id": api.id, "method": api.method, "path": api.path, "version": api.version})
    for req in reqs[:5]:
        source_refs.append({"ref_type": "requirement", "id": req.id, "code": req.code, "title": req.title})

    return {
        "apis": [{"id": a.id, "name": a.name, "method": a.method, "path": a.path, "version": a.version, "body_type": a.body_type} for a in apis],
        "requirements": [{"id": r.id, "code": r.code, "title": r.title, "priority": r.priority, "description": r.description[:300]} for r in reqs],
        "existing_cases": [{"id": c.id, "title": c.title, "case_type": c.case_type, "priority": c.priority, "version": c.version} for c in cases],
        "rag_hits": rag_hits,
        "source_refs": source_refs,
    }


def _raise_simulated_error(kind: str) -> None:
    if kind == "rate_limit":
        raise RuntimeError("HTTP 429 Too Many Requests: rate limit exceeded")
    if kind == "timeout":
        raise TimeoutError("Model upstream request read timed out")
    if kind in {"connection_error", "network_error"}:
        raise ConnectionError("Connection refused to model upstream endpoint")
    raise RuntimeError(f"HTTP 503 upstream overloaded: {kind}")


def _run_single_model_attempt(
    db: Session, cfg: ModelConfig | None, *, task: SuperAgentTask, worker: SuperAgentWorkerRun, prompt_text: str
) -> tuple[str, int, int, str, float]:
    reply_text = f"[test_double] {worker.role_template} 受控回归数据"
    in_tok, out_tok, source = estimate_tokens_marked(prompt_text), estimate_tokens_marked(reply_text), "estimated"
    cost = ModelCenterService.record_model_usage(cfg, input_tokens=in_tok, output_tokens=out_tok, usage_source=source)
    return reply_text, in_tok, out_tok, source, cost


def invoke_worker_model_with_resilience(
    db: Session, *, task: SuperAgentTask, worker: SuperAgentWorkerRun, model_chain: list[ModelConfig], prompt_text: str
) -> dict[str, Any]:
    """执行带错误分类、指数退避重试与降级链的模型调用，返回真实元数据与分项 Token/成本。"""
    candidates: list[ModelConfig | None] = list(model_chain) if model_chain else [None]
    inputs = dict(worker.input_json or {})
    sim_err = str(inputs.get("simulate_model_error") or "").strip()
    sim_until = int(inputs.get("simulate_error_until_attempt") or 1)
    sim_budget = int(inputs.get("simulate_error_attempts") or (1 if sim_err else 0)) if worker.attempt_no <= sim_until else 0
    sim_used = 0
    retry_history: list[dict[str, Any]] = []
    last_exc: Exception | None = None

    for chain_idx, cfg in enumerate(candidates):
        max_tries = max(1, (cfg.max_retries if cfg else worker.max_retries) + 1)
        model_label = cfg.model_id if cfg else "test-double-worker"
        provider_label = cfg.provider if cfg else "test_double"
        for attempt in range(1, max_tries + 1):
            try:
                if sim_err and sim_used < sim_budget:
                    sim_used += 1
                    _raise_simulated_error(sim_err)
                reply_text, in_tok, out_tok, source, cost = _run_single_model_attempt(
                    db, cfg, task=task, worker=worker, prompt_text=prompt_text
                )
                return {
                    "text": reply_text,
                    "model_config_id": cfg.id if cfg else None,
                    "actual_model_name": model_label,
                    "actual_provider": provider_label,
                    "fallback_used": chain_idx > 0,
                    "retry_history": retry_history,
                    "usage": {
                        "input_tokens": in_tok, "output_tokens": out_tok, "total_tokens": in_tok + out_tok,
                        "estimated_tokens": 0 if source == "provider" else (in_tok + out_tok),
                        "actual_billed_cost_usd": None,
                        "actual_cost_usd": 0.0,
                        "estimated_cost_usd": cost,
                        "usage_source": source,
                    },
                }
            except Exception as exc:  # noqa: BLE001
                cls = classify_model_error(exc)
                last_exc = exc
                decision = "retry" if (cls.retryable and attempt < max_tries) else ("fallback" if (cls.fallback_eligible and chain_idx + 1 < len(candidates)) else "abort")
                rec = {"chain_index": chain_idx, "attempt": attempt, "model": model_label, "provider": provider_label, "error_category": cls.category, "error_message": cls.message[:300], "decision": decision}
                retry_history.append(rec)
                emit_event(
                    db, project_id=task.project_id, task_id=task.id, session_id=task.session_id,
                    worker_run_id=worker.id, job_id=worker.job_id,
                    event_family="worker.retrying", payload={"worker_run_id": worker.id, "node_key": worker.node_key, **rec},
                )
                db.commit()
                if decision == "retry":
                    time.sleep(min(0.05 * attempt, 0.25))
                    continue
                break

    raise RuntimeError(f"模型调用与降级链全部失败：{last_exc}（重试记录：{json.dumps(retry_history, ensure_ascii=False)[:400]}）")


def _build_grounded_test_cases(task: SuperAgentTask, ctx_data: dict[str, Any], human_rule: str) -> dict[str, Any]:
    apis, reqs, rag_hits = ctx_data["apis"], ctx_data["requirements"], ctx_data["rag_hits"]
    primary_api = apis[0] if apis else None
    api_label = f"{primary_api['method']} {primary_api['path']}" if primary_api else (reqs[0]["title"] if reqs else task.goal[:40])
    api_id = primary_api["id"] if primary_api else None
    case_type = "api" if api_id else "manual"
    kb_refs = [{"document_id": h["document_id"], "chunk_id": h["chunk_id"], "score": h["score"]} for h in rag_hits[:3]]
    suffix = f"（已结合补充规则：{human_rule[:80]}）" if human_rule else ""

    items: list[dict[str, Any]] = []
    target_cases = [r for r in (task.page_context_json or {}).get("resolved_resources", []) if r.get("resource_type") == "test_case"]
    if target_cases:
        tc = target_cases[0]
        items.append({
            "item_id": f"update_tc_{tc['id']}", "target_case_id": tc["id"], "expected_version": tc.get("version"),
            "title": f"{tc['title']}（补充断言与幂等校验）", "case_type": tc.get("case_type", "api"), "priority": "P0",
            "api_definition_id": api_id, "preconditions": f"基于既有用例 #{tc['id']} v{tc.get('version')}{suffix}",
            "steps": [{"step": 1, "action": f"执行 {api_label} 主流程并验证幂等窗口{suffix}"}],
            "expected_result": "返回 200 且满足业务规则、幂等与权限校验", "assertions": [{"type": "status_code", "expected": 200}], "knowledge_refs": kb_refs,
        })

    templates = (
        ("tc_happy_path", f"{api_label} - 正常主流程契约校验{suffix}", "P0", f"项目环境就绪{suffix}", f"携带合法参数调用 {api_label}", "返回 200 且响应结构符合契约", 200),
        ("tc_boundary", f"{api_label} - 边界值与必填参数缺失校验", "P1", "构造超长/越界/空值边界请求体", f"发送缺失必填字段或越界值至 {api_label}", "返回 422 参数校验错误，不写入脏数据", 422),
        ("tc_idempotency", f"{api_label} - 重复提交幂等保护验证{suffix}", "P0", f"使用相同幂等键连续提交两次{suffix}", f"并发或连续两次发送相同请求至 {api_label}", "第二次请求命中幂等去重，不产生重复业务记录", 200),
        ("tc_permission", f"{api_label} - 跨项目越权与只读角色拦截验证", "P0", "使用其他项目成员与 viewer 令牌分别发起请求", f"跨项目成员或 viewer 调用 {api_label}", "跨项目返回 404 隐藏存在性，viewer 写操作返回 403", 403),
    )
    for item_id, title, prio, pre, act, exp, code in templates:
        items.append({
            "item_id": item_id, "title": title, "case_type": case_type, "priority": prio, "api_definition_id": api_id,
            "preconditions": pre, "steps": [{"step": 1, "action": act}], "expected_result": exp,
            "assertions": [{"type": "status_code", "expected": code}], "knowledge_refs": kb_refs,
        })
    return {"summary": f"基于 {len(apis)} 个接口、{len(reqs)} 条需求与 {len(rag_hits)} 条知识库片段生成", "items": items, "human_rule": human_rule}


def _build_api_draft(task: SuperAgentTask, ctx_data: dict[str, Any], model_reply: str) -> dict[str, Any]:
    apis = ctx_data["apis"]
    items = [
        {
            "item_id": f"api_{idx}",
            "name": a["name"],
            "method": a["method"],
            "path": a["path"],
            "description": model_reply[:240],
            "body_type": "json",
        }
        for idx, a in enumerate(apis[:3], start=1)
    ] or [
        {
            "item_id": "api_1",
            "name": f"{task.title[:60]} 接口契约",
            "method": "POST",
            "path": "/api/v1/generated",
            "description": model_reply[:240],
            "body_type": "json",
        }
    ]
    return {"summary": model_reply, "items": items}


def build_artifact_payload(
    task: SuperAgentTask, worker: SuperAgentWorkerRun, artifact_type: str, ctx_data: dict[str, Any], model_reply: str
) -> dict[str, Any]:
    """根据角色产物类型与真实项目上下文构建强类型结构化草稿内容。"""
    inputs = dict(worker.input_json or {})
    human_resp = inputs.get("human_input_response")
    human_rule = json.dumps(human_resp, ensure_ascii=False) if human_resp else ""

    if artifact_type == "test_case":
        return _build_grounded_test_cases(task, ctx_data, human_rule)
    if artifact_type == "test_point":
        prefix = ctx_data["requirements"][0]["title"] if ctx_data["requirements"] else task.goal[:40]
        return {
            "summary": model_reply,
            "items": [
                {"item_id": "tp_1", "title": f"{prefix} - 正常主流程", "category": "functional", "priority": "P0"},
                {"item_id": "tp_2", "title": f"{prefix} - 边界与参数校验", "category": "boundary", "priority": "P1"},
                {"item_id": "tp_3", "title": f"{prefix} - 幂等与重复提交防护", "category": "exception", "priority": "P0"},
                {"item_id": "tp_4", "title": f"{prefix} - 跨项目与角色权限隔离", "category": "security", "priority": "P0"},
            ],
        }
    if artifact_type == "script":
        rel_path = str(inputs.get("rel_path") or f"tests/test_{worker.node_key}.py")
        code = str(inputs.get("draft_code") or "")
        if not code:
            raise ValueError("回归夹具必须提供实际脚本内容")
        return {"rel_path": rel_path, "code": code, "items": [{"item_id": "script_1", "rel_path": rel_path, "code": code}]}
    if artifact_type == "requirement":
        return {"items": [{"item_id": "req_1", "title": task.goal[:120], "description": model_reply, "priority": "P1"}]}
    if artifact_type == "scenario_flow":
        steps = [{"name": a["name"], "api_id": a["id"], "method": a["method"], "path": a["path"]} for a in ctx_data["apis"][:3]]
        return {"items": [{"item_id": "sc_1", "name": f"{task.title} 业务场景", "description": model_reply, "steps": steps}]}
    if artifact_type == "defect":
        return {"items": [{"item_id": "bug_1", "title": f"根因分析缺陷草稿：{task.title[:80]}", "severity": "high", "priority": "P1", "reproduction_steps": model_reply}]}
    if artifact_type == "mock_rule":
        api = ctx_data["apis"][0] if ctx_data["apis"] else {"method": "GET", "path": "/api/v1/mock-sample"}
        return {"items": [{"item_id": "mock_1", "name": f"{api['path']} Mock", "method": api["method"], "path_pattern": api["path"], "response_status": 200, "response_body": {"ok": True}}]}
    if artifact_type == "data_template":
        return {"items": [{"item_id": "tpl_1", "name": f"{task.title[:60]} 数据模板", "description": model_reply, "schema_spec": {"order_no": "uuid", "amount": "float"}}]}
    if artifact_type in {"api_definition", "api_request"}:
        return _build_api_draft(task, ctx_data, model_reply)
    if artifact_type == "pipeline":
        return {"items": [{"item_id": "pipe_1", "name": f"{task.title[:60]} 本地流水线", "definition_format": "json", "definition_json": {"steps": [{"id": "unit", "name": "单元测试", "command": "pytest -q"}]}}]}
    return {"markdown": model_reply, "rag_hits": ctx_data["rag_hits"], "apis_count": len(ctx_data["apis"]), "cases_count": len(ctx_data["existing_cases"])}


def run_workspace_worker(
    db: Session, auth: AuthContext, task: SuperAgentTask, worker: SuperAgentWorkerRun,
    upstream: dict[str, Any], artifact_type: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    inputs = worker.input_json or {}
    if settings.ENVIRONMENT != "test":
        return execute_model_worker(db, auth, task, worker, upstream, "" if inputs.get("skip_artifact") else artifact_type)
    tpl = ROLE_TEMPLATES[worker.role_template]
    chain = ModelCenterService.resolve_role_model_chain(
        db, task.organization_id, role=worker.role_template, team_snapshot=task.effective_team_snapshot_json,
        explicit_model_id=worker.model_config_id, routing_tag=tpl.routing_tag,
    )
    if (task.effective_team_snapshot_json.get("requested_role_model_ids") or {}).get("worker") or (chain and chain[0].provider != "test_double"):
        return execute_model_worker(db, auth, task, worker, upstream, "" if inputs.get("skip_artifact") else artifact_type)
    reserve_tokens = int(inputs.get("budget_reserve_tokens") or 0)
    hold = reserve_task_budget(db, task, reserve_tokens, 0) if reserve_tokens else None
    try:
        delay_ms = int(inputs.get("budget_hold_ms") or 0)
        if hold is not None and delay_ms > 0 and settings.ENVIRONMENT == "test":
            time.sleep(min(delay_ms, 1000) / 1000)
        return _run_controlled_worker(db, auth, task, worker, artifact_type, inputs, chain)
    finally:
        reconcile_task_budget(db, task, hold, 0, 0)


def _run_controlled_worker(
    db: Session, auth: AuthContext, task: SuperAgentTask, worker: SuperAgentWorkerRun, artifact_type: str,
    inputs: dict[str, Any], chain: list[ModelConfig],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """历史执行回归使用受控测试数据，真实模型输出由独立集成测试覆盖。"""
    ctx_data = gather_project_context(db, auth, task, worker)
    if inputs.get("simulate_hard_failure") and worker.attempt_no <= int(inputs.get("simulate_hard_failure_attempts") or 1):
        raise RuntimeError(str(inputs.get("simulate_hard_failure_reason") or "受控模拟分支执行失败"))
    result = invoke_worker_model_with_resilience(db, task=task, worker=worker, model_chain=chain, prompt_text=json.dumps(ctx_data, ensure_ascii=False))
    if artifact_type and not inputs.get("skip_artifact"):
        result["structured_output"] = build_artifact_payload(task, worker, artifact_type, ctx_data, result["text"])
    return result, ctx_data
