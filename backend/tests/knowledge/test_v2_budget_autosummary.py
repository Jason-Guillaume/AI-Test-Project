"""知识中心 V2 加固测试：集中式预算账本、模型调用韧性与提交后自动摘要调度（K07 / K10）。"""
from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.security import hash_password
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.knowledge.document_lifecycle import create_document, update_document
from app.modules.knowledge.kb_ops import update_knowledge_base
from app.modules.knowledge.model_lookup import ModelConfigRecord
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.schemas import (
    KnowledgeBaseUpdate,
    KnowledgeDocCreate,
    KnowledgeDocUpdate,
    SummaryConfig,
)
from app.modules.knowledge.summaries.auto_scheduler import (
    build_auto_summary_idempotency_key,
    schedule_auto_summary_after_commit,
)
from app.modules.knowledge.summaries.budget import (
    SummaryBudgetExceededError,
    SummaryBudgetLedger,
    SummaryBudgetPolicy,
    plan_budget,
)
from app.modules.knowledge.summaries.model_binding import (
    SummaryLLMError,
    SummaryModelBinding,
    SummaryModelUnavailableError,
    call_summary_llm,
    ensure_summary_model_available,
    resolve_effective_summary_model,
    verify_binding_active,
)
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember, User


def _seed_org_project_kb(db: Any, *, auto_summarize: bool = False) -> dict[str, Any]:
    """初始化隔离组织、测试人员、项目与知识库。"""
    org = Organization(name="预算与自动摘要测试组织", slug="budget-auto-org")
    db.add(org)
    db.flush()
    tester = User(
        username="budget_tester",
        email="budget_tester@example.com",
        full_name="预算测试员",
        password_hash=hash_password("Pass1234!"),
        is_active=True,
        is_admin=False,
    )
    db.add(tester)
    db.flush()
    db.add(OrganizationMember(organization_id=org.id, user_id=tester.id, role="member"))
    project = Project(organization_id=org.id, name="V2 加固项目", key="KCV2B")
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=tester.id, role="tester"))
    kb = KnowledgeBase(
        project_id=project.id,
        name="自动摘要测试库",
        category="requirement",
        summary_config_json=SummaryConfig(auto_summarize=auto_summarize).model_dump(),
    )
    db.add(kb)
    db.commit()
    return {
        "org_id": org.id,
        "project_id": project.id,
        "kb_id": kb.id,
        "user_id": tester.id,
        "auth": AuthContext(user_id=tester.id, username=tester.username, is_admin=False),
    }


def _insert_chat_model(
    db: Any,
    *,
    org_id: int,
    name: str = "测试对话模型",
    provider: str = "test_double",
    is_active: bool = True,
    is_default: bool = True,
) -> int:
    res = db.execute(
        sa.text(
            """
            INSERT INTO model_configs (
                organization_id, name, provider, model_kind, base_url, model_id,
                encrypted_api_key, masked_api_key,
                supports_streaming, supports_tool_calling, supports_structured_output,
                context_window, max_output_tokens, temperature, top_p, max_tokens,
                timeout_seconds, max_retries, routing_tags,
                input_price_per_1k, output_price_per_1k, pricing_status,
                total_input_tokens, total_output_tokens, total_tokens_used,
                estimated_tokens_used, total_cost_usd, estimated_cost_usd,
                capability_probe_json, last_health_status, is_default, is_active,
                created_at, updated_at
            ) VALUES (
                :org_id, :name, :provider, 'chat', 'https://example.test/v1', 'chat-v2',
                '', '未配置',
                true, true, true,
                8192, 4096, 0.2, 1.0, 2048,
                30, 1, '[]'::jsonb,
                0.0, 0.0, 'free',
                0, 0, 0,
                0, 0.0, 0.0,
                '{}'::jsonb, 'healthy', :is_default, :is_active,
                NOW(), NOW()
            ) RETURNING id
            """
        ),
        {"org_id": org_id, "name": name, "provider": provider, "is_default": is_default, "is_active": is_active},
    )
    mid = int(res.scalar_one())
    db.commit()
    return mid


def _make_remote_binding(
    *,
    provider: str = "openai",
    model_id: str = "gpt-test",
    capability_probe_json: dict[str, Any] | None = None,
    max_retries: int = 2,
) -> SummaryModelBinding:
    cfg = ModelConfigRecord(
        id=901,
        organization_id=1,
        name="受控测试模型",
        provider=provider,
        model_kind="chat",
        base_url="https://mock-llm.internal/v1",
        model_id=model_id,
        encrypted_api_key="",
        timeout_seconds=10,
        max_retries=max_retries,
        is_active=True,
        capability_probe_json=capability_probe_json or {},
    )
    return SummaryModelBinding(available=True, source="override", config=cfg, fingerprint="chat:mock901")


def _count_summary_jobs(db: Any, project_id: int) -> list[Job]:
    return list(
        db.scalars(
            select(Job)
            .where(Job.project_id == project_id, Job.job_type == "knowledge_summary")
            .order_by(Job.id.asc())
        ).all()
    )


def test_ac15_budget_exhaustion_concurrency_uncertain_and_unknown_pricing() -> None:
    """AC15：验证预算超限阻断、并发原子预留、超时不确定保留保守预留及未知定价不伪造 0 费用。"""
    # 1. 未知定价 -> cost_known=False 且 estimated_cost_usd=None（严禁伪造 0）
    unknown_policy = SummaryBudgetPolicy(
        max_input_tokens=4000, max_output_tokens=2000, max_total_tokens=5000, max_calls=5, max_retries=1
    )
    plan_unknown = plan_budget(unknown_policy, source_chars=2000, partition_count=2, reduction_calls=1)
    assert plan_unknown["cost_known"] is False
    assert plan_unknown["estimated_cost_usd"] is None
    assert plan_unknown["planned_calls"] == 3
    assert plan_unknown["max_calls_with_retries"] == 6

    # 2. 已知定价 -> 精确计算费用并执行费用上限校验
    priced_policy = SummaryBudgetPolicy(
        max_input_tokens=10_000,
        max_output_tokens=10_000,
        max_total_tokens=20_000,
        max_calls=10,
        max_cost_usd=0.05,
        input_cost_per_1k_usd=0.01,
        output_cost_per_1k_usd=0.02,
    )
    plan_priced = plan_budget(priced_policy, source_chars=1000, partition_count=1)
    assert plan_priced["cost_known"] is True
    assert plan_priced["estimated_cost_usd"] is not None and plan_priced["estimated_cost_usd"] > 0

    priced_ledger = SummaryBudgetLedger(priced_policy)
    r_ok = priced_ledger.reserve(1000, 1000)  # 0.01 + 0.02 = 0.03 <= 0.05
    priced_ledger.reconcile(r_ok, {"prompt_tokens": 1000, "completion_tokens": 1000})
    with pytest.raises(SummaryBudgetExceededError) as cost_err:
        priced_ledger.reserve(1000, 1000)  # 累计 0.06 > 0.05
    assert cost_err.value.limit_kind == "cost_usd"

    # 3. 墙钟超时阻断
    now_holder = [100.0]
    clock_ledger = SummaryBudgetLedger(
        SummaryBudgetPolicy(max_wall_clock_seconds=10.0), clock=lambda: now_holder[0]
    )
    now_holder[0] = 112.0
    with pytest.raises(SummaryBudgetExceededError) as wall_err:
        clock_ledger.reserve(100, 100)
    assert wall_err.value.limit_kind == "wall_clock"

    # 4. 超时或上游缺失用量 -> 保留保守预留并标记 usage_uncertain=True
    uncertain_ledger = SummaryBudgetLedger(unknown_policy)
    r_timeout = uncertain_ledger.reserve(600, 300)
    uncertain_ledger.reconcile(r_timeout, None, uncertain=True)
    snap = uncertain_ledger.snapshot()
    assert snap["usage_uncertain"] is True
    assert snap["uncertain_calls"] == 1
    assert snap["input_tokens"] == 600
    assert snap["output_tokens"] == 300
    assert snap["cost_known"] is False
    assert snap["estimated_cost_usd"] is None

    # 5. 多线程并发原子预留：cap=3 时 12 线程同时抢占仅放行 3 次
    conc_ledger = SummaryBudgetLedger(SummaryBudgetPolicy(max_calls=3, max_input_tokens=50_000, max_output_tokens=50_000, max_total_tokens=100_000))
    barrier = threading.Barrier(12)

    def _try_reserve(_idx: int) -> bool:
        barrier.wait()
        try:
            conc_ledger.reserve(100, 50)
            return True
        except SummaryBudgetExceededError:
            return False

    with ThreadPoolExecutor(max_workers=12) as pool:
        admitted = sum(1 for ok in pool.map(_try_reserve, range(12)) if ok)
    assert admitted == 3
    assert conc_ledger.snapshot()["in_flight_calls"] == 3


class _MockHttpClient:
    """受控 HTTP 客户端测试替身，记录请求载荷并按序返回预设响应。"""

    def __init__(self, seq: list[httpx.Response], req_log: list[dict[str, Any]]) -> None:
        self._seq = seq
        self._req_log = req_log

    def __enter__(self) -> _MockHttpClient:
        return self

    def __exit__(self, *_args: Any) -> None:
        return None

    def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
        self._req_log.append({"url": url, "body": json})
        return self._seq.pop(0)


def test_ac16_retry_after_permanent_no_retry_fallback_guard_and_rf_degrade() -> None:
    """AC16：验证 429 Retry-After 有界重试、401/400 不重试、禁用兜底显式报错与同供应商 response_format 降级。"""
    unavail = SummaryModelBinding(available=False, source="unavailable", unavailable_reason="未配置对话模型")
    with pytest.raises(SummaryModelUnavailableError):
        ensure_summary_model_available(unavail, allow_extractive_fallback=False)
    with pytest.raises(SummaryModelUnavailableError):
        call_summary_llm(unavail, system_prompt="sys", user_prompt="usr")

    ok_payload = {
        "choices": [{"message": {"content": json.dumps({"schema_version": 1, "abstract": "ok"})}}],
        "usage": {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
    }
    binding = _make_remote_binding(max_retries=2)
    req_log: list[dict[str, Any]] = []
    sleeps: list[float] = []

    # 1. 瞬态 429 带数值 Retry-After=4 -> 封顶 3.0s 并重试后成功
    seq_429 = [httpx.Response(429, headers={"Retry-After": "4"}, text="rate limited"), httpx.Response(200, json=ok_payload)]
    with patch("app.modules.knowledge.summaries.model_binding.build_guarded_client", return_value=_MockHttpClient(seq_429, req_log)):
        text, usage = call_summary_llm(
            binding, system_prompt="sys", user_prompt="usr", max_retry_after_seconds=3.0, sleep_fn=sleeps.append
        )
    assert "ok" in text and len(req_log) == 2 and sleeps == [3.0] and usage["total_tokens"] == 60

    # 2. 永久错误 401 与 400（非 response_format）绝不重试
    for status_code, body_text in ((401, "invalid api key"), (400, "invalid schema field")):
        req_log.clear()
        sleeps.clear()
        seq = [httpx.Response(status_code, text=body_text), httpx.Response(200, json=ok_payload)]
        with patch("app.modules.knowledge.summaries.model_binding.build_guarded_client", return_value=_MockHttpClient(seq, req_log)):
            with pytest.raises(SummaryLLMError) as err:
                call_summary_llm(binding, system_prompt="sys", user_prompt="usr", sleep_fn=sleeps.append)
        assert err.value.status_code == status_code and len(req_log) == 1 and sleeps == []

    # 3. HTTP 400 不支持 response_format -> 仅在同供应商同模型降级去掉 response_format
    req_log.clear()
    seq_rf = [httpx.Response(400, text="Unsupported parameter: response_format json_object"), httpx.Response(200, json=ok_payload)]
    with patch("app.modules.knowledge.summaries.model_binding.build_guarded_client", return_value=_MockHttpClient(seq_rf, req_log)):
        _, usage_rf = call_summary_llm(binding, system_prompt="sys", user_prompt="usr", sleep_fn=sleeps.append)
    assert len(req_log) == 2 and req_log[0]["url"] == req_log[1]["url"]
    assert req_log[0]["body"]["model"] == req_log[1]["body"]["model"] == "gpt-test"
    assert "response_format" in req_log[0]["body"] and "response_format" not in req_log[1]["body"]
    assert usage_rf["response_format_degraded"] is True and usage_rf["provider"] == "openai"

    # 4. 能力探测声明不支持 response_format -> 首次调用即不发送 response_format
    req_log.clear()
    probe_binding = _make_remote_binding(capability_probe_json={"supports_response_format": False})
    with patch("app.modules.knowledge.summaries.model_binding.build_guarded_client", return_value=_MockHttpClient([httpx.Response(200, json=ok_payload)], req_log)):
        call_summary_llm(probe_binding, system_prompt="sys", user_prompt="usr")
    assert len(req_log) == 1 and "response_format" not in req_log[0]["body"]


def test_ac16_verify_binding_active_rechecks_org_and_status() -> None:
    """计费前复核模型启用状态与组织归属，停用或跨租户模型必须拒绝。"""
    with SessionLocal() as db:
        data = _seed_org_project_kb(db)
        mid = _insert_chat_model(db, org_id=data["org_id"], name="可停用模型")
        binding = resolve_effective_summary_model(db, data["org_id"], override_model_id=mid)
        refreshed = verify_binding_active(db, binding, organization_id=data["org_id"])
        assert refreshed.model_config_id == mid

        with pytest.raises(SummaryModelUnavailableError):
            verify_binding_active(db, binding, organization_id=data["org_id"] + 9999)

        db.execute(sa.text("UPDATE model_configs SET is_active = FALSE WHERE id = :id"), {"id": mid})
        db.commit()
        with pytest.raises(AppError) as disabled_err:
            verify_binding_active(db, binding, organization_id=data["org_id"])
        assert disabled_err.value.code == "MODEL_DISABLED"


def test_ac17_auto_summary_toggle_mass_backfill_and_missing_model() -> None:
    """AC17(上)：关闭开关 0 任务、开启不触发存量批量风暴、无对话模型显式阻断且 0 付费调用。"""
    with SessionLocal() as db:
        data = _seed_org_project_kb(db, auto_summarize=False)
        auth, project_id, kb_id, org_id, user_id = data["auth"], data["project_id"], data["kb_id"], data["org_id"], data["user_id"]

        # 1. auto_summarize=False -> 创建/更新均 0 任务
        doc_off = create_document(
            db, auth, project_id,
            KnowledgeDocCreate(knowledge_base_id=kb_id, title="关闭自动摘要文档", category="requirement", content="# 需求\n订单校验库存。"),
        )
        update_document(db, auth, project_id, doc_off.id, KnowledgeDocUpdate(content="# 需求\n订单校验并锁定库存。"))
        assert len(_count_summary_jobs(db, project_id)) == 0

        # 2. 对已有存量文档的 KB 开启 auto_summarize=True -> 0 隐式存量批量任务
        update_knowledge_base(db, auth, project_id, kb_id, KnowledgeBaseUpdate(summary_config=SummaryConfig(auto_summarize=True)))
        assert len(_count_summary_jobs(db, project_id)) == 0

        # 3. 开启自动摘要但未配置对话模型 -> 显式 model_unconfigured_blocked 且 0 任务
        doc_no_model = create_document(
            db, auth, project_id,
            KnowledgeDocCreate(knowledge_base_id=kb_id, title="无模型阻断文档", category="requirement", content="# 支付\n超时取消。"),
        )
        res_blocked = schedule_auto_summary_after_commit(
            db, doc=doc_no_model, org_id=org_id, user_id=user_id, trigger_event="document_created", auto_dispatch=False
        )
        assert res_blocked["scheduled"] is False
        assert res_blocked["reason"] == "model_unconfigured_blocked"
        assert len(_count_summary_jobs(db, project_id)) == 0


def test_ac17_auto_summary_lifecycle_dedup_stale_and_eligibility() -> None:
    """AC17(下)：首次解析 1 任务、同事件去重、未变更重索引 0 任务、分类更新旧失效+1新任务、失败/软删 0 任务。"""
    try:
        with SessionLocal() as db:
            data = _seed_org_project_kb(db, auto_summarize=True)
            auth, project_id, kb_id, org_id, user_id = data["auth"], data["project_id"], data["kb_id"], data["org_id"], data["user_id"]
            _insert_chat_model(db, org_id=org_id, name="自动摘要测试模型")
            doc = create_document(
                db, auth, project_id,
                KnowledgeDocCreate(knowledge_base_id=kb_id, title="自动摘要生效文档", category="requirement", content="# 订单\n单次不超 99 件。"),
            )
        execution_engine.wait_idle(timeout=10.0)

        with SessionLocal() as db:
            jobs_after_create = _count_summary_jobs(db, project_id)
            assert len(jobs_after_create) == 1
            first_job_id = jobs_after_create[0].id
            doc_ref = db.get(KnowledgeDocument, doc.id)
            assert doc_ref is not None
            assert jobs_after_create[0].idempotency_key == build_auto_summary_idempotency_key(doc_ref)

            # 相同事件重复触发 -> 严格幂等去重
            dup = schedule_auto_summary_after_commit(
                db, doc=doc_ref, org_id=org_id, user_id=user_id, trigger_event="document_created", auto_dispatch=False
            )
            assert dup["scheduled"] is True and dup["deduplicated"] is True and dup["job_id"] == first_job_id

            # 未变更重索引 -> 0 新任务
            unchanged = schedule_auto_summary_after_commit(
                db, doc=doc_ref, org_id=org_id, user_id=user_id, trigger_event="reindex_unchanged", source_or_scope_changed=False, auto_dispatch=False
            )
            assert unchanged["scheduled"] is False and unchanged["reason"] == "source_unchanged"

            # 分类更新 -> 旧摘要标 stale 且恰好新增 1 条任务
            old_summary = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.document_id == doc.id, KnowledgeSummary.is_current.is_(True)))
            assert old_summary is not None
            update_document(db, auth, project_id, doc.id, KnowledgeDocUpdate(category="tech_doc"))
        execution_engine.wait_idle(timeout=10.0)

        with SessionLocal() as db:
            old_after = db.get(KnowledgeSummary, old_summary.id)
            assert old_after is not None and old_after.generation_status == "stale" and old_after.is_current is False
            assert len(_count_summary_jobs(db, project_id)) == 2

            doc_ref2 = db.get(KnowledgeDocument, doc.id)
            assert doc_ref2 is not None
            doc_ref2.parse_status = "failed"
            db.flush()
            res_failed = schedule_auto_summary_after_commit(
                db, doc=doc_ref2, org_id=org_id, user_id=user_id, trigger_event="document_updated", auto_dispatch=False
            )
            assert res_failed["scheduled"] is False and res_failed["reason"] == "source_not_eligible"

            doc_ref2.parse_status = "parsed"
            doc_ref2.deleted_at = datetime.now(UTC)
            db.flush()
            res_deleted = schedule_auto_summary_after_commit(
                db, doc=doc_ref2, org_id=org_id, user_id=user_id, trigger_event="document_updated", auto_dispatch=False
            )
            assert res_deleted["scheduled"] is False and res_deleted["reason"] == "source_not_eligible"
            assert len(_count_summary_jobs(db, project_id)) == 2
    finally:
        execution_engine.wait_idle(timeout=10.0)
