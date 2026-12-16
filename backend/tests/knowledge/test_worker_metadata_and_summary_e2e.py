"""D01 回归测试：独立 Worker ORM metadata 注册与摘要端到端链路（LD-D01-01~07）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.modules.agents.models import ModelConfig
from app.modules.execution.engine import execution_engine
from app.modules.execution.models import Job
from app.modules.execution.rq_routes import (
    AGENT_QUEUE,
    BACKGROUND_QUEUE,
    PIPELINE_QUEUE,
    consumer_queues,
    resolve_queue,
)
from app.modules.knowledge.reader_models import KnowledgeSummary
from app.modules.knowledge.summaries.budget import SummaryBudgetLedger, SummaryBudgetPolicy
from app.modules.knowledge.summaries.model_binding import (
    SummaryLLMError,
    call_summary_llm,
    resolve_effective_summary_model,
)
from tests.knowledge.integration_helpers import (
    add_doc_with_sections,
    insert_chat_model,
    login_headers,
    make_block,
    seed_project_env,
)

BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_TEST_REDIS_URL = os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:6380/15")


def _worker_env(redis_url: str | None = None) -> dict[str, str]:
    """构造独立 Worker 子进程环境（共享当前测试库，隔离进程内存）。"""
    env = dict(os.environ)
    env["DATABASE_URL"] = os.environ["DATABASE_URL"]
    env["ENVIRONMENT"] = "test"
    env["SECRET_KEY"] = os.environ["SECRET_KEY"]
    env["PYTHONPATH"] = str(BACKEND_DIR)
    if redis_url:
        env["REDIS_URL"] = redis_url
        env["EXECUTION_DISPATCH_MODE"] = "rq"
    return env


def _run_fresh_worker_job(job_id: int) -> subprocess.CompletedProcess[str]:
    """在全新独立 Python 进程中仅加载 rq_worker handlers 并完成真实 claim + 执行（绝不导入 app.main）。"""
    code = (
        "import sys\n"
        "from app.workers.rq_worker import register_all_handlers\n"
        "from app.modules.execution.engine import execution_engine\n"
        "register_all_handlers()\n"
        "assert 'app.main' not in sys.modules, 'Worker 不得导入 FastAPI 主应用'\n"
        "claimed = execution_engine.dispatch_pending_jobs()\n"
        f"assert {int(job_id)} in claimed, f'未认领目标任务: {{claimed}}'\n"
        "execution_engine.wait_idle(timeout=20.0)\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND_DIR),
        env=_worker_env(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _redis_available(url: str) -> bool:
    try:
        from redis import Redis

        with Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1) as conn:
            return bool(conn.ping())
    except Exception:
        return False


def test_ld_d01_01_fresh_worker_cold_start_registers_all_metadata_without_api() -> None:
    """LD-D01-01：独立冷启动 Worker 进程加载 handlers 后必须注册 model_configs 且外键可解析。"""
    code = (
        "import json, sys\n"
        "from app.core.database import Base\n"
        "from app.workers.rq_worker import register_all_handlers\n"
        "handlers = register_all_handlers()\n"
        "sorted_tables = Base.metadata.sorted_tables\n"
        "print(json.dumps({\n"
        "    'handlers': handlers,\n"
        "    'table_count': len(Base.metadata.tables),\n"
        "    'sorted_count': len(sorted_tables),\n"
        "    'has_model_configs': 'model_configs' in Base.metadata.tables,\n"
        "    'has_knowledge_summaries': 'knowledge_summaries' in Base.metadata.tables,\n"
        "    'api_imported': 'app.main' in sys.modules,\n"
        "}))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND_DIR),
        env=_worker_env(),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"独立 Worker 冷启动失败: {proc.stderr}"
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["has_model_configs"] is True
    assert payload["has_knowledge_summaries"] is True
    assert payload["api_imported"] is False
    assert payload["table_count"] == payload["sorted_count"] >= 100
    assert "knowledge_summary" in payload["handlers"]


def test_ld_d01_02_empty_model_configs_fallback_off_in_fresh_worker(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LD-D01-02：空 model_configs + fallback=False 经真实 HTTP 入队后由独立 Worker 执行，终态一致且无 NoReferencedTableError。"""
    monkeypatch.setattr(execution_engine, "dispatch_pending_jobs", lambda: 0)
    with SessionLocal() as db:
        env = seed_project_env(db, slug="d01-02-off")
        doc, _ = add_doc_with_sections(
            db, project_id=env["project_id"], kb_id=env["kb_id"], title="无模型兜底关闭文档",
            sections=[("sec_1", "核心约束", [make_block("b1", "接口鉴权必须校验租户隔离。")])],
        )
    headers = login_headers(client, env["username"])
    resp = client.post(
        f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs",
        headers=headers,
        json={
            "scope_type": "document",
            "knowledge_base_id": env["kb_id"],
            "document_id": doc.id,
            "allow_extractive_fallback": False,
        },
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job_id"]

    proc = _run_fresh_worker_job(job_id)
    assert proc.returncode == 0, f"独立 Worker 执行异常: {proc.stderr}"
    assert "NoReferencedTableError" not in proc.stderr

    with SessionLocal() as db:
        job = db.get(Job, job_id)
        row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_id))
        assert job is not None and row is not None
        assert job.status == "failed"
        assert row.generation_status == "failed"
        assert row.is_current is False
        assert row.failure_category in ("model_unavailable", "all_partitions_failed")
        assert row.failure_message
        assert int((job.usage_json or {}).get("calls") or 0) == 0


def test_ld_d01_03_empty_model_configs_fallback_on_in_fresh_worker(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LD-D01-03：空 model_configs + fallback=True 经真实 HTTP 入队后由独立 Worker 执行，确定性抽取发布且 0 外部调用。"""
    monkeypatch.setattr(execution_engine, "dispatch_pending_jobs", lambda: 0)
    with SessionLocal() as db:
        env = seed_project_env(db, slug="d01-03-on")
        doc, _ = add_doc_with_sections(
            db, project_id=env["project_id"], kb_id=env["kb_id"], title="无模型兜底开启文档",
            sections=[("sec_1", "核心条款", [make_block("b1", "订单超时 15 分钟自动关闭并释放库存。")])],
        )
    headers = login_headers(client, env["username"])
    resp = client.post(
        f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs",
        headers=headers,
        json={
            "scope_type": "document",
            "knowledge_base_id": env["kb_id"],
            "document_id": doc.id,
            "allow_extractive_fallback": True,
        },
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job_id"]

    proc = _run_fresh_worker_job(job_id)
    assert proc.returncode == 0, f"独立 Worker 执行异常: {proc.stderr}"
    assert "NoReferencedTableError" not in proc.stderr

    detail = client.get(f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{job_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["status"] == "succeeded"

    with SessionLocal() as db:
        row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_id))
        job = db.get(Job, job_id)
        assert row is not None and job is not None
        assert row.generation_status in ("ready", "partial")
        assert row.is_current is True
        assert int((job.usage_json or {}).get("calls") or 0) == 0


def test_ld_d01_04_negative_model_security_and_ssrf_guard(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LD-D01-04：preview 无模型、未知/禁用/越权模型、非测试环境禁止 test_double 与私网 SSRF 拦截。"""
    with SessionLocal() as db:
        env1 = seed_project_env(db, slug="d01-04-org1")
        env2 = seed_project_env(db, slug="d01-04-org2")
        doc, _ = add_doc_with_sections(
            db, project_id=env1["project_id"], kb_id=env1["kb_id"], title="安全边界文档",
            sections=[("sec_1", "权限条款", [make_block("b1", "禁止跨组织访问模型配置。")])],
        )
        other_org_model_id = insert_chat_model(db, org_id=env2["org_id"], name="他组织模型")
        disabled_model_id = insert_chat_model(db, org_id=env1["org_id"], name="已禁用模型")
        row = db.get(ModelConfig, disabled_model_id)
        assert row is not None
        row.is_active = False
        db.commit()

    headers = login_headers(client, env1["username"])
    preview = client.post(
        f"/api/v1/projects/{env1['project_id']}/knowledge/summary-jobs/preview",
        headers=headers,
        json={"scope_type": "document", "knowledge_base_id": env1["kb_id"], "document_id": doc.id},
    )
    assert preview.status_code == 200
    assert preview.json()["model_available"] is False

    for bad_model_id, expected_status in (
        (999999, 404),
        (other_org_model_id, 404),
        (disabled_model_id, 400),
    ):
        r = client.post(
            f"/api/v1/projects/{env1['project_id']}/knowledge/summary-jobs",
            headers=headers,
            json={
                "scope_type": "document",
                "knowledge_base_id": env1["kb_id"],
                "document_id": doc.id,
                "model_config_id": bad_model_id,
                "allow_extractive_fallback": True,
            },
        )
        assert r.status_code == expected_status, f"model_id={bad_model_id} 应返回 {expected_status}，实际={r.status_code} ({r.text})"
        if expected_status == 404:
            assert r.json()["code"] == "SUMMARY_MODEL_NOT_FOUND"

    # 验证 SSRF 防护对 loopback/私网仍然生效，且生产环境不可误启用 test_double
    with SessionLocal() as db:
        ssrf_model_id = insert_chat_model(db, org_id=env1["org_id"], name="私网地址模型", provider="openai")
        ssrf_row = db.get(ModelConfig, ssrf_model_id)
        assert ssrf_row is not None
        ssrf_row.base_url = "http://127.0.0.1:9999/v1"
        db.commit()
        binding = resolve_effective_summary_model(db, env1["org_id"], override_model_id=ssrf_model_id)
        ledger = SummaryBudgetLedger(SummaryBudgetPolicy(max_calls=2))
        with pytest.raises(SummaryLLMError) as exc_info:
            call_summary_llm(binding, system_prompt="sys", user_prompt="usr", budget_ledger=ledger)
        assert exc_info.value.failure_category == "ssrf_blocked"

        td_model_id = insert_chat_model(db, org_id=env1["org_id"], name="测试替身模型", provider="test_double")
        td_binding = resolve_effective_summary_model(db, env1["org_id"], override_model_id=td_model_id)
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setattr(settings, "ENVIRONMENT", "production")
        with pytest.raises(SummaryLLMError):
            call_summary_llm(td_binding, system_prompt="sys", user_prompt="usr", budget_ledger=SummaryBudgetLedger(SummaryBudgetPolicy(max_calls=2)))


def test_ld_d01_05_real_rq_worker_e2e_with_deterministic_test_double(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LD-D01-05：API -> 真实 Redis RQ 队列 -> 独立 `python -m app.workers.rq_worker --burst` 子进程完整闭环。"""
    if not _redis_available(DEFAULT_TEST_REDIS_URL):
        pytest.skip(f"本地测试 Redis ({DEFAULT_TEST_REDIS_URL}) 不可达，跳过 RQ 子进程集成用例")

    from redis import Redis
    from rq import Queue

    with Redis.from_url(DEFAULT_TEST_REDIS_URL) as rconn:
        rconn.flushdb()

    monkeypatch.setattr(settings, "REDIS_URL", DEFAULT_TEST_REDIS_URL)
    monkeypatch.setattr(execution_engine, "dispatch_pending_jobs", lambda: [])

    with SessionLocal() as db:
        env = seed_project_env(db, slug="d01-05-rq", summary_config={"max_calls": 5})
        model_id = insert_chat_model(db, org_id=env["org_id"], name="确定性替身模型", provider="test_double")
        doc, _ = add_doc_with_sections(
            db, project_id=env["project_id"], kb_id=env["kb_id"], title="RQ 独立进程摘要验证文档",
            sections=[("sec_1", "业务规则", [make_block("b1", "所有关键变更必须记录审计日志。")])],
        )

    headers = login_headers(client, env["username"])
    resp = client.post(
        f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs",
        headers=headers,
        json={
            "scope_type": "document",
            "knowledge_base_id": env["kb_id"],
            "document_id": doc.id,
            "model_config_id": model_id,
            "allow_extractive_fallback": False,
        },
    )
    assert resp.status_code == 201, resp.text
    job_id = resp.json()["job_id"]

    # 真实 claim（置为 running + 租约令牌）并按生产路由推入真实 RQ `atp_background` 队列
    with SessionLocal() as db:
        from datetime import UTC, datetime, timedelta

        job = db.get(Job, job_id)
        assert job is not None
        job.status = "running"
        job.worker_id = "atp-d01-test-worker"
        job.claim_token = "tok-d01-05-rq"
        job.attempt_no = 1
        job.lease_expires_at = datetime.now(UTC) + timedelta(minutes=5)
        db.commit()

    with Redis.from_url(DEFAULT_TEST_REDIS_URL) as rconn:
        q = Queue(resolve_queue("knowledge_summary"), connection=rconn)
        q.enqueue(
            "app.modules.execution.engine.execute_job_by_id",
            job_id,
            "tok-d01-05-rq",
            job_id=f"atp-d01-05-{job_id}",
        )

    proc = subprocess.run(
        [sys.executable, "-m", "app.workers.rq_worker", "--queues", BACKGROUND_QUEUE, "--burst", "--name", "atp-d01-test-worker"],
        cwd=str(BACKEND_DIR),
        env=_worker_env(DEFAULT_TEST_REDIS_URL),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"独立 RQ Worker 退出异常: stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "NoReferencedTableError" not in proc.stderr

    # 校验 HTTP 查询与 DB 终态、预算调用计数一致
    detail = client.get(f"/api/v1/projects/{env['project_id']}/knowledge/summary-jobs/{job_id}", headers=headers)
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "succeeded"
    assert int((body.get("usage") or {}).get("calls") or 0) >= 1

    with SessionLocal() as db:
        row = db.scalar(select(KnowledgeSummary).where(KnowledgeSummary.job_id == job_id))
        job = db.get(Job, job_id)
        assert row is not None and job is not None
        assert row.generation_status == "ready"
        assert row.is_current is True
        assert int((job.usage_json or {}).get("calls") or 0) == int((body.get("usage") or {}).get("calls") or 0)
        assert int((job.usage_json or {}).get("in_flight_calls") or 0) == 0


def test_ld_d01_07_three_lane_queue_routing_smoke() -> None:
    """LD-D01-07：三队列路由与消费清单未退化。"""
    assert resolve_queue("knowledge_summary") == BACKGROUND_QUEUE
    assert resolve_queue("knowledge_index") == BACKGROUND_QUEUE
    assert resolve_queue("superagent_worker") == AGENT_QUEUE
    assert resolve_queue("pipeline") == PIPELINE_QUEUE
    queues = consumer_queues()
    assert {AGENT_QUEUE, PIPELINE_QUEUE, BACKGROUND_QUEUE}.issubset(set(queues))
