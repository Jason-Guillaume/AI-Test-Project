"""知识中心 V2 生产路径集成测试：预算强制执行与全量范围语义（IT01–IT07）。"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.execution.engine import ExecutionContext, execution_engine
from app.modules.execution.models import Job
from app.modules.knowledge.models import KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.budget import (
    SummaryBudgetExceededError,
    SummaryBudgetLedger,
    SummaryBudgetPolicy,
)
from app.modules.knowledge.summaries.jobs import enqueue_summary_job, set_summary_llm_adapter
from app.modules.knowledge.summaries.model_binding import (
    SummaryLLMError,
    call_summary_llm,
    resolve_effective_summary_model,
)
from app.modules.knowledge.summaries.review import review_summary
from app.modules.knowledge.summaries.schemas import SummaryJobCreateRequest
from app.modules.knowledge.summaries.worker import handle_knowledge_summary_job
from tests.knowledge.integration_helpers import (
    add_doc_with_sections,
    bulk_add_docs,
    insert_chat_model,
    login_headers,
    make_block,
    make_counting_adapter,
    seed_project_env,
)


def test_budget_cap_http_enqueue_to_worker_and_job_status(client: TestClient) -> None:
    """IT01：HTTP 入队 -> 持久化 Job -> 真实 worker -> 计数适配器；max_calls=1 阻断第二次调用并持久化预算。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(make_counting_adapter(calls))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-budget-http", summary_config={"max_calls": 1})
            insert_chat_model(db, org_id=env["org_id"])
            doc, _ = add_doc_with_sections(
                db, project_id=env["project_id"], kb_id=env["kb_id"], title="订单风控与结算规范",
                sections=[
                    ("sec_alpha", "库存校验", [make_block("b-a", "下单前必须校验库存余量且单笔不超过 99 件。")]),
                    ("sec_beta", "超时取消", [make_block("b-b", "支付超时 15 分钟自动取消订单并释放库存。")]),
                ],
            )
            doc_id = doc.id

        headers = login_headers(client, env["username"])
        payload = {
            "scope_type": "document", "knowledge_base_id": env["kb_id"],
            "document_id": doc_id, "allow_extractive_fallback": False,
        }
        resp = client.post(
            f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs", headers=headers, json=payload
        )
        assert resp.status_code == 201, resp.text
        job_id = resp.json()["job_id"]
        execution_engine.wait_idle(timeout=15.0)

        assert len(calls) == 1, f"max_calls=1 应阻断第二次出站调用，实际调用 {len(calls)} 次"
        st = client.get(f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{job_id}", headers=headers)
        assert st.status_code == 200
        body = st.json()
        assert body["budget"]["usage"].get("calls") == 1
        assert body["budget"]["usage"]["limits"]["max_calls"] == 1
        assert body["budget"].get("budget_exceeded") is True
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            assert job is not None and int((job.usage_json or {}).get("calls") or 0) == 1
    finally:
        set_summary_llm_adapter(None)


def test_shared_budget_ledger_across_scopes_and_fail_closed() -> None:
    """IT02：多作用域共享任务级账本；生产模式缺少 budget_ledger 时 fail-closed 零出站调用。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(make_counting_adapter(calls))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-shared-ledger", summary_config={"max_calls": 2})
            insert_chat_model(db, org_id=env["org_id"])
            bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=3, prefix="共享预算文档")
            binding = resolve_effective_summary_model(db, env["org_id"])

            with pytest.raises(SummaryBudgetExceededError) as exc_info:
                call_summary_llm(
                    binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] 校验账本强制要求",
                    adapter=make_counting_adapter(calls), budget_ledger=None, require_budget_ledger=True,
                )
            assert exc_info.value.limit_kind == "missing_ledger" and len(calls) == 0

            base_req = SummaryJobCreateRequest(
                scope_type="base", knowledge_base_id=env["kb_id"], allow_extractive_fallback=False
            )
            enqueue_summary_job(db, env["auth"], env["project_id"], base_req, auto_dispatch=False)

        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=15.0)
        assert len(calls) <= 2, f"base 作用域共享账本 max_calls=2，实际调用 {len(calls)} 次"
    finally:
        set_summary_llm_adapter(None)


def test_budget_hydrates_on_restart_uncertain_usage_and_unknown_pricing(client: TestClient) -> None:
    """IT03：重启续跑不重置预算、缺失用量按保守预留记 uncertain、未知定价配费用上限阻断付费调用。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(make_counting_adapter(calls, omit_usage=True))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-hydrate-budget", summary_config={"max_calls": 1})
            insert_chat_model(db, org_id=env["org_id"])
            doc, _ = add_doc_with_sections(
                db, project_id=env["project_id"], kb_id=env["kb_id"], title="预算补水测试文档",
                sections=[
                    ("s_a", "章节甲", [make_block("ba", "订单支付必须校验防重放签名。")]),
                    ("s_b", "章节乙", [make_block("bb", "退款申请须经过幂等状态机校验。")]),
                ],
            )
            job_out = enqueue_summary_job(
                db, env["auth"], env["project_id"],
                SummaryJobCreateRequest(
                    scope_type="document", knowledge_base_id=env["kb_id"],
                    document_id=doc.id, allow_extractive_fallback=False,
                ),
                auto_dispatch=False,
            )
            job_id = job_out.job_id

        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=15.0)
        assert len(calls) == 1

        with SessionLocal() as db:
            job = db.get(Job, job_id)
            row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_id))
            assert job is not None and row is not None
            assert (job.usage_json or {}).get("usage_uncertain") is True
            assert int((job.usage_json or {}).get("calls") or 0) == 1
            row.generation_status, row.is_current, job.status = "queued", False, "running"
            db.commit()

        ctx = ExecutionContext(execution_engine, job_id, env["project_id"], 120, 60, worker_id="restart-w")
        handle_knowledge_summary_job(job_id, ctx)
        assert len(calls) == 1, f"重启续跑应从 Job.usage_json 补水预算，不应重置；总调用={len(calls)}"

        with SessionLocal() as db:
            env_u = seed_project_env(db, slug="it-unknown-price", summary_config={"max_cost_usd": 0.5, "max_calls": 5})
            insert_chat_model(
                db, org_id=env_u["org_id"], name="未知定价模型",
                input_price=0.0, output_price=0.0, pricing_status="unknown",
            )
            doc_u, _ = add_doc_with_sections(
                db, project_id=env_u["project_id"], kb_id=env_u["kb_id"], title="未知定价阻断文档",
                sections=[("s_u", "条款", [make_block("bu", "定价未知时严禁伪造零费用。")])],
            )
            doc_u_id = doc_u.id

        calls_before = len(calls)
        resp = client.post(
            f"/api/v1/projects/{env_u['project_id']}/knowledge/summary-jobs",
            headers=login_headers(client, env_u["username"]),
            json={
                "scope_type": "document", "knowledge_base_id": env_u["kb_id"],
                "document_id": doc_u_id, "allow_extractive_fallback": False,
            },
        )
        assert resp.status_code == 429, f"未知定价配费用上限应阻断入队，实际 {resp.status_code} {resp.text}"
        assert len(calls) == calls_before
    finally:
        set_summary_llm_adapter(None)


def test_oversized_input_permanent_error_no_retry_and_wall_clock_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    """IT04：超大输入传输前阻断、401 永久错误不重试、墙钟上限阻断后续调用。"""
    with SessionLocal() as db:
        env = seed_project_env(db, slug="it-guards")
        insert_chat_model(db, org_id=env["org_id"], provider="openai")
        binding = resolve_effective_summary_model(db, env["org_id"])

    transport_calls = 0

    def _never_called(*_a: Any, **_kw: Any) -> tuple[str, dict[str, Any]]:
        nonlocal transport_calls
        transport_calls += 1
        return "{}", {}

    tight = SummaryBudgetLedger(SummaryBudgetPolicy(max_input_tokens=500, max_output_tokens=256, max_calls=5))
    with pytest.raises(SummaryBudgetExceededError) as over_err:
        call_summary_llm(
            binding, system_prompt="系统提示", user_prompt="超长业务需求内容。" * 600,
            adapter=_never_called, budget_ledger=tight, require_budget_ledger=True,
        )
    assert over_err.value.limit_kind == "input_tokens" and transport_calls == 0

    http_attempts = 0

    class _FakeClient:
        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def post(self, url: str, **_kw: Any) -> httpx.Response:
            nonlocal http_attempts
            http_attempts += 1
            err_body = {"error": {"message": "invalid_api_key"}}
            return httpx.Response(401, json=err_body, request=httpx.Request("POST", url))

    monkeypatch.setattr(
        "app.modules.knowledge.summaries.model_binding.build_guarded_client", lambda **_kw: _FakeClient()
    )
    retry_ledger = SummaryBudgetLedger(SummaryBudgetPolicy(max_calls=5, max_retries=3))
    with pytest.raises(SummaryLLMError) as auth_err:
        call_summary_llm(
            binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] 短文本",
            budget_ledger=retry_ledger, require_budget_ledger=True, sleep_fn=lambda _s: None,
        )
    assert auth_err.value.failure_category == "auth_error" and http_attempts == 1

    now = [100.0]
    wall_policy = SummaryBudgetPolicy(max_calls=5, max_wall_clock_seconds=10.0)
    wall_ledger = SummaryBudgetLedger(wall_policy, clock=lambda: now[0])
    now[0] = 112.0
    with pytest.raises(SummaryBudgetExceededError) as wall_err:
        call_summary_llm(
            binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] 墙钟超时测试",
            adapter=_never_called, budget_ledger=wall_ledger, require_budget_ledger=True,
        )
    assert wall_err.value.limit_kind == "wall_clock" and transport_calls == 0


def test_large_corpus_batch_cap_retains_full_manifest_and_partial_status(client: TestClient) -> None:
    """IT05：305 篇文档 + 批上限 20，真实 API 与 worker 落库保留全量 305 成员且首次发布为 partial。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(make_counting_adapter(calls))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-corpus-cap", summary_config={"max_calls": 80})
            insert_chat_model(db, org_id=env["org_id"])
            bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=305, prefix="海量规范")

        resp = client.post(
            f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs",
            headers=login_headers(client, env["username"]),
            json={
                "scope_type": "base", "knowledge_base_id": env["kb_id"],
                "max_batch_documents": 20, "allow_extractive_fallback": False,
            },
        )
        assert resp.status_code == 201, resp.text
        execution_engine.wait_idle(timeout=30.0)

        with SessionLocal() as db:
            summary = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == env["project_id"],
                    KnowledgeSummary.scope_type == "base",
                    KnowledgeSummary.is_current.is_(True),
                )
            )
            assert summary is not None
            manifest = summary.source_manifest_json or {}
            assert len(manifest.get("all_members") or []) == 305
            assert manifest.get("total_authorized") == 305
            assert summary.coverage_total == 305 and summary.coverage_processed == 20
            assert summary.generation_status == "partial"
    finally:
        set_summary_llm_adapter(None)


def test_preview_then_drift_returns_conflict_on_expected_manifest_digest(client: TestClient) -> None:
    """IT06：预览获取 manifest_digest -> 新增文档 -> 携带 expected_manifest_digest 提交必须返回 409。"""
    with SessionLocal() as db:
        env = seed_project_env(db, slug="it-drift-check")
        insert_chat_model(db, org_id=env["org_id"])
        bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=2, prefix="漂移测试")

    headers = login_headers(client, env["username"])
    prev = client.post(
        f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/preview",
        headers=headers, json={"scope_type": "base", "knowledge_base_id": env["kb_id"]},
    )
    assert prev.status_code == 200
    digest = prev.json()["manifest_digest"]

    with SessionLocal() as db:
        bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=1, prefix="新增漂移文档")

    submit = client.post(
        f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs", headers=headers,
        json={"scope_type": "base", "knowledge_base_id": env["kb_id"], "expected_manifest_digest": digest},
    )
    assert submit.status_code == 409 and "MANIFEST_DIGEST_MISMATCH" in str(submit.json())


def test_child_summary_reuse_bound_to_exact_revision_and_blocks_rejected_stale() -> None:
    """IT07：被驳回或软删除的文档子摘要绝不可被聚合摘要静默复用或越过围栏发布。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(make_counting_adapter(calls))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-child-bind", summary_config={"max_calls": 20})
            insert_chat_model(db, org_id=env["org_id"])
            doc_a, _ = add_doc_with_sections(
                db, project_id=env["project_id"], kb_id=env["kb_id"], title="子摘要绑定文档A",
                sections=[("sa", "条款A", [make_block("ba", "接口必须校验用户租户隔离。")])],
            )
            doc_b, _ = add_doc_with_sections(
                db, project_id=env["project_id"], kb_id=env["kb_id"], title="子摘要绑定文档B",
                sections=[("sb", "条款B", [make_block("bb", "敏感字段落库前必须加密脱敏。")])],
            )
            doc_a_id, doc_b_id = doc_a.id, doc_b.id
            enqueue_summary_job(
                db, env["auth"], env["project_id"],
                SummaryJobCreateRequest(
                    scope_type="document", knowledge_base_id=env["kb_id"],
                    document_id=doc_a_id, allow_extractive_fallback=False,
                ),
                auto_dispatch=False,
            )

        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=15.0)
        calls_after_a = len(calls)

        with SessionLocal() as db:
            doc_a_sum = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.document_id == doc_a_id, KnowledgeSummary.is_current.is_(True)
                )
            )
            assert doc_a_sum is not None
            review_summary(
                db, env["auth"], env["project_id"], doc_a_sum.id, decision="rejected",
                comment="禁止聚合复用", expected_review_revision=doc_a_sum.review_revision,
            )
            base_req = SummaryJobCreateRequest(
                scope_type="base", knowledge_base_id=env["kb_id"], allow_extractive_fallback=False
            )
            enqueue_summary_job(db, env["auth"], env["project_id"], base_req, auto_dispatch=False)

        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=15.0)
        assert len(calls) - calls_after_a >= 3

        def _soft_delete_on_call(call_no: int, _p: str) -> None:
            if call_no == len(calls):
                with SessionLocal() as inner:
                    target = inner.get(KnowledgeDocument, doc_b_id)
                    if target is not None and target.deleted_at is None:
                        target.deleted_at = datetime.now(UTC)
                        inner.commit()

        set_summary_llm_adapter(make_counting_adapter(calls, on_call=_soft_delete_on_call))
        with SessionLocal() as db:
            prev_base = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == env["project_id"],
                    KnowledgeSummary.scope_type == "base",
                    KnowledgeSummary.is_current.is_(True),
                )
            )
            prev_base_id = prev_base.id if prev_base else None
            job_del = enqueue_summary_job(
                db, env["auth"], env["project_id"],
                SummaryJobCreateRequest(
                    scope_type="base", knowledge_base_id=env["kb_id"],
                    force_regenerate=True, allow_extractive_fallback=False,
                ),
                auto_dispatch=False,
            )

        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=15.0)
        with SessionLocal() as db:
            stale_row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_del.job_id))
            assert stale_row is not None and stale_row.is_current is False and stale_row.generation_status == "stale"
            cur_base = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == env["project_id"],
                    KnowledgeSummary.scope_type == "base",
                    KnowledgeSummary.is_current.is_(True),
                )
            )
            assert cur_base is not None and cur_base.id == prev_base_id
    finally:
        set_summary_llm_adapter(None)
