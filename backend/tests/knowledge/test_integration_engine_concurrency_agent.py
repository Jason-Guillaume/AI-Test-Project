"""知识中心 V2 生产路径集成测试：引擎一致性、并发围栏与 SuperAgent/Handoff（IT14–IT23）。"""
from __future__ import annotations

import hashlib
import threading
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.database import SessionLocal
from app.modules.agents.platform_tool_handlers import handle_search_knowledge
from app.modules.agents.task_context import task_knowledge_with_diagnostics
from app.modules.agents.worker_helpers import _search_project_knowledge
from app.modules.agents.workspace_models import SuperAgentEvent
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.knowledge.models import KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.knowledge.summaries.budget import SummaryBudgetLedger, SummaryBudgetPolicy
from app.modules.knowledge.summaries.engine import summarize_section
from app.modules.knowledge.summaries.jobs import (
    cancel_summary_job,
    enqueue_summary_job,
    set_summary_llm_adapter,
)
from app.modules.knowledge.summaries.model_binding import resolve_effective_summary_model
from app.modules.knowledge.summaries.schemas import SummaryJobCreateRequest
from app.modules.knowledge.summaries.worker import handle_knowledge_summary_job
from tests.knowledge.integration_helpers import (
    add_doc_with_sections,
    insert_chat_model,
    login_headers,
    make_block,
    make_counting_adapter,
    make_exec_ctx,
    seed_agent_routing_fixture,
    seed_project_env,
)


def _enqueue_doc(db: Any, env: dict[str, Any], doc_id: int, *, force: bool = False) -> int:
    req = SummaryJobCreateRequest(
        scope_type="document", knowledge_base_id=env["kb_id"],
        document_id=doc_id, allow_extractive_fallback=False, force_regenerate=force,
    )
    return enqueue_summary_job(db, env["auth"], env["project_id"], req, auto_dispatch=False).job_id


def _dispatch_all(rounds: int = 2) -> None:
    for _ in range(rounds):
        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=20.0)


def test_large_section_worker_matches_direct_engine_tail_sentinel_and_bounds() -> None:
    """IT14：65k+ 超长章节与超大单块下，真实 worker 与直接引擎等价：保留尾部哨兵、有界输入与精确覆盖。"""
    worker_prompts: list[str] = []
    engine_prompts: list[str] = []
    tail_sentinel = "TAIL_SENTINEL_9988_MUST_SURVIVE"
    huge_text = ("核心支付风控与对账合规条款：所有交易均须留存不可篡改审计流水。" * 2100) + tail_sentinel
    assert len(huge_text) > 65_000

    with SessionLocal() as db:
        env = seed_project_env(db, slug="it-tail-bound", summary_config={"max_calls": 40, "max_input_tokens": 200_000})
        insert_chat_model(db, org_id=env["org_id"])
        doc, secs = add_doc_with_sections(
            db, project_id=env["project_id"], kb_id=env["kb_id"], title="超长风控手册",
            sections=[("sec_huge", "超长风控条款", [make_block("blk-huge", huge_text, 1)])],
        )
        sec_id = secs[0].id
        binding = resolve_effective_summary_model(db, env["org_id"])
        direct_res = summarize_section(
            secs[0], doc, binding,
            llm_adapter=make_counting_adapter([], on_call=lambda _n, p: engine_prompts.append(p)),
            allow_extractive_fallback=False,
            budget_ledger=SummaryBudgetLedger(SummaryBudgetPolicy(max_calls=40, max_input_tokens=200_000)),
        )
        assert direct_res.status == "ready" and direct_res.payload is not None

        set_summary_llm_adapter(make_counting_adapter([], on_call=lambda _n, p: worker_prompts.append(p)))
        try:
            enqueue_summary_job(
                db, env["auth"], env["project_id"],
                SummaryJobCreateRequest(
                    scope_type="section", knowledge_base_id=env["kb_id"],
                    document_id=doc.id, section_id=sec_id, allow_extractive_fallback=False,
                ),
                auto_dispatch=False,
            )
            _dispatch_all(1)
        finally:
            set_summary_llm_adapter(None)

        persisted = db.scalar(
            select(KnowledgeSummary).where(
                KnowledgeSummary.project_id == env["project_id"],
                KnowledgeSummary.scope_type == "section",
                KnowledgeSummary.is_current.is_(True),
            )
        )
        assert persisted is not None and persisted.generation_status == "ready"
        assert any(tail_sentinel in p for p in engine_prompts)
        assert any(tail_sentinel in p for p in worker_prompts)
        assert max(len(p) for p in worker_prompts) < 35_000
        assert persisted.coverage_total == direct_res.coverage_total >= 3
        assert persisted.coverage_processed == persisted.coverage_total


def test_partition_failure_retains_valid_evidence_and_zero_processed_never_ready() -> None:
    """IT15：单分区失败保留有效证据且标 partial；全部失败（0 processed）绝不标 ready。"""
    set_summary_llm_adapter(make_counting_adapter([], fail_substring="FAIL_PART_TRIGGER"))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-partial-zero", summary_config={"max_calls": 20})
            insert_chat_model(db, org_id=env["org_id"])
            part_ok = "VALID_EVIDENCE_PART：" + ("订单金额超过一万元须双人复核审批。" * 750)
            part_bad = "FAIL_PART_TRIGGER：" + ("跨境结算须额外核验外汇额度与黑名单。" * 750)
            doc_partial, secs = add_doc_with_sections(
                db, project_id=env["project_id"], kb_id=env["kb_id"], title="部分失败测试文档",
                sections=[
                    ("s_mix", "混合分区章节", [make_block("b-ok", part_ok, 1), make_block("b-bad", part_bad, 2)]),
                    ("s_good", "正常短章节", [make_block("b-good", "普通订单支持 T+1 自动对账结算。", 3)]),
                ],
            )
            doc_fail, _ = add_doc_with_sections(
                db, project_id=env["project_id"], kb_id=env["kb_id"], title="全失败测试文档",
                sections=[("s_fail", "必败章节", [make_block("b-f", "FAIL_PART_TRIGGER 全分区必败内容。")])],
            )
            mix_sec_id = secs[0].id
            _enqueue_doc(db, env, doc_partial.id)
            job_fail_id = _enqueue_doc(db, env, doc_fail.id)

        _dispatch_all(2)

        with SessionLocal() as db:
            partial_sum = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.document_id == doc_partial.id, KnowledgeSummary.is_current.is_(True)
                )
            )
            assert partial_sum is not None and partial_sum.generation_status == "partial"
            anchors = (partial_sum.summary_json or {}).get("evidence_anchors") or {}
            assert mix_sec_id in {a.get("section_id") for a in anchors.values() if isinstance(a, dict)}

            fail_sum = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_fail_id))
            assert fail_sum is not None and fail_sum.generation_status == "failed"
            assert fail_sum.is_current is False and fail_sum.coverage_processed == 0
    finally:
        set_summary_llm_adapter(None)


def test_strict_no_fallback_and_mid_partition_cancel_reconciles_state() -> None:
    """IT16：allow_extractive_fallback=False 绝不静默兜底；分片中途取消停止付费调用并同步状态。"""
    with SessionLocal() as db:
        env_nm = seed_project_env(db, slug="it-no-fallback")
        doc_nm, _ = add_doc_with_sections(
            db, project_id=env_nm["project_id"], kb_id=env_nm["kb_id"], title="无模型禁兜底文档",
            sections=[("s_nm", "条款", [make_block("b-nm", "严禁在禁用兜底时静默降级原文抽取。")])],
        )
        job_nm_id = _enqueue_doc(db, env_nm, doc_nm.id)

    _dispatch_all(1)
    with SessionLocal() as db:
        nm_row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_nm_id))
        assert nm_row is not None and nm_row.generation_status == "failed" and nm_row.is_current is False

    calls: list[dict[str, Any]] = []
    with SessionLocal() as db:
        env = seed_project_env(db, slug="it-mid-cancel", summary_config={"max_calls": 10})
        insert_chat_model(db, org_id=env["org_id"])
        doc_c, _ = add_doc_with_sections(
            db, project_id=env["project_id"], kb_id=env["kb_id"], title="中途取消测试文档",
            sections=[
                ("s_one", "第一章", [make_block("b1", "第一章业务规则说明。")]),
                ("s_two", "第二章", [make_block("b2", "第二章业务规则说明。")]),
                ("s_three", "第三章", [make_block("b3", "第三章业务规则说明。")]),
            ],
        )
        cancel_jid = _enqueue_doc(db, env, doc_c.id)

    def _cancel_on_first(call_no: int, _p: str) -> None:
        if call_no == 1:
            with SessionLocal() as cdb:
                cancel_summary_job(cdb, env["auth"], env["project_id"], cancel_jid, reason="测试中途取消")

    set_summary_llm_adapter(make_counting_adapter(calls, on_call=_cancel_on_first))
    try:
        _dispatch_all(1)
        assert len(calls) == 1
        with SessionLocal() as db:
            job_row = db.get(Job, cancel_jid)
            sum_row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == cancel_jid))
            assert job_row is not None and job_row.status == "cancelled"
            assert sum_row is not None and sum_row.generation_status == "cancelled" and sum_row.is_current is False
    finally:
        set_summary_llm_adapter(None)


def test_durable_partition_checkpoint_resume_skips_saved_partition() -> None:
    """IT17：持久化分片检查点在新 claim 恢复时跳过已完成章节（零重复调用）并完成发布。"""
    calls: list[dict[str, Any]] = []
    with SessionLocal() as db:
        env = seed_project_env(db, slug="it-checkpoint", summary_config={"max_calls": 10})
        insert_chat_model(db, org_id=env["org_id"])
        doc, _ = add_doc_with_sections(
            db, project_id=env["project_id"], kb_id=env["kb_id"], title="检查点断点续跑文档",
            sections=[
                ("sec_first", "首个章节", [make_block("bf", "FIRST_SEC_UNIQUE_TOKEN：下单必须验签。")]),
                ("sec_second", "次个章节", [make_block("bs", "SECOND_SEC_UNIQUE_TOKEN：回调须幂等去重。")]),
            ],
        )
        job_id = _enqueue_doc(db, env, doc.id)
        job = db.get(Job, job_id)
        assert job is not None
        job.status, job.claim_token, job.attempt_no = "running", "claim-attempt-a", 1
        db.commit()

    def _crash_on_second(call_no: int, prompt: str) -> None:
        if "SECOND_SEC_UNIQUE_TOKEN" in prompt and call_no == 2:
            raise RuntimeError("模拟 worker 在第二章节崩溃")

    set_summary_llm_adapter(make_counting_adapter(calls, on_call=_crash_on_second))
    try:
        ctx_a = make_exec_ctx(job_id, env["project_id"], worker_id="w-a", claim_token="claim-attempt-a", attempt_no=1)
        try:
            handle_knowledge_summary_job(job_id, ctx_a)
        except RuntimeError:
            pass

        with SessionLocal() as db:
            job = db.get(Job, job_id)
            row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_id))
            assert job is not None and row is not None
            job.status, job.claim_token, job.attempt_no = "running", "claim-attempt-b", 2
            row.generation_status = "queued"
            db.commit()

        resume_prompts: list[str] = []
        set_summary_llm_adapter(make_counting_adapter(calls, on_call=lambda _n, p: resume_prompts.append(p)))
        ctx_b = make_exec_ctx(job_id, env["project_id"], worker_id="w-b", claim_token="claim-attempt-b", attempt_no=2)
        outcome = handle_knowledge_summary_job(job_id, ctx_b)
        assert outcome.status == "succeeded"
        assert not any("FIRST_SEC_UNIQUE_TOKEN" in p for p in resume_prompts)
        with SessionLocal() as db:
            stmt = select(KnowledgeSummary).where(
                KnowledgeSummary.job_id == job_id, KnowledgeSummary.is_current.is_(True)
            )
            pub = db.scalar(stmt)
            assert pub is not None and pub.generation_status == "ready"
    finally:
        set_summary_llm_adapter(None)


def test_concurrent_publish_and_source_mutation_races_under_real_pg_sessions() -> None:
    """IT18–IT19：独立 PG 会话 + Barrier 并发发布仅产生 1 条 current，源变更并发竞态被围栏拦截。"""
    with SessionLocal() as db:
        env = seed_project_env(db, slug="it-pg-races", summary_config={"max_calls": 20})
        insert_chat_model(db, org_id=env["org_id"])
        doc, _ = add_doc_with_sections(
            db, project_id=env["project_id"], kb_id=env["kb_id"], title="并发围栏文档",
            sections=[("s_race", "并发条款", [make_block("br", "并发发布必须保证作用域内恰好一条当前修订。")])],
        )
        doc_id = doc.id
        req = SummaryJobCreateRequest(
            scope_type="document", knowledge_base_id=env["kb_id"], document_id=doc_id, force_regenerate=True
        )
        j_a = enqueue_summary_job(db, env["auth"], env["project_id"], req, auto_dispatch=False).job_id
        j_b = enqueue_summary_job(db, env["auth"], env["project_id"], req, auto_dispatch=False).job_id
        for jid, tok in ((j_a, "tok-a"), (j_b, "tok-b")):
            j = db.get(Job, jid)
            assert j is not None
            j.status, j.claim_token, j.attempt_no = "running", tok, 1
        db.commit()

    barrier = threading.Barrier(2)
    set_summary_llm_adapter(make_counting_adapter([], on_call=lambda _n, _p: barrier.wait(timeout=10.0)))

    def _run(jid: int, tok: str) -> None:
        ctx = make_exec_ctx(jid, env["project_id"], worker_id=f"r-{tok}", claim_token=tok, attempt_no=1)
        handle_knowledge_summary_job(jid, ctx)

    try:
        threads = [
            threading.Thread(target=_run, args=(j_a, "tok-a")),
            threading.Thread(target=_run, args=(j_b, "tok-b")),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15.0)
    finally:
        set_summary_llm_adapter(None)

    with SessionLocal() as db:
        currents = list(
            db.scalars(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == env["project_id"],
                    KnowledgeSummary.document_id == doc_id,
                    KnowledgeSummary.is_current.is_(True),
                )
            ).all()
        )
        assert len(currents) == 1
        j_mut = enqueue_summary_job(db, env["auth"], env["project_id"], req, auto_dispatch=False).job_id
        jm = db.get(Job, j_mut)
        assert jm is not None
        jm.status, jm.claim_token, jm.attempt_no = "running", "tok-mut", 1
        db.commit()

    def _mutate(_n: int, _p: str) -> None:
        with SessionLocal() as mdb:
            sec = mdb.scalar(select(KnowledgeSection).where(KnowledgeSection.document_id == doc_id))
            assert sec is not None
            sec.normalized_text = "源文档在发布围栏前发生并发编辑。"
            sec.content_hash = hashlib.sha256(sec.normalized_text.encode()).hexdigest()
            mdb.commit()

    set_summary_llm_adapter(make_counting_adapter([], on_call=_mutate))
    try:
        ctx_m = make_exec_ctx(j_mut, env["project_id"], worker_id="r-mut", claim_token="tok-mut", attempt_no=1)
        handle_knowledge_summary_job(j_mut, ctx_m)
    finally:
        set_summary_llm_adapter(None)

    with SessionLocal() as db:
        mut_sum = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == j_mut))
        assert mut_sum is not None and mut_sum.generation_status == "stale" and mut_sum.is_current is False


def test_superagent_routing_trace_fallback_and_handoff_security(client: TestClient) -> None:
    """IT21–IT23：SuperAgent 对话/Worker/工具路径透传摘要路由轨迹与安全回退，Handoff 校验权限/篡改/漂移。"""
    with SessionLocal() as db:
        env = seed_agent_routing_fixture(db, slug="it-agent-handoff")
        doc_id, sec_id, first_blk = env["doc_id"], env["sec_id"], env["first_blk"]
        task, worker_run = env["task"], env["worker_run"]

        hits, diag = task_knowledge_with_diagnostics(
            db, env["auth"], task, "大额转账动态口令校验", page_context={"knowledge_scope_ids": [env["kb_id"]]}
        )
        assert len(hits) >= 1 and diag.get("summary_routing_trace", {}).get("enabled") is True

        w_hits, w_refs = _search_project_knowledge(db, env["auth"], task, worker_run)
        assert len(w_hits) >= 1 and len(w_refs) >= 1
        evt = db.scalar(
            select(SuperAgentEvent)
            .where(SuperAgentEvent.task_id == task.id, SuperAgentEvent.event_family == "tool.completed")
            .order_by(SuperAgentEvent.id.desc())
        )
        assert evt is not None and (evt.payload_json or {}).get("summary_routing", {}).get("enabled") is True

        tool_on = handle_search_knowledge(
            db, env["auth"], env["project_id"],
            {"query": "大额转账动态口令校验", "knowledge_base_id": env["kb_id"], "use_summary_routing": True},
        )
        assert tool_on["summary_routing_trace"]["enabled"] is True and len(tool_on["citations"]) >= 1
        tool_off = handle_search_knowledge(
            db, env["auth"], env["project_id"],
            {"query": "大额转账动态口令校验", "knowledge_base_id": env["kb_id"], "use_summary_routing": False},
        )
        assert (tool_off["summary_routing_trace"] or {}).get("enabled") is False and len(tool_off["citations"]) >= 1

    viewer_h, tester_h = login_headers(client, env["viewer_username"]), login_headers(client, env["username"])
    handoff_url = f"/api/v1/projects/{env['project_id']}/knowledge/handoff/preview"
    forb = client.post(
        handoff_url, headers=viewer_h,
        json={"document_id": doc_id, "section_ids": [sec_id], "action_key": "generate_test_cases"},
    )
    assert forb.status_code == 403

    bad_anchor = {
        "block_id": first_blk["block_id"], "start_offset": 0, "end_offset": 6, "excerpt_text": "被篡改假原文"
    }
    bad_req = {
        "document_id": doc_id, "section_ids": [sec_id],
        "action_key": "knowledge_qa", "excerpt_anchor": bad_anchor,
    }
    tampered = client.post(handoff_url, headers=tester_h, json=bad_req)
    assert tampered.status_code == 422

    with SessionLocal() as db:
        d = db.get(KnowledgeDocument, doc_id)
        s = db.get(KnowledgeSection, sec_id)
        assert d is not None and s is not None
        d.current_version = 2
        s.document_version = 2
        db.commit()

    drift_req = {
        "document_id": doc_id, "section_ids": [sec_id],
        "action_key": "knowledge_qa", "expected_document_version": 1,
    }
    drift = client.post(handoff_url, headers=tester_h, json=drift_req)
    assert drift.status_code == 200 and drift.json()["scope_drifted"] is True and drift.json()["drift_warnings"]
