"""知识中心 V2 预算安全闭环回归验证（F01–F07）。"""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.auto_scheduler import (
    reconcile_all_pending_auto_summaries,
    record_auto_summary_intent,
)
from app.modules.knowledge.summaries.budget import (
    SummaryBudgetExceededError,
    SummaryBudgetLedger,
    SummaryBudgetPersistenceError,
    SummaryBudgetPolicy,
)
from app.modules.knowledge.summaries.checkpoints import persist_job_budget_snapshot
from app.modules.knowledge.summaries.jobs import enqueue_summary_job, retry_summary_job, set_summary_llm_adapter
from app.modules.knowledge.summaries.model_binding import call_summary_llm, resolve_effective_summary_model
from app.modules.knowledge.summaries.schemas import SummaryJobCreateRequest
from app.modules.knowledge.summaries.worker import handle_knowledge_summary_job
from app.workers import scheduler_entry
from tests.knowledge.integration_helpers import (
    add_doc_with_sections,
    bulk_add_docs,
    insert_chat_model,
    login_headers,
    make_block,
    make_counting_adapter,
    make_exec_ctx,
    seed_project_env,
)


def _ok_chat_response(url: str) -> httpx.Response:
    """构造标准 OpenAI 兼容 200 JSON 摘要响应（含明确用量）。"""
    content = json.dumps(
        {
            "schema_version": 1, "abstract": "确定性 HTTP 传输层摘要。",
            "source_facts": [{"text": "原文已明确约定规则。", "evidence_ids": ["e1"]}], "source_rules": [],
        },
        ensure_ascii=False,
    )
    payload = {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 80, "completion_tokens": 40, "total_tokens": 120}}
    return httpx.Response(200, json=payload, request=httpx.Request("POST", url))


def _seed_doc_job(slug: str, max_calls: int, sections: list[tuple[str, str, list[dict[str, Any]]]]) -> tuple[dict[str, Any], int]:
    """初始化带单篇文档与排队摘要任务的项目环境（不自动派发）。"""
    with SessionLocal() as db:
        env = seed_project_env(db, slug=slug, summary_config={"max_calls": max_calls})
        insert_chat_model(db, org_id=env["org_id"])
        doc, _ = add_doc_with_sections(db, project_id=env["project_id"], kb_id=env["kb_id"], title=f"文档-{slug}", sections=sections)
        req = SummaryJobCreateRequest(
            scope_type="document", knowledge_base_id=env["kb_id"], document_id=doc.id, allow_extractive_fallback=False
        )
        job_id = enqueue_summary_job(db, env["auth"], env["project_id"], req, auto_dispatch=False).job_id
    return env, job_id


def _post_base_job(client: TestClient, headers: dict[str, str], env: dict[str, Any], **extra: Any) -> Any:
    body = {"scope_type": "base", "knowledge_base_id": env["kb_id"], "max_batch_documents": 2, "allow_extractive_fallback": False, **extra}
    return client.post(f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs", headers=headers, json=body)


def _post_continue(client: TestClient, headers: dict[str, str], project_id: int, job_id: int, **extra: Any) -> Any:
    return client.post(f"/api/v1/projects/{project_id}/knowledge/summary-jobs/{job_id}/continue", headers=headers, json={"max_batch_documents": 2, **extra})


def test_f01_crash_before_reconciliation_recovers_without_double_counting() -> None:
    """F01：预留落盘后、对账前崩溃时，恢复按保守不确定调用记账且重复恢复绝不双计。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(make_counting_adapter(calls))
    try:
        env, job_id = _seed_doc_job("f01-crash-rec", 2, [
            ("sec_1", "条款一", [make_block("b1", "支付回调必须执行幂等去重。")]),
            ("sec_2", "条款二", [make_block("b2", "对账失败必须触发告警并冻结结算。")]),
        ])
        with SessionLocal() as db:
            job = db.get(Job, job_id)
            assert job is not None
            job.status, job.worker_id, job.claim_token = "running", "w-f01", "tok-f01"
            policy = SummaryBudgetPolicy.from_dict((job.effective_config_json or {}).get("budget_policy"))
            db.commit()

        ctx = make_exec_ctx(job_id, env["project_id"], worker_id="w-f01", claim_token="tok-f01")
        pre = SummaryBudgetLedger(policy, on_state_change=lambda s: persist_job_budget_snapshot(ctx, s, root_job_id=job_id))
        res = pre.reserve(300, 150)  # 故意不对账以模拟进程崩溃
        with SessionLocal() as db:
            persisted = db.get(Job, job_id).usage_json or {}
            assert persisted.get("in_flight_calls") == 1 and len(persisted.get("active_reservations") or []) == 1

        handle_knowledge_summary_job(job_id, ctx)
        assert len(calls) == 1, f"max_calls=2 扣除 1 次崩溃恢复后仅应放行 1 次调用，实际={len(calls)}"

        with SessionLocal() as db:
            job = db.get(Job, job_id)
            row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_id))
            assert job is not None and row is not None
            usage = dict(job.usage_json or {})
            assert usage.get("uncertain_calls") == 1 and usage.get("calls") == 2 and usage.get("usage_uncertain") is True
            assert usage.get("active_reservations") == [] and res.reservation_id in (usage.get("recovered_reservation_ids") or [])
            row.generation_status, row.is_current, job.status = "queued", False, "running"
            db.commit()

        handle_knowledge_summary_job(job_id, ctx)
        assert len(calls) == 1
        with SessionLocal() as db:
            usage2 = dict(db.get(Job, job_id).usage_json or {})
            assert usage2.get("uncertain_calls") == 1 and usage2.get("calls") == 2
        dup_snap = {**usage2, "active_reservations": [{"reservation_id": res.reservation_id, "estimated_input_tokens": 300, "estimated_output_tokens": 150}]}
        rehydrated = SummaryBudgetLedger.from_snapshot(policy, dup_snap).snapshot()
        assert rehydrated["uncertain_calls"] == 1 and rehydrated["calls"] == 2
    finally:
        set_summary_llm_adapter(None)


def test_f02_cumulative_root_budget_across_continuations_and_retries(client: TestClient) -> None:
    """F02：多批次续跑与重试继承根任务冻结策略及累计消耗，修改 KB 配置不重置额度。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(make_counting_adapter(calls))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="f02-cum-cont", summary_config={"max_calls": 4})
            insert_chat_model(db, org_id=env["org_id"])
            bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=6, prefix="累计预算文档")

        headers = login_headers(client, env["username"])
        r1 = _post_base_job(client, headers, env)
        assert r1.status_code == 201, r1.text
        root_id = r1.json()["job_id"]
        execution_engine.wait_idle(timeout=20.0)
        assert 1 <= len(calls) < 4

        with SessionLocal() as db:
            db.get(KnowledgeBase, env["kb_id"]).summary_config_json = {"max_calls": 99}
            db.commit()

        r2 = _post_continue(client, headers, env["project_id"], root_id)
        assert r2.status_code == 201, r2.text
        batch2_id = r2.json()["job_id"]
        execution_engine.wait_idle(timeout=20.0)
        assert len(calls) == 4, f"累计调用次数应严格封顶于冻结 max_calls=4，实际={len(calls)}"

        with SessionLocal() as db:
            root_job, b2_job = db.get(Job, root_id), db.get(Job, batch2_id)
            assert root_job is not None and b2_job is not None
            assert (b2_job.effective_config_json or {})["budget_policy"]["max_calls"] == 4
            assert int((root_job.usage_json or {}).get("calls") or 0) == 4

        r3 = _post_continue(client, headers, env["project_id"], batch2_id)
        assert r3.status_code == 409 and r3.json()["code"] == "BUDGET_EXHAUSTED"

        # (b) retry_summary_job 继承 root_job_id、冻结策略与既有消耗
        retry_calls: list[dict[str, Any]] = []
        set_summary_llm_adapter(make_counting_adapter(retry_calls, fail_substring="触发重试失败"))
        env_r, failed_job_id = _seed_doc_job("f02-cum-retry", 2, [("sec_r", "重试条款", [make_block("br", "触发重试失败：首次调用超时。")])])
        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=20.0)
        assert len(retry_calls) == 1

        set_summary_llm_adapter(make_counting_adapter(retry_calls))
        with SessionLocal() as db:
            db.get(KnowledgeBase, env_r["kb_id"]).summary_config_json = {"max_calls": 50}
            db.commit()
            retry_out = retry_summary_job(db, env_r["auth"], env_r["project_id"], failed_job_id, auto_dispatch=False)
            retry_job = db.get(Job, retry_out.job_id)
            assert retry_job is not None and retry_job.root_job_id == failed_job_id
            assert (retry_job.effective_config_json or {})["budget_policy"]["max_calls"] == 2
            assert int((retry_job.usage_json or {}).get("calls") or 0) == 1

        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=20.0)
        assert len(retry_calls) == 2
        with SessionLocal() as db:
            assert int((db.get(Job, failed_job_id).usage_json or {}).get("calls") or 0) == 2
    finally:
        set_summary_llm_adapter(None)


def test_f03_reservation_persistence_strictly_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """F03：预留落盘失败、租约过期或取消请求均严格 fail-closed，零出站调用且不污染摘要行。"""
    calls: list[dict[str, Any]] = []
    adapter = make_counting_adapter(calls)
    set_summary_llm_adapter(adapter)
    try:
        env, job_id = _seed_doc_job("f03-fail-closed", 5, [("sec_fc", "围栏条款", [make_block("bfc", "任何异常必须阻断模型出站调用。")])])
        with SessionLocal() as db:
            binding = resolve_effective_summary_model(db, env["org_id"])
            job = db.get(Job, job_id)
            assert job is not None
            job.status, job.worker_id, job.claim_token = "running", "w-live", "tok-live"
            db.commit()

        # (a) DB 持久化异常 -> 回滚内存预留且 0 出站调用
        live_ctx = make_exec_ctx(job_id, env["project_id"], worker_id="w-live", claim_token="tok-live")
        led_err = SummaryBudgetLedger(SummaryBudgetPolicy(max_calls=5), on_state_change=lambda s: persist_job_budget_snapshot(live_ctx, s, root_job_id=job_id))
        monkeypatch.setattr("app.modules.knowledge.summaries.checkpoints.SessionLocal", lambda: (_ for _ in ()).throw(RuntimeError("模拟数据库连接中断")))
        with pytest.raises(SummaryBudgetPersistenceError) as db_exc:
            call_summary_llm(binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] 故障注入", adapter=adapter, budget_ledger=led_err, require_budget_ledger=True)
        assert db_exc.value.limit_kind == "persistence_failed" and len(calls) == 0
        assert led_err.snapshot()["in_flight_calls"] == 0 and led_err.snapshot()["active_reservations"] == []
        monkeypatch.undo()

        # (b1) 租约过期 Worker：预留落盘报错且 worker 不改写 KnowledgeSummary
        stale_ctx = make_exec_ctx(job_id, env["project_id"], worker_id="w-stale", claim_token="tok-expired")
        led_stale = SummaryBudgetLedger(SummaryBudgetPolicy(max_calls=5), on_state_change=lambda s: persist_job_budget_snapshot(stale_ctx, s, root_job_id=job_id))
        with pytest.raises(SummaryBudgetPersistenceError) as own_exc:
            call_summary_llm(binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] 过期租约", adapter=adapter, budget_ledger=led_stale, require_budget_ledger=True)
        assert own_exc.value.limit_kind == "ownership_lost" and len(calls) == 0
        assert handle_knowledge_summary_job(job_id, stale_ctx).status == "failed" and len(calls) == 0

        with SessionLocal() as db:
            row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_id))
            assert row is not None and row.generation_status == "queued" and row.is_current is False
            db.get(Job, job_id).cancel_requested = True
            db.commit()

        # (b2) 预留持久化检测到 cancel_requested=True -> fail-closed 且 0 出站调用
        led_can = SummaryBudgetLedger(SummaryBudgetPolicy(max_calls=5), on_state_change=lambda s: persist_job_budget_snapshot(live_ctx, s, root_job_id=job_id))
        with pytest.raises(SummaryBudgetPersistenceError) as can_exc:
            call_summary_llm(binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] 取消阻断", adapter=adapter, budget_ledger=led_can, require_budget_ledger=True)
        assert can_exc.value.code == "SUMMARY_BUDGET_PERSISTENCE_FAILED" and len(calls) == 0
    finally:
        set_summary_llm_adapter(None)


def test_f04_provider_timeout_bounded_by_remaining_wall_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """F04：适配器与 HTTP 传输超时均受剩余墙钟封顶；剩余 <= 0 时零调用抛出 wall_clock 异常。"""
    with SessionLocal() as db:
        env = seed_project_env(db, slug="f04-timeout-bound")
        insert_chat_model(db, org_id=env["org_id"], provider="openai")
        binding = resolve_effective_summary_model(db, env["org_id"])
        assert binding.config is not None and binding.config.timeout_seconds == 30

    now = [100.0]
    ledger = SummaryBudgetLedger(SummaryBudgetPolicy(max_calls=5, max_wall_clock_seconds=10.0), clock=lambda: now[0])
    now[0] = 108.5  # 剩余 1.5s 墙钟预算

    adapter_timeouts: list[float] = []

    def _cap_adapter(_b: Any, _s: str, _u: str, _mt: int, timeout: float) -> tuple[str, dict[str, Any]]:
        adapter_timeouts.append(timeout)
        return '{"schema_version": 1, "abstract": "ok"}', {"prompt_tokens": 20, "completion_tokens": 10}

    call_summary_llm(binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] 适配器超时", adapter=_cap_adapter, budget_ledger=ledger, require_budget_ledger=True)
    assert len(adapter_timeouts) == 1 and 0.0 < adapter_timeouts[0] <= 1.5

    http_timeouts: list[float] = []

    class _FakeClient:
        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *_a: Any) -> None:
            return None

        def post(self, url: str, **_kw: Any) -> httpx.Response:
            return _ok_chat_response(url)

    monkeypatch.setattr("app.modules.knowledge.summaries.model_binding.build_guarded_client", lambda **kw: (http_timeouts.append(float(kw["timeout"])), _FakeClient())[1])
    call_summary_llm(binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] HTTP 超时", budget_ledger=ledger, require_budget_ledger=True, sleep_fn=lambda _s: None)
    assert len(http_timeouts) == 1 and 0.0 < http_timeouts[0] <= 1.5

    now[0] = 110.5  # 剩余墙钟 <= 0：两条路径均 0 出站调用
    with pytest.raises(SummaryBudgetExceededError) as err_a:
        call_summary_llm(binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] 已耗尽", adapter=_cap_adapter, budget_ledger=ledger, require_budget_ledger=True)
    assert err_a.value.limit_kind == "wall_clock" and len(adapter_timeouts) == 1
    with pytest.raises(SummaryBudgetExceededError) as err_h:
        call_summary_llm(binding, system_prompt="系统提示", user_prompt="[evidence_id=e1] HTTP 已耗尽", budget_ledger=ledger, require_budget_ledger=True, sleep_fn=lambda _s: None)
    assert err_h.value.limit_kind == "wall_clock" and len(http_timeouts) == 1


def test_f05_continuation_eligibility_and_parent_ordering(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """F05：真实 HTTP `/continue` 校验父任务未完成、同根并发兄弟与累计预算耗尽均返回 409。"""
    set_summary_llm_adapter(make_counting_adapter([]))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="f05-cont-rules", summary_config={"max_calls": 4})
            insert_chat_model(db, org_id=env["org_id"])
            bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=6, prefix="续跑校验文档")

        headers = login_headers(client, env["username"])
        monkeypatch.setattr(execution_engine, "dispatch_pending_jobs", lambda: None)
        r1 = _post_base_job(client, headers, env)
        assert r1.status_code == 201
        root_id = r1.json()["job_id"]
        early = _post_continue(client, headers, env["project_id"], root_id)
        assert early.status_code == 409 and early.json()["code"] == "PARENT_JOB_NOT_FINISHED"

        monkeypatch.undo()
        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=20.0)
        r2 = _post_continue(client, headers, env["project_id"], root_id)
        assert r2.status_code == 201
        batch2_id = r2.json()["job_id"]
        execution_engine.wait_idle(timeout=20.0)

        with SessionLocal() as db:
            db.get(Job, root_id).status = "running"
            db.commit()
        in_prog = _post_continue(client, headers, env["project_id"], batch2_id)
        assert in_prog.status_code == 409 and in_prog.json()["code"] == "CONTINUATION_IN_PROGRESS"

        with SessionLocal() as db:
            db.get(Job, root_id).status = "succeeded"
            db.commit()
        exhausted = _post_continue(client, headers, env["project_id"], batch2_id)
        assert exhausted.status_code == 409 and exhausted.json()["code"] == "BUDGET_EXHAUSTED"
    finally:
        set_summary_llm_adapter(None)


def test_f06_auto_summary_reconcile_scheduler_entrypoint() -> None:
    """F06：调度入口注册自动摘要补偿任务，仅补偿 pending 意图文档且绝不回填历史存量文档。"""
    registered: dict[str, Any] = {}
    inner = type("_Inner", (), {"add_job": lambda _s, fn, **kw: registered.__setitem__(str(kw["id"]), fn), "resume_job": lambda _s, _j: None})()
    fake_sched = type("_FakeSched", (), {"_scheduler": inner, "ensure_started": lambda _s: None})()
    scheduler_entry._register_maintenance_jobs(fake_sched)
    assert registered.get("atp_reconcile_pending_auto_summaries") is reconcile_all_pending_auto_summaries

    set_summary_llm_adapter(make_counting_adapter([]))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="f06-sched-rec", summary_config={"auto_summarize": True})
            insert_chat_model(db, org_id=env["org_id"])
            doc_p, _ = add_doc_with_sections(db, project_id=env["project_id"], kb_id=env["kb_id"], title="待补偿意图文档", sections=[("s_p", "待补偿", [make_block("bp", "新提交文档带有 pending 自动摘要意图。")])])
            doc_l, _ = add_doc_with_sections(db, project_id=env["project_id"], kb_id=env["kb_id"], title="历史存量无意图文档", sections=[("s_l", "存量", [make_block("bl", "历史存量文档无意图，严禁定时补偿回填。")])])
            record_auto_summary_intent(db, doc=doc_p, projection_revision="proj:v1", trigger_event="upload")
            db.commit()
            pending_id, legacy_id = doc_p.id, doc_l.id

        totals = reconcile_all_pending_auto_summaries(limit_per_project=20)
        execution_engine.wait_idle(timeout=15.0)
        assert totals["scanned"] >= 1 and totals["dispatched"] >= 1
        with SessionLocal() as db:
            p_doc, l_doc = db.get(KnowledgeDocument, pending_id), db.get(KnowledgeDocument, legacy_id)
            assert p_doc is not None and l_doc is not None
            p_intent = (p_doc.metadata_json or {}).get("auto_summary_intent") or {}
            assert p_intent.get("state") == "dispatched" and p_intent.get("job_id") is not None
            assert "auto_summary_intent" not in (l_doc.metadata_json or {})
            legacy_jobs = [
                j for j in db.scalars(select(Job).where(Job.project_id == env["project_id"], Job.job_type == "knowledge_summary")).all()
                if ((j.payload or {}).get("request") or {}).get("document_id") == legacy_id
            ]
            assert len(legacy_jobs) == 0
    finally:
        set_summary_llm_adapter(None)


def test_f07_failed_auto_continuation_dispatch_observable_and_recoverable(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """F07：auto_continue 派发失败时当前批仍正常发布、错误可观测且人工 /continue 可恢复后续批次。"""
    set_summary_llm_adapter(make_counting_adapter([]))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="f07-auto-cont-err", summary_config={"max_calls": 20})
            insert_chat_model(db, org_id=env["org_id"])
            bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=4, prefix="自动续批恢复文档")

        headers = login_headers(client, env["username"])
        monkeypatch.setattr("app.modules.knowledge.summaries.jobs.continue_summary_job", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("模拟自动续批派发瞬态异常")))
        r1 = _post_base_job(client, headers, env, auto_continue=True)
        assert r1.status_code == 201, r1.text
        job1_id = r1.json()["job_id"]
        execution_engine.wait_idle(timeout=20.0)

        b1 = client.get(f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{job1_id}", headers=headers).json()
        cont1 = b1.get("continuation") or {}
        assert b1["status"] == "succeeded" and b1["coverage_processed"] == 2 and b1["coverage_total"] == 4
        assert cont1.get("auto_continue_dispatch_failed") is True and cont1.get("continuation_available") is True
        assert "模拟自动续批派发瞬态异常" in str(cont1.get("auto_continue_error") or "")

        monkeypatch.undo()
        r2 = _post_continue(client, headers, env["project_id"], job1_id, auto_continue=False)
        assert r2.status_code == 201 and r2.json()["job_id"] != job1_id
        job2_id = r2.json()["job_id"]
        execution_engine.wait_idle(timeout=20.0)

        b2 = client.get(f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{job2_id}", headers=headers).json()
        assert b2["status"] == "succeeded" and b2["coverage_processed"] == 4 and b2["coverage_total"] == 4
        assert (b2.get("continuation") or {}).get("continuation_available") is False
    finally:
        set_summary_llm_adapter(None)
