"""V4 OCI 沙箱部署防线与真实多进程 RQ Worker 并发竞争验证测试。"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from redis import Redis
from rq import Queue

from app.core.config import settings
from app.modules.agents.workspace_dispatch import _reserve_dispatch, execute_workspace_job
from app.modules.automation.script_isolation import execute_in_oci_container, isolation_capability
from app.workers.rq_worker import register_all_handlers
from tests.test_superagent_journeys import _bootstrap_workspace

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _find_cached_digest_image() -> str | None:
    if not shutil.which("docker"):
        return None
    try:
        proc = subprocess.run(
            ["docker", "images", "--digests", "--format", "{{.Repository}}@{{.Digest}}"],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        ref = line.strip()
        if ref.startswith("ai-test-project-backend@sha256:"):
            return ref
    return None


def _reachable_test_redis_url() -> str | None:
    candidates = [os.getenv("TEST_REDIS_URL") or settings.REDIS_URL, "redis://127.0.0.1:6380/2"]
    for raw in candidates:
        if not raw:
            continue
        base = raw.rsplit("/", 1)[0]
        url = f"{base}/2"
        try:
            with Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1) as conn:
                if conn.ping():
                    return url
        except Exception:  # noqa: BLE001
            continue
    return None


def test_v4_oci_compose_default_deny_and_timeout_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    # 1. 部署清单绝对不能将宿主 docker.sock 挂载给 API、Worker 或调度容器
    compose_text = (REPO_ROOT / "docker-compose.v2.yml").read_text(encoding="utf-8")
    assert "/var/run/docker.sock" not in compose_text
    assert "docker.sock" not in compose_text

    # 2. 默认空配置必须 fail-closed 拒绝脚本沙箱执行
    monkeypatch.setattr(settings, "SCRIPT_ISOLATION_BACKEND", "")
    assert isolation_capability()["enabled"] is False

    # 3. 定时流水线 Handler 注册不受影响
    handlers = register_all_handlers()
    assert len(handlers) >= 1

    # 4. 本机存在不可变摘要镜像时，验证真实 OCI 容器超时强杀与零残留容器
    image = _find_cached_digest_image()
    if image is None:
        pytest.skip("本机未缓存不可变摘要 OCI 镜像")
    monkeypatch.setattr(settings, "SCRIPT_ISOLATION_BACKEND", "oci")
    monkeypatch.setattr(settings, "SCRIPT_OCI_ALLOWED_IMAGES", image)
    monkeypatch.setattr(settings, "SCRIPT_OCI_DEFAULT_IMAGE", image)
    cap = isolation_capability()
    assert cap["enabled"] is True and cap["os_proven"] is True

    test_dir = tmp_path / "tests"
    test_dir.mkdir()
    sleep_test = test_dir / "test_hang.py"
    sleep_test.write_text("import time\ndef test_hang():\n    time.sleep(20)\n", encoding="utf-8")

    code, _out, _err, timed_out, _ms = execute_in_oci_container(
        capability=cap, workspace=tmp_path, rel_path="tests/test_hang.py",
        env_vars={"ATP_SECRET_TEST": "should-stay-in-env-file"}, timeout_seconds=2, job_id=990041,
    )
    assert timed_out is True
    assert code == 124
    leftover = subprocess.run(
        ["docker", "ps", "-a", "--filter", "label=atp.job_id=990041", "--format", "{{.ID}}"],
        capture_output=True, text=True, timeout=5,
    )
    assert leftover.stdout.strip() == ""


def test_v4_multiprocess_rq_workers_contention_and_stale_claim_fencing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis_url = _reachable_test_redis_url()
    if redis_url is None:
        pytest.skip("本机 Redis 未启动，跳过真实多进程 RQ Worker 竞争测试")

    from app.modules.agents import dag_scheduler, task_orchestrator

    # 屏蔽进程内测试线程调度器，让全部 Worker 作业交由真实独立 RQ Worker 子进程竞争消费
    monkeypatch.setattr(dag_scheduler, "launch_dag_scheduler", lambda *_a, **_kw: None)
    monkeypatch.setattr(task_orchestrator, "launch_dag_scheduler", lambda *_a, **_kw: None)

    headers, _tester, org_id, project_id = _bootstrap_workspace(client, "v4rq")
    for name, mid, tags, is_def in (
        ("RQ-Coord", "rq-coord", ["fast_chat"], True),
        ("RQ-Worker", "rq-worker", ["reasoning", "coding"], False),
    ):
        resp = client.post(
            f"/api/v1/organizations/{org_id}/models", headers=headers,
            json={"name": name, "model_id": mid, "provider": "test_double", "routing_tags": tags, "is_default": is_def},
        )
        assert resp.status_code == 201, resp.text

    # 创建包含 2 个并行节点 + 1 个依赖汇聚节点的任务（屏蔽线程调度，直接物化真实 Worker 与 Job 交由 RQ 进程消费）
    created = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=headers,
        json={
            "goal": "多进程 RQ 并发竞争与租约防重验证",
            "mode": "execute",
            "max_concurrency": 2,
            "nodes": [
                {"node_key": "branch_a", "title": "分支A", "role_template": "api_analyst", "inputs": {"skip_artifact": True}},
                {"node_key": "branch_b", "title": "分支B", "role_template": "case_designer", "inputs": {"skip_artifact": True}},
                {
                    "node_key": "join_c", "title": "汇聚节点", "role_template": "api_analyst",
                    "depends_on": ["branch_a", "branch_b"], "inputs": {"skip_artifact": True},
                },
            ],
        },
    )
    assert created.status_code == 201
    task_id = int(created.json()["task"]["id"])

    queue_name = f"atp_v4_contention_{uuid.uuid4().hex[:8]}"
    env = os.environ.copy()
    env.update({
        "ENVIRONMENT": "test",
        "DATABASE_URL": settings.DATABASE_URL,
        "REDIS_URL": redis_url,
        "SECRET_KEY": settings.SECRET_KEY,
        "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
    })

    def _run_two_rq_workers(claims: list[tuple[int, str, int]], include_stale: bool) -> list[str]:
        with Redis.from_url(redis_url) as conn:
            q = Queue(queue_name, connection=conn)
            q.empty()
            rq_jobs = []
            for job_id, claim, timeout in claims:
                rq_jobs.append(q.enqueue(execute_workspace_job, job_id, claim, job_timeout=timeout + 30))
                if include_stale:
                    # 同时注入重复合法投递与过期租约投递，验证咨询锁与租约围栏均不产生重复执行
                    rq_jobs.append(q.enqueue(execute_workspace_job, job_id, claim, job_timeout=30))
                    rq_jobs.append(q.enqueue(execute_workspace_job, job_id, f"stale-{claim}", job_timeout=30))
            procs = [
                subprocess.Popen(
                    [sys.executable, "-m", "app.workers.rq_worker", "--queues", queue_name, "--burst", "--name", f"v4-w{idx}-{uuid.uuid4().hex[:6]}"],
                    cwd=str(BACKEND_ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                for idx in (1, 2)
            ]
            for proc in procs:
                out, err = proc.communicate(timeout=45)
                assert proc.returncode == 0, f"RQ worker 异常退出: {out}\n{err}"
            results = [str(j.refresh() or j.return_value()) for j in rq_jobs]
            q.empty()
            return results

    # 第一波：3 个并发线程同时调用 _reserve_dispatch，仅应唯一领出 branch_a & branch_b
    with Redis.from_url(redis_url) as conn:
        q_check = Queue(queue_name, connection=conn)
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [pool.submit(_reserve_dispatch, task_id, q_check) for _ in range(3)]
            wave1_claims = [c for f in futs for c in f.result()]
    assert len(wave1_claims) == 2

    wave1_results = _run_two_rq_workers(wave1_claims, include_stale=True)
    # 6 个入队作业中：2 个真正执行完成，其余 4 个被围栏拦截为 stale_claim / already_running
    assert sum(1 for r in wave1_results if r not in {"stale_claim", "already_running"}) == 2
    assert sum(1 for r in wave1_results if r in {"stale_claim", "already_running"}) == 4

    # 第二波：汇聚节点 join_c 解锁并由双 RQ 进程竞争消费，随后完成整任务收尾
    wave2_claims = _reserve_dispatch(task_id)
    assert len(wave2_claims) == 1
    wave2_results = _run_two_rq_workers(wave2_claims, include_stale=False)
    assert len(wave2_results) == 1 and wave2_results[0] != "stale_claim"

    # 触发 DAG 终态聚合
    assert _reserve_dispatch(task_id) == []

    detail = client.get(f"/api/v1/projects/{project_id}/superagent/tasks/{task_id}", headers=headers)
    assert detail.status_code == 200
    body = detail.json()
    assert body["task"]["phase"] == "completed"
    assert all(w["phase"] == "completed" and w["attempt_no"] == 1 for w in body["workers"])
