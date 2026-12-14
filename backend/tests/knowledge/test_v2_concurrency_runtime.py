"""知识中心 V2 并发控制、围栏发布与检查点恢复真实 PostgreSQL 集成测试（AC10-AC14）。"""
from __future__ import annotations

import ast
import hashlib
import json
import pathlib
import threading
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.core.security import hash_password
from app.modules.execution.engine import ExecutionContext, execution_engine
from app.modules.execution.models import Job
from app.modules.execution.rq_routes import resolve_queue
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection, KnowledgeSummary
from app.modules.knowledge.summaries.engine import SummaryRunResult
from app.modules.knowledge.summaries.extractor import compute_excerpt_hash
from app.modules.knowledge.summaries.jobs import (
    cancel_summary_job,
    enqueue_summary_job,
    preview_summary_job,
    set_summary_llm_adapter,
)
from app.modules.knowledge.summaries.manifest import TaskSnap
from app.modules.knowledge.summaries.model_binding import SummaryModelBinding
from app.modules.knowledge.summaries.review import list_summaries, review_summary
from app.modules.knowledge.summaries.schemas import (
    SummaryJobCreateRequest,
    SummaryJobPreviewRequest,
    SummaryPayload,
)
from app.modules.knowledge.summaries.worker import _publish_with_cas, handle_knowledge_summary_job
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import AuditLog, Organization, OrganizationMember, User
from app.workers.rq_worker import register_all_handlers


def _make_section(
    project_id: int, kb_id: int, doc: KnowledgeDocument, key: str, title: str, ordinal: int, text_val: str
) -> KnowledgeSection:
    return KnowledgeSection(
        project_id=project_id,
        knowledge_base_id=kb_id,
        document_id=doc.id,
        document_version=1,
        projection_revision="proj:v1",
        section_key=key,
        title=title,
        ordinal=ordinal,
        heading_path=f"{doc.title} / {title}",
        normalized_text=text_val,
        blocks_json=[
            {
                "block_id": f"b-{key}",
                "text": text_val,
                "start_offset": 0,
                "end_offset": len(text_val),
                "page_number": ordinal,
                "excerpt_hash": compute_excerpt_hash(text_val),
                "chunk_ids": [100 + ordinal],
            }
        ],
        content_hash=compute_excerpt_hash(text_val),
        source_content_hash=doc.content_hash,
        is_active=True,
    )


def _seed_workspace(db: Any, suffix: str) -> dict[str, Any]:
    """初始化独立组织、项目、成员、知识库与两篇带活跃章节的测试文档。"""
    org = Organization(name=f"并发测试组织-{suffix}", slug=f"kc-conc-{suffix}")
    db.add(org)
    db.flush()

    tester = User(
        username=f"conc_tester_{suffix}", email=f"conc_tester_{suffix}@example.com",
        full_name="并发测试工程师", password_hash=hash_password("Pass1234!"), is_active=True, is_admin=False,
    )
    viewer = User(
        username=f"conc_viewer_{suffix}", email=f"conc_viewer_{suffix}@example.com",
        full_name="并发只读成员", password_hash=hash_password("Pass1234!"), is_active=True, is_admin=False,
    )
    db.add_all([tester, viewer])
    db.flush()

    db.add_all([
        OrganizationMember(organization_id=org.id, user_id=tester.id, role="member"),
        OrganizationMember(organization_id=org.id, user_id=viewer.id, role="member"),
    ])
    project = Project(organization_id=org.id, name=f"并发项目-{suffix}", key=f"KCC{suffix[:5].upper()}")
    db.add(project)
    db.flush()
    db.add_all([
        ProjectMember(project_id=project.id, user_id=tester.id, role="tester"),
        ProjectMember(project_id=project.id, user_id=viewer.id, role="viewer"),
    ])
    kb = KnowledgeBase(project_id=project.id, name="并发验证知识库", category="requirement")
    db.add(kb)
    db.flush()

    txt1 = "用户提交订单时必须校验库存余量，单次下单数量不得超过 99 件。"
    txt2 = "支付超时 15 分钟后系统自动取消订单并释放锁定库存。"
    doc1 = KnowledgeDocument(
        project_id=project.id, knowledge_base_id=kb.id, title="订单主流程规范", category="requirement",
        content=f"{txt1}\n{txt2}", content_hash=hashlib.sha256(f"{txt1}\n{txt2}".encode()).hexdigest(),
        current_version=1,
    )
    doc2_txt = "退款申请需在收货后 7 天内提交，超时自动关闭售后单。"
    doc2 = KnowledgeDocument(
        project_id=project.id, knowledge_base_id=kb.id, title="售后服务规范", category="requirement",
        content=doc2_txt, content_hash=hashlib.sha256(doc2_txt.encode()).hexdigest(), current_version=1,
    )
    db.add_all([doc1, doc2])
    db.flush()

    db.add_all([
        _make_section(project.id, kb.id, doc1, "s1", "下单校验规则", 1, txt1),
        _make_section(project.id, kb.id, doc1, "s2", "支付超时规则", 2, txt2),
        _make_section(project.id, kb.id, doc2, "s1", "售后时效规则", 1, doc2_txt),
    ])
    db.commit()
    return {
        "org_id": org.id, "project_id": project.id, "kb_id": kb.id,
        "doc1_id": doc1.id, "doc2_id": doc2.id,
        "tester_auth": AuthContext(user_id=tester.id, username=tester.username, is_admin=False),
        "viewer_auth": AuthContext(user_id=viewer.id, username=viewer.username, is_admin=False),
    }


def _insert_chat_model(db: Any, org_id: int, name: str = "并发测试对话模型") -> int:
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
                :org_id, :name, 'test_double', 'chat', 'https://llm.example.test/v1', 'chat-conc-v1',
                '', '未配置', true, true, true, 8192, 4096, 0.2, 1.0, 2048,
                30, 0, '[]'::jsonb, 0.0, 0.0, 'free', 0, 0, 0, 0, 0.0, 0.0,
                '{}'::jsonb, 'healthy', true, true, NOW(), NOW()
            ) RETURNING id
            """
        ),
        {"org_id": org_id, "name": name},
    )
    db.commit()
    return int(res.scalar_one())


def _claim_job_for_test(job_id: int, claim_token: str, attempt_no: int = 1) -> ExecutionContext:
    """在数据库中将指定 Job 标记为 running 并构造带真实 claim_token 的 ExecutionContext。"""
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        assert job is not None
        job.status, job.claim_token, job.attempt_no = "running", claim_token, attempt_no
        project_id = job.project_id
        db.commit()
    return ExecutionContext(
        execution_engine, job_id=job_id, project_id=project_id, timeout_seconds=120, lease_seconds=60,
        claim_token=claim_token, attempt_no=attempt_no, worker_id=f"test-worker-{attempt_no}",
    )


def test_ac10_concurrent_review_atomic_sql_and_visibility() -> None:
    """AC10：两线程独立 PG 会话并发审核同一版本，恰好 1 次成功、1 次 409 冲突且审计一致。"""
    with SessionLocal() as db:
        data = _seed_workspace(db, "ac10")
        summary = KnowledgeSummary(
            project_id=data["project_id"], knowledge_base_id=data["kb_id"],
            scope_type="document", scope_key=f"doc:{data['doc1_id']}:v1",
            document_id=data["doc1_id"], document_version=1, revision_number=1, is_current=True,
            source_manifest_json={"documents": [{"document_id": data["doc1_id"], "document_version": 1}]},
            generation_status="ready", review_status="not_reviewed", verification_status="grounding_checked",
            review_revision=1, summary_json={"schema_version": 1, "abstract": "订单规则摘要"},
            summary_text="订单规则摘要",
        )
        db.add(summary)
        db.commit()
        summary_id = summary.id

    barrier = threading.Barrier(2)
    results: list[tuple[str, Any]] = []
    lock = threading.Lock()

    def _worker(comment: str) -> None:
        with SessionLocal() as thread_db:
            barrier.wait(timeout=5.0)
            try:
                row = review_summary(
                    thread_db, data["tester_auth"], data["project_id"], summary_id,
                    decision="approved", comment=comment, expected_review_revision=1,
                )
                outcome = ("ok", (row.review_status, row.verification_status, row.review_revision))
            except AppError as exc:
                outcome = ("err", (exc.status_code, exc.code))
            with lock:
                results.append(outcome)

    threads = [threading.Thread(target=_worker, args=(f"审核人{i}",)) for i in ("A", "B")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert [r[1] for r in results if r[0] == "ok"] == [("approved", "human_approved", 2)]
    assert [r[1] for r in results if r[0] == "err"] == [(409, "SUMMARY_REVIEW_CONFLICT")]

    with SessionLocal() as db:
        audit_cnt = db.scalar(
            select(sa.func.count())
            .select_from(AuditLog)
            .where(AuditLog.resource_type == "knowledge_summary", AuditLog.resource_id == str(summary_id))
        )
        assert int(audit_cnt or 0) == 1

        # 软删除源文档后，list_summaries 与 review_summary 均必须拦截
        doc1 = db.get(KnowledgeDocument, data["doc1_id"])
        assert doc1 is not None
        doc1.deleted_at = datetime.now(UTC)
        db.commit()

        listed = list_summaries(db, data["viewer_auth"], data["project_id"], current_only=True)
        assert listed.total == 0 and listed.items == []
        with pytest.raises(AppError) as del_err:
            review_summary(
                db, data["tester_auth"], data["project_id"], summary_id,
                decision="rejected", expected_review_revision=2,
            )
        assert del_err.value.status_code == 404 and del_err.value.code == "SUMMARY_SOURCE_UNAVAILABLE"


def test_ac11_concurrent_revision_allocation_and_fenced_older_publish() -> None:
    """AC11：并发同作用域入队串行分配连续修订号；旧修订晚完成时被围栏拦截，不覆盖新修订。"""
    with SessionLocal() as db:
        data = _seed_workspace(db, "ac11")
        _insert_chat_model(db, data["org_id"])

    barrier, jobs_out, errors, lock = threading.Barrier(2), [], [], threading.Lock()

    def _enqueue_worker() -> None:
        with SessionLocal() as thread_db:
            barrier.wait(timeout=5.0)
            try:
                out = enqueue_summary_job(
                    thread_db, data["tester_auth"], data["project_id"],
                    SummaryJobCreateRequest(scope_type="document", document_id=data["doc1_id"], force_regenerate=True),
                    auto_dispatch=False,
                )
                with lock:
                    jobs_out.append(out)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

    threads = [threading.Thread(target=_enqueue_worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)
    assert not errors and len(jobs_out) == 2

    with SessionLocal() as db:
        rows = list(db.scalars(
            select(KnowledgeSummary)
            .where(KnowledgeSummary.project_id == data["project_id"], KnowledgeSummary.document_id == data["doc1_id"])
            .order_by(KnowledgeSummary.revision_number.asc())
        ).all())
        assert [r.revision_number for r in rows] == [1, 2]
        older_job_id, newer_job_id = int(rows[0].job_id or 0), int(rows[1].job_id or 0)

    # 先发布较新修订 v2，再让较旧修订 v1 完成并触发围栏拦截
    res_newer = handle_knowledge_summary_job(newer_job_id, _claim_job_for_test(newer_job_id, "claim-newer"))
    assert res_newer.status == "succeeded"
    res_older = handle_knowledge_summary_job(older_job_id, _claim_job_for_test(older_job_id, "claim-older"))
    assert res_older.status == "failed" and "superseded_fenced" in res_older.error_message

    with SessionLocal() as db:
        cur = list(db.scalars(
            select(KnowledgeSummary).where(
                KnowledgeSummary.project_id == data["project_id"],
                KnowledgeSummary.document_id == data["doc1_id"],
                KnowledgeSummary.is_current.is_(True),
            )
        ).all())
        assert len(cur) == 1 and cur[0].revision_number == 2


def test_ac12_source_change_cancel_fence_and_idempotency_conflict() -> None:
    """AC12：幂等键指纹冲突报 409、预览暴露全量/预算计划、源变更与取消任务均被围栏拦截。"""
    try:
        with SessionLocal() as db:
            data = _seed_workspace(db, "ac12")
            _insert_chat_model(db, data["org_id"])

            prev = preview_summary_job(
                db, data["tester_auth"], data["project_id"],
                SummaryJobPreviewRequest(scope_type="base", knowledge_base_id=data["kb_id"], max_batch_documents=1),
            )
            assert (prev.total_authorized, prev.selected_count, prev.remaining_count, prev.batch_size) == (2, 1, 1, 1)
            assert prev.scope_mode == "full_scope" and prev.continuation_available is True
            assert prev.budget_plan["planned_calls"] >= 1 and "within_policy" in prev.budget_plan

            req1 = SummaryJobCreateRequest(
                scope_type="document", document_id=data["doc1_id"], idempotency_key="ac12-fixed-key"
            )
            j1 = enqueue_summary_job(db, data["tester_auth"], data["project_id"], req1, auto_dispatch=False)
            j1_dup = enqueue_summary_job(db, data["tester_auth"], data["project_id"], req1, auto_dispatch=False)
            assert j1_dup.deduplicated is True and j1_dup.job_id == j1.job_id

            req_conflict = SummaryJobCreateRequest(
                scope_type="document", document_id=data["doc2_id"], idempotency_key="ac12-fixed-key"
            )
            with pytest.raises(AppError) as idem_err:
                enqueue_summary_job(db, data["tester_auth"], data["project_id"], req_conflict, auto_dispatch=False)
            assert idem_err.value.status_code == 409 and idem_err.value.code == "IDEMPOTENCY_CONFLICT"

            j_cancel = enqueue_summary_job(
                db, data["tester_auth"], data["project_id"],
                SummaryJobCreateRequest(scope_type="document", document_id=data["doc2_id"], force_regenerate=True),
                auto_dispatch=False,
            )

        ctx_cancel = _claim_job_for_test(j_cancel.job_id, "claim-cancel")
        with SessionLocal() as db:
            cancel_summary_job(db, data["tester_auth"], data["project_id"], j_cancel.job_id)

        dummy_snap = TaskSnap(
            summary_id=j_cancel.summary_ids[0], project_id=data["project_id"], scope_type="document",
            scope_key=f"doc:{data['doc2_id']}:v1", scope_title="售后服务规范",
            expected_manifest_hash="any", allow_extractive_fallback=True,
        )
        dummy_res = SummaryRunResult(
            status="ready", payload=SummaryPayload(schema_version=1, abstract="取消前产出"), summary_text="x"
        )
        pub_status = _publish_with_cas(dummy_snap, dummy_res, ctx_cancel)
        assert pub_status == "cancelled"

        doc1_id = data["doc1_id"]

        def _mutating_adapter(
            _b: SummaryModelBinding, _sys: str, _usr: str, _mt: int, _to: float
        ) -> tuple[str, dict[str, Any]]:
            with SessionLocal() as inner_db:
                d = inner_db.get(KnowledgeDocument, doc1_id)
                assert d is not None
                d.content_hash = "ac12-mutated-hash"
                inner_db.commit()
            return (
                json.dumps({"schema_version": 1, "abstract": "源变更摘要", "source_facts": []}, ensure_ascii=False),
                {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            )

        set_summary_llm_adapter(_mutating_adapter)
        stale_out = handle_knowledge_summary_job(j1.job_id, _claim_job_for_test(j1.job_id, "claim-stale"))
        assert stale_out.status == "failed" and "stale_fenced" in stale_out.error_message
    finally:
        set_summary_llm_adapter(None)


def test_ac13_crash_recovery_resumes_from_partition_checkpoint() -> None:
    """AC13：分片 1 落盘检查点后模拟崩溃，恢复运行跳过分片 1 模型调用并单次原子发布。"""
    try:
        with SessionLocal() as db:
            data = _seed_workspace(db, "ac13")
            _insert_chat_model(db, data["org_id"])
            job_out = enqueue_summary_job(
                db, data["tester_auth"], data["project_id"],
                SummaryJobCreateRequest(scope_type="document", document_id=data["doc1_id"]),
                auto_dispatch=False,
            )
            job_id, summary_id = job_out.job_id, job_out.summary_ids[0]

        call_log: list[str] = []
        crash_once = {"armed": True}

        def _cp_adapter(
            _b: SummaryModelBinding, _sys: str, usr: str, _mt: int, _to: float
        ) -> tuple[str, dict[str, Any]]:
            usage = {"prompt_tokens": 30, "completion_tokens": 20, "total_tokens": 50}
            if "下单校验规则" in usr:
                call_log.append("s1")
                body = {
                    "schema_version": 1, "abstract": "分片1摘要",
                    "source_facts": [{"text": "上限99件", "evidence_ids": ["s1-e1"]}],
                }
                return json.dumps(body, ensure_ascii=False), usage
            if "支付超时规则" in usr:
                if crash_once["armed"]:
                    crash_once["armed"] = False
                    raise RuntimeError("模拟 Worker 在分片 2 发生进程崩溃")
                call_log.append("s2")
                body = {
                    "schema_version": 1, "abstract": "分片2摘要",
                    "source_facts": [{"text": "15分钟取消", "evidence_ids": ["s2-e1"]}],
                }
                return json.dumps(body, ensure_ascii=False), usage
            call_log.append("synthesis")
            body = {
                "schema_version": 1, "abstract": "完整综合摘要",
                "source_facts": [
                    {"text": "上限99件", "evidence_ids": ["s1-e1"]},
                    {"text": "15分钟取消", "evidence_ids": ["s2-e1"]},
                ],
            }
            syn_usage = {"prompt_tokens": 40, "completion_tokens": 25, "total_tokens": 65}
            return json.dumps(body, ensure_ascii=False), syn_usage

        set_summary_llm_adapter(_cp_adapter)
        with pytest.raises(RuntimeError, match="模拟 Worker 在分片 2 发生进程崩溃"):
            handle_knowledge_summary_job(job_id, _claim_job_for_test(job_id, "claim-crash-1", attempt_no=1))

        with SessionLocal() as db:
            job = db.get(Job, job_id)
            assert job is not None
            cps = (job.result_summary or {}).get("checkpoints", {}).get(str(summary_id), {})
            assert "section:s1" in (cps.get("partitions") or {})
            row_mid = db.get(KnowledgeSummary, summary_id)
            assert row_mid is not None and row_mid.is_current is False

        # 恢复运行：跳过 s1 模型调用，仅执行 s2 与 synthesis 并单次发布
        outcome = handle_knowledge_summary_job(job_id, _claim_job_for_test(job_id, "claim-recover-2", attempt_no=2))
        assert outcome.status == "succeeded"
        assert (call_log.count("s1"), call_log.count("s2"), call_log.count("synthesis")) == (1, 1, 1)

        # 重复执行已发布任务绝不将 is_current=True 回退为 running
        replay_ctx = _claim_job_for_test(job_id, "claim-replay-3", attempt_no=3)
        assert handle_knowledge_summary_job(job_id, replay_ctx).status == "succeeded"
        assert call_log.count("s1") == 1

        with SessionLocal() as db:
            rows = list(db.scalars(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_id)).all())
            assert len(rows) == 1 and rows[0].is_current is True and rows[0].generation_status == "ready"
    finally:
        set_summary_llm_adapter(None)


def test_ac14_rq_worker_clean_registration_and_queue_routing() -> None:
    """AC14：独立 RQ Worker 注册全部执行器后包含 knowledge_summary，且 worker.py 不依赖 FastAPI 路由。"""
    registered = register_all_handlers()
    assert "knowledge_summary" in registered
    assert resolve_queue("knowledge_summary") == "atp_background"

    worker_path = pathlib.Path(__file__).resolve().parents[2] / "app/modules/knowledge/summaries/worker.py"
    tree = ast.parse(worker_path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not any(mod.startswith("fastapi") or mod.endswith(".router") for mod in imported)
