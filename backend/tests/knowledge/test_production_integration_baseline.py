"""知识中心 V2 生产集成基线缺陷复现测试（Wave 0 — Agent C）。

本测试文件全部经由真实生产入口点（真实 PostgreSQL 事务、`enqueue_summary_job`、
`upload_document`、真实已注册 worker `handle_knowledge_summary_job` /
`execute_knowledge_index_job`、真实 `task_knowledge_with_diagnostics` 与
`handle_search_knowledge`）验证已确认的 5 项集成缺陷（IC01/IC02/IC04/IC05/IC07）：

- 基线 `cced382` 上预期全部 FAIL，作为硬复现证据；
- Wave 1/2 生产修复完成后，同样断言无需修改即应全部 TURN GREEN。
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.security import hash_password
from app.modules.agents.models import AgentSession
from app.modules.agents.platform_tool_handlers import handle_search_knowledge
from app.modules.agents.task_context import task_knowledge_with_diagnostics
from app.modules.agents.workspace_models import SuperAgentTask
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.knowledge.document_lifecycle import upload_document
from app.modules.knowledge.indexing import index_document_pipeline
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.knowledge.summaries.extractor import compute_excerpt_hash
from app.modules.knowledge.summaries.jobs import enqueue_summary_job, set_summary_llm_adapter
from app.modules.knowledge.summaries.model_binding import SummaryLLMError, SummaryModelBinding
from app.modules.knowledge.summaries.schemas import SummaryJobCreateRequest
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember, User

_EVIDENCE_ID_RE = re.compile(r"\[evidence_id=([A-Za-z0-9_.:-]+)\]")
_JSON_EID_RE = re.compile(r'"evidence_id"\s*:\s*"([A-Za-z0-9_.:-]+)"')


def _extract_eids(user_prompt: str) -> list[str]:
    """从章节或综合提示词中提取合法的 evidence_id 列表。"""
    found = _EVIDENCE_ID_RE.findall(user_prompt) or _JSON_EID_RE.findall(user_prompt)
    return list(dict.fromkeys(found))


def _insert_chat_model(db: Any, *, org_id: int, name: str = "集成测试对话模型") -> int:
    """在真实 PostgreSQL `model_configs` 中写入组织默认 chat 模型。"""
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
                :org_id, :name, 'test_double', 'chat', 'https://llm.example.test/v1', 'chat-v1',
                '', '未配置',
                true, true, true,
                16384, 4096, 0.2, 1.0, 2048,
                30, 0, '[]'::jsonb,
                0.0, 0.0, 'free',
                0, 0, 0,
                0, 0.0, 0.0,
                '{}'::jsonb, 'healthy', true, true,
                NOW(), NOW()
            ) RETURNING id
            """
        ),
        {"org_id": org_id, "name": name},
    )
    db.commit()
    return int(res.scalar_one())


def _seed_org_project_kb(
    db: Any,
    *,
    slug: str,
    summary_config: dict[str, Any] | None = None,
    retrieval_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构建组织、项目、tester 成员与知识库基础数据。"""
    org = Organization(name=f"测试组织-{slug}", slug=slug)
    db.add(org)
    db.flush()
    tester = User(
        username=f"tester_{slug}",
        email=f"tester_{slug}@example.com",
        full_name="集成测试工程师",
        password_hash=hash_password("Pass1234!"),
        is_active=True,
        is_admin=False,
    )
    db.add(tester)
    db.flush()
    db.add(OrganizationMember(organization_id=org.id, user_id=tester.id, role="member"))
    project = Project(organization_id=org.id, name=f"知识中心项目-{slug}", key=slug[:12].upper())
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=tester.id, role="tester"))
    kb = KnowledgeBase(
        project_id=project.id,
        name=f"领域知识库-{slug}",
        category="requirement",
        summary_config_json=summary_config or {},
        retrieval_config_json=retrieval_config or {},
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


def _add_doc_with_sections(
    db: Any,
    *,
    project_id: int,
    kb_id: int,
    title: str,
    sections: list[tuple[str, str, list[dict[str, Any]]]],
) -> tuple[KnowledgeDocument, list[KnowledgeSection]]:
    """写入文档及其活跃阅读章节投影。"""
    full_text = "\n\n".join(
        "\n".join(str(b["text"]) for b in blocks) for _, _, blocks in sections
    )
    doc_hash = hashlib.sha256(full_text.encode("utf-8")).hexdigest()
    doc = KnowledgeDocument(
        project_id=project_id,
        knowledge_base_id=kb_id,
        title=title,
        category="requirement",
        content=full_text,
        content_hash=doc_hash,
        current_version=1,
        parse_status="parsed",
        index_status="indexed",
    )
    db.add(doc)
    db.flush()
    created_secs: list[KnowledgeSection] = []
    for idx, (sec_key, sec_title, blocks) in enumerate(sections, start=1):
        sec_text = "\n".join(str(b["text"]) for b in blocks)
        sec = KnowledgeSection(
            project_id=project_id,
            knowledge_base_id=kb_id,
            document_id=doc.id,
            document_version=1,
            projection_revision="proj:v1",
            section_key=sec_key,
            title=sec_title,
            ordinal=idx,
            heading_path=f"{title} / {sec_title}",
            normalized_text=sec_text,
            blocks_json=blocks,
            content_hash=compute_excerpt_hash(sec_text),
            source_content_hash=doc_hash,
            is_active=True,
        )
        db.add(sec)
        created_secs.append(sec)
    db.commit()
    for sec in created_secs:
        db.refresh(sec)
    db.refresh(doc)
    return doc, created_secs


def _make_block(block_id: str, text: str, page: int = 1) -> dict[str, Any]:
    return {
        "block_id": block_id,
        "text": text,
        "start_offset": 0,
        "end_offset": len(text),
        "page_number": page,
        "excerpt_hash": compute_excerpt_hash(text),
        "chunk_ids": [],
    }


def _make_counting_adapter(
    calls: list[dict[str, Any]],
    *,
    fail_substring: str | None = None,
) -> Any:
    """构造确定性计数模型适配器，可选在包含特定片段时模拟上游超时。"""

    def _adapter(
        binding: SummaryModelBinding,
        _sys_prompt: str,
        user_prompt: str,
        _max_tokens: int,
        _timeout: float,
    ) -> tuple[str, dict[str, Any]]:
        calls.append({"model_id": binding.config.model_id if binding.config else "", "prompt_len": len(user_prompt)})
        if fail_substring and fail_substring in user_prompt:
            raise SummaryLLMError("模拟上游分片调用超时", failure_category="timeout")
        eids = _extract_eids(user_prompt)[:2]
        body = {
            "schema_version": 1,
            "abstract": "基于真实原文证据生成的确定性结构化摘要。",
            "source_facts": [{"text": "原文已明确记录核心业务行为与校验规则。", "evidence_ids": eids[:1]}] if eids else [],
            "source_rules": [{"text": "系统必须严格执行原文约定的业务约束。", "evidence_ids": eids[-1:]}] if eids else [],
        }
        return json.dumps(body, ensure_ascii=False), {
            "prompt_tokens": 120,
            "completion_tokens": 60,
            "total_tokens": 180,
            "calls": 1,
            "model_id": binding.config.model_id if binding.config else "chat-v1",
            "provider": "test_double",
        }

    return _adapter


def test_ic01_worker_enforces_budget_max_calls_across_multi_section_document() -> None:
    """IC01：真实 worker 执行多章节文档摘要时必须受 KB `max_calls=1` 硬预算约束。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(_make_counting_adapter(calls))
    try:
        with SessionLocal() as db:
            env = _seed_org_project_kb(db, slug="ic01-budget", summary_config={"max_calls": 1})
            _insert_chat_model(db, org_id=env["org_id"])
            doc, _ = _add_doc_with_sections(
                db,
                project_id=env["project_id"],
                kb_id=env["kb_id"],
                title="订单风控与超时规范",
                sections=[
                    ("s1", "下单库存校验", [_make_block("b-0", "提交订单前必须校验库存余量且单笔不得超过 99 件。")]),
                    ("s2", "支付超时取消", [_make_block("b-1", "支付超时 15 分钟后系统自动取消订单并释放锁定库存。")]),
                ],
            )
            req = SummaryJobCreateRequest(
                scope_type="document",
                knowledge_base_id=env["kb_id"],
                document_id=doc.id,
                allow_extractive_fallback=False,
            )
            enqueue_summary_job(db, env["auth"], env["project_id"], req, auto_dispatch=False)

        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=15.0)

        assert len(calls) <= 1, (
            f"IC01 缺陷复现：KB 配置 max_calls=1，但真实 worker 未传入 budget_ledger，"
            f"实际发起 {len(calls)} 次模型调用。"
        )
    finally:
        set_summary_llm_adapter(None)


def test_ic02_batch_cap_persists_full_authorized_denominator_and_partial_status() -> None:
    """IC02：25 篇文档配批上限 20 时，真实 worker 落库必须保留全量分母 25 且标记 partial。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(_make_counting_adapter(calls))
    try:
        with SessionLocal() as db:
            env = _seed_org_project_kb(db, slug="ic02-batchcap", summary_config={"max_calls": 100})
            _insert_chat_model(db, org_id=env["org_id"])
            for i in range(1, 26):
                _add_doc_with_sections(
                    db,
                    project_id=env["project_id"],
                    kb_id=env["kb_id"],
                    title=f"业务规范文档-{i:02d}",
                    sections=[("s1", "核心条款", [_make_block(f"b-{i}", f"第 {i} 号业务规范要求所有接口返回标准错误码。")])],
                )
            req = SummaryJobCreateRequest(
                scope_type="base",
                knowledge_base_id=env["kb_id"],
                max_batch_documents=20,
                allow_extractive_fallback=False,
            )
            enqueue_summary_job(db, env["auth"], env["project_id"], req, auto_dispatch=False)

        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=20.0)

        with SessionLocal() as db:
            summary = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == env["project_id"],
                    KnowledgeSummary.scope_type == "base",
                    KnowledgeSummary.is_current.is_(True),
                )
            )
            assert summary is not None, "预期知识库级聚合摘要已发布"
            assert summary.coverage_total == 25, (
                f"IC02 缺陷复现：全量授权文档为 25 篇，但持久化 coverage_total={summary.coverage_total}，"
                f"coverage_processed={summary.coverage_processed}，"
                f"generation_status={summary.generation_status!r}（分母被截断且误标为 ready）。"
            )
            assert summary.coverage_processed == 20
            assert summary.generation_status == "partial", (
                f"IC02 缺陷复现：仍有 5 篇授权文档未覆盖，但 generation_status={summary.generation_status!r}（误标为 ready）。"
            )
    finally:
        set_summary_llm_adapter(None)


def test_ic04_async_upload_triggers_auto_summary_after_index_worker_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """IC04：开启 auto_summarize 且异步上传后，真实 `execute_knowledge_index_job` 提交后必须触发持久化摘要任务。"""
    with SessionLocal() as db:
        env = _seed_org_project_kb(db, slug="ic04-autosum", summary_config={"auto_summarize": True})
        _insert_chat_model(db, org_id=env["org_id"])

        # 暂缓上传请求内的立即派发，准确还原真实 RQ 异步队列时序：
        # 上传 HTTP 返回时文档尚为 pending，随后独立 worker 消费 knowledge_index 并提交。
        monkeypatch.setattr(execution_engine, "dispatch_pending_jobs", lambda: None)
        doc = upload_document(
            db,
            env["auth"],
            env["project_id"],
            filename="async_order_spec.md",
            file_bytes="# 订单规范\n\n用户下单时必须校验库存与账户余额，支付超时 15 分钟自动释放库存。\n".encode("utf-8"),
            content_type="text/markdown",
            knowledge_base_id=env["kb_id"],
            category="requirement",
            async_index=True,
        )
        doc_id = doc.id
        index_job_id = doc.last_job_id
        assert index_job_id is not None

    monkeypatch.undo()
    # 恢复真实派发，执行真实已注册的 execute_knowledge_index_job worker
    execution_engine.dispatch_pending_jobs()
    execution_engine.wait_idle(timeout=15.0)

    with SessionLocal() as db:
        refreshed_doc = db.get(KnowledgeDocument, doc_id)
        index_job = db.get(Job, index_job_id)
        assert refreshed_doc is not None and refreshed_doc.index_status == "indexed"
        assert refreshed_doc.parse_status == "parsed"
        assert index_job is not None and index_job.status == "succeeded"

        summary_jobs = list(
            db.scalars(
                select(Job).where(
                    Job.project_id == env["project_id"],
                    Job.job_type == "knowledge_summary",
                )
            ).all()
        )
        assert len(summary_jobs) >= 1, (
            "IC04 缺陷复现：知识库已开启 auto_summarize=True 且异步索引 worker 已成功提交，"
            "但 execute_knowledge_index_job 未触发任何持久化 knowledge_summary 任务。"
        )


def test_ic05_worker_retains_valid_evidence_from_partial_section() -> None:
    """IC05：文档中某章节因部分分区失败而返回 partial 时，真实 worker 必须保留其有效分区证据而非整章丢弃。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(_make_counting_adapter(calls, fail_substring="PARTITION_BETA_FAIL_TRIGGER"))
    try:
        with SessionLocal() as db:
            env = _seed_org_project_kb(db, slug="ic05-partial", summary_config={"max_calls": 20})
            _insert_chat_model(db, org_id=env["org_id"])
            # 构造超长两块章节 s1（总计 ~28,000 字符 > 单分区 10,000 token 上限），确定性切分为 2 个分区
            alpha_text = "PARTITION_ALPHA_VALID_EVIDENCE：" + ("订单金额超过 10000 元需二级风控审批。" * 750)
            beta_text = "PARTITION_BETA_FAIL_TRIGGER：" + ("跨境结算需额外校验外汇额度与合规清单。" * 750)
            doc, secs = _add_doc_with_sections(
                db,
                project_id=env["project_id"],
                kb_id=env["kb_id"],
                title="长章节部分覆盖测试文档",
                sections=[
                    ("s1", "核心风控规则（多分区）", [_make_block("b-alpha", alpha_text, 1), _make_block("b-beta", beta_text, 2)]),
                    ("s2", "常规结算规则", [_make_block("b-s2", "常规国内订单支持 T+1 自动结算并推送财务对账单。", 3)]),
                ],
            )
            partial_sec_id = secs[0].id
            req = SummaryJobCreateRequest(
                scope_type="document",
                knowledge_base_id=env["kb_id"],
                document_id=doc.id,
                allow_extractive_fallback=False,
            )
            enqueue_summary_job(db, env["auth"], env["project_id"], req, auto_dispatch=False)

        execution_engine.dispatch_pending_jobs()
        execution_engine.wait_idle(timeout=20.0)

        with SessionLocal() as db:
            summary = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == env["project_id"],
                    KnowledgeSummary.scope_type == "document",
                    KnowledgeSummary.document_id == doc.id,
                    KnowledgeSummary.is_current.is_(True),
                )
            )
            assert summary is not None, "预期文档级摘要已发布"
            assert summary.generation_status == "partial"
            anchors = (summary.summary_json or {}).get("evidence_anchors") or {}
            retained_section_ids = {a.get("section_id") for a in anchors.values() if isinstance(a, dict)}
            assert partial_sec_id in retained_section_ids, (
                f"IC05 缺陷复现：章节 s1(id={partial_sec_id}) 一个分区成功、一个分区失败返回 partial，"
                f"但真实 worker 仅接受 ready 导致 s1 有效证据被整章丢弃；保留章节集合={retained_section_ids}。"
            )
            assert summary.coverage_processed == 2, (
                f"IC05 缺陷复现：两章节均产出有效证据，但 coverage_processed={summary.coverage_processed}（预期 2）。"
            )
    finally:
        set_summary_llm_adapter(None)


def test_ic07_superagent_paths_propagate_summary_routing_trace() -> None:
    """IC07：KB/策略启用 use_summary_routing 时，SuperAgent 两条检索路径必须透传并暴露 summary_routing_trace。"""
    with SessionLocal() as db:
        env = _seed_org_project_kb(
            db,
            slug="ic07-routing",
            summary_config={"use_summary_routing": True, "summary_trust_policy": "approved_only"},
            retrieval_config={"use_summary_routing": True, "summary_trust_policy": "approved_only"},
        )
        doc_text = "订单风控规则：用户下单必须校验实时库存余量，且单笔数量不得超过 99 件。"
        doc = KnowledgeDocument(
            project_id=env["project_id"],
            knowledge_base_id=env["kb_id"],
            title="订单风控检索文档",
            category="requirement",
            content=doc_text,
            content_hash=hashlib.sha256(doc_text.encode("utf-8")).hexdigest(),
            current_version=1,
        )
        db.add(doc)
        db.flush()
        index_document_pipeline(
            db, doc=doc, org_id=env["org_id"], user_id=env["user_id"], manage_job=False
        )
        db.flush()
        approved_summary = KnowledgeSummary(
            project_id=env["project_id"],
            knowledge_base_id=env["kb_id"],
            scope_type="document",
            scope_key=f"doc:{doc.id}:v1",
            document_id=doc.id,
            document_version=1,
            projection_revision="proj:v1",
            revision_number=1,
            is_current=True,
            input_manifest_hash="m-ic07",
            source_manifest_json={},
            summary_json={"schema_version": 1, "abstract": "订单风控与实时库存校验规则摘要"},
            summary_text="订单风控与实时库存校验规则摘要：下单必须校验实时库存余量，单笔不超过 99 件。",
            generation_status="ready",
            verification_status="grounding_checked",
            review_status="approved",
            created_by=env["user_id"],
        )
        db.add(approved_summary)
        session = AgentSession(
            project_id=env["project_id"],
            user_id=env["user_id"],
            title="IC07 检索会话",
        )
        db.add(session)
        db.flush()
        task = SuperAgentTask(
            organization_id=env["org_id"],
            project_id=env["project_id"],
            session_id=session.id,
            created_by=env["user_id"],
            title="IC07 知识检索任务",
            goal="查询订单风控与库存校验规则",
            page_context_json={"knowledge_scope_ids": [env["kb_id"]]},
        )
        db.add(task)
        db.commit()

        # 路径 1：task_knowledge_with_diagnostics（Supervisor/Planner/Worker 共用入口）
        _hits, diag = task_knowledge_with_diagnostics(
            db,
            env["auth"],
            task,
            "订单风控库存校验规则",
            page_context={"knowledge_scope_ids": [env["kb_id"]]},
        )
        # 路径 2：handle_search_knowledge（Agent 平台工具入口）
        tool_res = handle_search_knowledge(
            db,
            env["auth"],
            env["project_id"],
            {
                "query": "订单风控库存校验规则",
                "knowledge_base_id": env["kb_id"],
                "use_summary_routing": True,
                "summary_trust_policy": "approved_only",
            },
        )

        diag_trace = diag.get("summary_routing_trace")
        tool_trace = tool_res.get("summary_routing_trace")
        assert diag_trace is not None and diag_trace.get("enabled") is True, (
            f"IC07 缺陷复现：KB 已启用 use_summary_routing，但 task_knowledge_with_diagnostics "
            f"未传播 summary_routing_trace（diag_trace={diag_trace!r}，tool_trace={tool_trace!r}，"
            f"diag keys={sorted(diag.keys())}）。"
        )
        assert tool_trace is not None and tool_trace.get("enabled") is True, (
            f"IC07 缺陷复现：handle_search_knowledge 未透传 use_summary_routing，"
            f"导致 tool_trace={tool_trace!r}。"
        )
