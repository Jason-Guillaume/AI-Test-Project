"""知识中心 V2 生产路径集成测试：批续跑与自动摘要生命周期（IT08–IT13）。"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core.database import SessionLocal
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.auto_scheduler import (
    reconcile_pending_auto_summaries,
    record_auto_summary_intent,
    schedule_auto_summary_after_commit,
)
from app.modules.knowledge.summaries.jobs import set_summary_llm_adapter
from tests.knowledge.integration_helpers import (
    add_doc_with_sections,
    bulk_add_docs,
    insert_chat_model,
    login_headers,
    make_block,
    make_counting_adapter,
    seed_project_env,
)

_DOC_MARKER_RE = re.compile(r"DOC_MARKER_(\d+)")


def _summary_job_count(db: Any, project_id: int) -> int:
    stmt = select(Job).where(Job.project_id == project_id, Job.job_type == "knowledge_summary")
    return len(list(db.scalars(stmt).all()))


def _run_continuation_chain(
    client: TestClient, headers: dict[str, str], project_id: int, kb_id: int,
    *, batch_size: int = 20, max_rounds: int = 20,
) -> tuple[list[dict[str, Any]], int]:
    """通过真实 HTTP `/summary-jobs` + `/continue` 跑完整个多批次链路并返回各批状态与批次数。"""
    resp = client.post(
        f"/api/v1/projects/{project_id}/knowledge/summary-jobs", headers=headers,
        json={
            "scope_type": "base", "knowledge_base_id": kb_id,
            "max_batch_documents": batch_size, "allow_extractive_fallback": False,
        },
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job_id"]
    execution_engine.wait_idle(timeout=30.0)

    snapshots: list[dict[str, Any]] = []
    for _ in range(max_rounds):
        st = client.get(f"/api/v1/projects/{project_id}/knowledge/summary-jobs/{job_id}", headers=headers)
        assert st.status_code == 200
        body = st.json()
        snapshots.append(body)
        if not (body.get("continuation") or {}).get("continuation_available"):
            break
        cont = client.post(
            f"/api/v1/projects/{project_id}/knowledge/summary-jobs/{job_id}/continue",
            headers=headers, json={"max_batch_documents": batch_size},
        )
        assert cont.status_code == 201, cont.text
        job_id = cont.json()["job_id"]
        execution_engine.wait_idle(timeout=30.0)
    return snapshots, len(snapshots)


def test_continuation_traverses_full_scope_without_duplicate_doc_calls(client: TestClient) -> None:
    """IT08：45 篇文档经 3 批（20->40->45）且 305 篇文档经 16 批完整覆盖，零重复文档调用。"""
    doc_hits: list[int] = []
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(
        make_counting_adapter(calls, on_call=lambda _n, p: doc_hits.extend(int(m) for m in _DOC_MARKER_RE.findall(p)))
    )
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-cont-small", summary_config={"max_calls": 100})
            insert_chat_model(db, org_id=env["org_id"])
            bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=45, prefix="续跑文档")

        headers = login_headers(client, env["username"])
        snaps, batch_cnt = _run_continuation_chain(client, headers, env["project_id"], env["kb_id"], batch_size=20)
        assert batch_cnt == 3
        assert [s["coverage_processed"] for s in snaps] == [20, 40, 45]
        assert all(s["coverage_total"] == 45 for s in snaps)
        assert len(doc_hits) == 45 and len(set(doc_hits)) == 45, (
            f"存在重复或遗漏文档调用：{len(doc_hits)} / {len(set(doc_hits))}，命中={doc_hits[:10]}"
        )

        with SessionLocal() as db:
            cur = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == env["project_id"],
                    KnowledgeSummary.scope_type == "base",
                    KnowledgeSummary.is_current.is_(True),
                )
            )
            assert cur is not None and cur.generation_status == "ready"
            assert cur.coverage_processed == 45 and cur.coverage_total == 45

        doc_hits.clear()
        calls.clear()
        with SessionLocal() as db:
            env_big = seed_project_env(
                db,
                slug="it-cont-large",
                summary_config={
                    "max_calls": 1000,
                    "max_input_tokens": 500000,
                    "max_output_tokens": 200000,
                    "max_wall_clock_seconds": 600,
                },
            )
            insert_chat_model(db, org_id=env_big["org_id"])
            bulk_add_docs(db, project_id=env_big["project_id"], kb_id=env_big["kb_id"], count=305, prefix="超大续跑")

        snaps_big, batch_cnt_big = _run_continuation_chain(
            client, login_headers(client, env_big["username"]), env_big["project_id"], env_big["kb_id"], batch_size=20
        )
        assert batch_cnt_big == 16
        assert snaps_big[-1]["coverage_processed"] == 305 and snaps_big[-1]["coverage_total"] == 305
        assert len(doc_hits) == 305 and len(set(doc_hits)) == 305
    finally:
        set_summary_llm_adapter(None)


def test_continuation_restart_and_duplicate_continue_is_idempotent(client: TestClient) -> None:
    """IT09：首批完成后重复调用 `/continue` 幂等返回同一 job_id，不重放已完成文档并保留 root_job_id。"""
    doc_hits: list[int] = []
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(
        make_counting_adapter(calls, on_call=lambda _n, p: doc_hits.extend(int(m) for m in _DOC_MARKER_RE.findall(p)))
    )
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-cont-idem", summary_config={"max_calls": 100})
            insert_chat_model(db, org_id=env["org_id"])
            bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=45, prefix="幂等续跑")

        headers = login_headers(client, env["username"])
        first_resp = client.post(
            f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs", headers=headers,
            json={
                "scope_type": "base", "knowledge_base_id": env["kb_id"],
                "max_batch_documents": 20, "allow_extractive_fallback": False,
            },
        )
        assert first_resp.status_code == 201
        root_id = first_resp.json()["job_id"]
        execution_engine.wait_idle(timeout=20.0)
        assert len(doc_hits) == 20, f"首批 20 篇文档应全部经模型处理，实际命中={doc_hits}"

        cont_a = client.post(
            f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{root_id}/continue",
            headers=headers, json={"max_batch_documents": 20},
        )
        assert cont_a.status_code == 201
        second_id = cont_a.json()["job_id"]
        execution_engine.wait_idle(timeout=20.0)
        calls_after_second = len(calls)

        cont_b = client.post(
            f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{root_id}/continue",
            headers=headers, json={"max_batch_documents": 20},
        )
        assert cont_b.status_code == 201 and cont_b.json()["job_id"] == second_id
        assert cont_b.json()["deduplicated"] is True and cont_b.json()["root_job_id"] == root_id
        assert len(calls) == calls_after_second and len(doc_hits) == 40 and len(set(doc_hits)) == 40
    finally:
        set_summary_llm_adapter(None)


def test_continuation_membership_drift_and_cancel_fences_prior_current(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IT10：批次间成员漂移或取消续跑批次必须围栏拦截，且保护先前有效 current 摘要。"""
    set_summary_llm_adapter(make_counting_adapter([]))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-cont-fence", summary_config={"max_calls": 100})
            insert_chat_model(db, org_id=env["org_id"])
            bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=25, prefix="漂移围栏")

        headers = login_headers(client, env["username"])
        first = client.post(
            f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs", headers=headers,
            json={"scope_type": "base", "knowledge_base_id": env["kb_id"], "max_batch_documents": 20},
        )
        assert first.status_code == 201
        root_id = first.json()["job_id"]
        execution_engine.wait_idle(timeout=20.0)

        with SessionLocal() as db:
            prior = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == env["project_id"],
                    KnowledgeSummary.scope_type == "base",
                    KnowledgeSummary.is_current.is_(True),
                )
            )
            assert prior is not None and prior.generation_status == "partial"
            prior_id = prior.id
            bulk_add_docs(db, project_id=env["project_id"], kb_id=env["kb_id"], count=1, prefix="中途插入文档")

        drifted = client.post(
            f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{root_id}/continue",
            headers=headers, json={"max_batch_documents": 20},
        )
        assert drifted.status_code == 409

        with SessionLocal() as db:
            extra = db.scalar(
                select(KnowledgeDocument).where(
                    KnowledgeDocument.project_id == env["project_id"], KnowledgeDocument.title == "中途插入文档-1"
                )
            )
            assert extra is not None
            extra.deleted_at = datetime.now(UTC)
            db.commit()

        monkeypatch.setattr(execution_engine, "dispatch_pending_jobs", lambda: None)
        cont = client.post(
            f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{root_id}/continue",
            headers=headers, json={"max_batch_documents": 20},
        )
        assert cont.status_code == 201
        cancel = client.post(
            f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{cont.json()['job_id']}/cancel",
            headers=headers,
        )
        assert cancel.status_code == 200
        monkeypatch.undo()

        with SessionLocal() as db:
            cur = db.scalar(
                select(KnowledgeSummary).where(
                    KnowledgeSummary.project_id == env["project_id"],
                    KnowledgeSummary.scope_type == "base",
                    KnowledgeSummary.is_current.is_(True),
                )
            )
            assert cur is not None and cur.id == prior_id
    finally:
        set_summary_llm_adapter(None)


def test_async_upload_http_defers_summary_until_index_worker_commits(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IT11：前端等价 HTTP 异步上传 + auto_summarize=True，提交前 0 摘要任务，index worker 提交后恰好 1 条。"""
    with SessionLocal() as db:
        env = seed_project_env(db, slug="it-http-upload", summary_config={"auto_summarize": True})
        insert_chat_model(db, org_id=env["org_id"])

    monkeypatch.setattr(execution_engine, "dispatch_pending_jobs", lambda: None)
    resp = client.post(
        f"/api/v1/projects/{env['project_id']}/knowledge/documents/upload",
        headers=login_headers(client, env["username"]),
        files={"file": ("order_rules.md", "# 订单规则\n\n下单必须校验库存与额度。\n".encode(), "text/markdown")},
        data={"knowledge_base_id": str(env["kb_id"]), "category": "requirement", "async_index": "true"},
    )
    assert resp.status_code == 201, resp.text
    doc_id = resp.json()["id"]

    with SessionLocal() as db:
        assert _summary_job_count(db, env["project_id"]) == 0

    monkeypatch.undo()
    execution_engine.dispatch_pending_jobs()
    execution_engine.wait_idle(timeout=15.0)

    with SessionLocal() as db:
        doc = db.get(KnowledgeDocument, doc_id)
        assert doc is not None and doc.parse_status == "parsed" and doc.index_status == "indexed"
        assert _summary_job_count(db, env["project_id"]) == 1


def test_auto_summary_event_matrix_zero_unauthorized_calls() -> None:
    """IT12：事件矩阵（关闭开关、解析失败、未变更重索引、停用模型、软删、历史存量）均零未授权调用。"""
    calls: list[dict[str, Any]] = []
    set_summary_llm_adapter(make_counting_adapter(calls))
    try:
        with SessionLocal() as db:
            env = seed_project_env(db, slug="it-event-matrix", summary_config={"auto_summarize": False})
            model_id = insert_chat_model(db, org_id=env["org_id"], is_active=True)
            doc_ok, _ = add_doc_with_sections(
                db, project_id=env["project_id"], kb_id=env["kb_id"], title="历史存量文档",
                sections=[("s1", "条款", [make_block("b1", "历史文档不应因开关切换被自动回填。")])],
            )
            r_off = schedule_auto_summary_after_commit(
                db, doc=doc_ok, org_id=env["org_id"], user_id=env["user_id"],
                trigger_event="document_created", auto_dispatch=False,
            )
            assert r_off["scheduled"] is False and r_off["reason"] == "auto_summarize_disabled"

            kb = db.get(KnowledgeBase, env["kb_id"])
            assert kb is not None
            kb.summary_config_json = {"auto_summarize": True}
            db.commit()
            rec_empty = reconcile_pending_auto_summaries(
                db, env["project_id"], org_id=env["org_id"], knowledge_base_id=env["kb_id"], auto_dispatch=False
            )
            assert rec_empty["scanned"] == 0 and rec_empty["dispatched"] == 0

            doc_fail, _ = add_doc_with_sections(
                db, project_id=env["project_id"], kb_id=env["kb_id"], title="解析失败文档",
                sections=[("sf", "空", [make_block("bf", "x")])],
            )
            doc_fail.parse_status = "failed"
            db.commit()
            r_fail = schedule_auto_summary_after_commit(
                db, doc=doc_fail, org_id=env["org_id"], user_id=env["user_id"],
                trigger_event="document_uploaded", auto_dispatch=False,
            )
            assert r_fail["scheduled"] is False and r_fail["reason"] == "source_not_eligible"

            r_same = schedule_auto_summary_after_commit(
                db, doc=doc_ok, org_id=env["org_id"], user_id=env["user_id"],
                trigger_event="reindex_unchanged", source_or_scope_changed=False, auto_dispatch=False,
            )
            assert r_same["scheduled"] is False and r_same["reason"] == "source_unchanged"

            db.execute(text("UPDATE model_configs SET is_active = false WHERE id = :mid"), {"mid": model_id})
            db.commit()
            r_no_model = schedule_auto_summary_after_commit(
                db, doc=doc_ok, org_id=env["org_id"], user_id=env["user_id"],
                trigger_event="document_created", auto_dispatch=False,
            )
            assert r_no_model["scheduled"] is False and r_no_model["reason"] == "model_unconfigured_blocked"

            db.execute(text("UPDATE model_configs SET is_active = true WHERE id = :mid"), {"mid": model_id})
            doc_ok.deleted_at = datetime.now(UTC)
            db.commit()
            r_del = schedule_auto_summary_after_commit(
                db, doc=doc_ok, org_id=env["org_id"], user_id=env["user_id"],
                trigger_event="document_created", auto_dispatch=False,
            )
            assert r_del["scheduled"] is False and r_del["reason"] == "source_not_eligible"
            assert _summary_job_count(db, env["project_id"]) == 0
        assert len(calls) == 0
    finally:
        set_summary_llm_adapter(None)


def test_reconcile_pending_auto_summaries_recovers_crash_without_backfill(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """IT13：崩溃遗留 pending 意图可被补偿精确恢复 1 条任务且不回填历史；调度异常不破坏上传 HTTP 201。"""
    with SessionLocal() as db:
        env = seed_project_env(db, slug="it-reconcile", summary_config={"auto_summarize": True})
        insert_chat_model(db, org_id=env["org_id"])
        add_doc_with_sections(
            db, project_id=env["project_id"], kb_id=env["kb_id"], title="无意图历史文档",
            sections=[("sl", "历史", [make_block("bl", "历史文档无 auto_summary_intent。")])],
        )
        pending_doc, _ = add_doc_with_sections(
            db, project_id=env["project_id"], kb_id=env["kb_id"], title="崩溃待补偿文档",
            sections=[("sp", "待补偿", [make_block("bp", "投影已提交但进程在入队前崩溃。")])],
        )
        record_auto_summary_intent(
            db, doc=pending_doc, projection_revision="proj:v1",
            trigger_event="async_index_completed", source_or_scope_changed=True,
        )
        db.commit()

        rec = reconcile_pending_auto_summaries(
            db, env["project_id"], org_id=env["org_id"], knowledge_base_id=env["kb_id"], auto_dispatch=False
        )
        assert rec["scanned"] == 1 and rec["dispatched"] == 1
        assert _summary_job_count(db, env["project_id"]) == 1

    monkeypatch.setattr(
        "app.modules.knowledge.summaries.auto_scheduler.enqueue_summary_job",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("模拟调度队列瞬时不可用")),
    )
    upload_resp = client.post(
        f"/api/v1/projects/{env['project_id']}/knowledge/documents/upload",
        headers=login_headers(client, env["username"]),
        files={"file": ("resilient.md", "# 弹性上传\n\n即使入队失败上传也必须成功。\n".encode(), "text/markdown")},
        data={"knowledge_base_id": str(env["kb_id"]), "category": "requirement", "async_index": "false"},
    )
    assert upload_resp.status_code == 201, upload_resp.text
    with SessionLocal() as db:
        up_doc = db.get(KnowledgeDocument, upload_resp.json()["id"])
        assert up_doc is not None
        assert ((up_doc.metadata_json or {}).get("auto_summary_intent") or {}).get("state") == "dispatch_failed"
