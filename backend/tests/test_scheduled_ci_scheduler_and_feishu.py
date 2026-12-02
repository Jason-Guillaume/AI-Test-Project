"""定时 CI 流水线本地验收测试：覆盖 L04（时区定时调度、去重、防重叠、分布式锁）与 L06（飞书卡片、业务码、重试与重发）。"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.automation.models import Pipeline, PipelineRun
from app.modules.automation.pipeline_delivery import deliver_pipeline_run_notification, resend_pipeline_delivery
from app.modules.automation.schedule_dispatcher import dispatch_scheduled_occurrence
from app.modules.automation.scheduler import PipelineScheduler, preview_cron_occurrences
from app.modules.notifications.feishu_sender import (
    build_feishu_signature,
    build_pipeline_feishu_card,
    send_feishu_card_message,
)
from app.modules.system.models import User
from app.workers.scheduler_entry import RedisDistributedLock
from tests.conftest import create_admin_and_login, register_and_login


def _setup_project(client: TestClient, username: str) -> tuple[dict[str, str], int, int]:
    uid, token = create_admin_and_login(client, username, f"{username}@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    slug = f"org-{username.replace('_', '-')}"
    key = username.replace("_", "")[:10].upper()
    org = client.post("/api/v1/organizations", headers=headers, json={"name": f"Org-{username}", "slug": slug})
    assert org.status_code == 201, org.text
    proj = client.post(
        "/api/v1/projects",
        headers=headers,
        json={"organization_id": org.json()["id"], "name": f"Proj-{username}", "key": key},
    )
    assert proj.status_code == 201, proj.text
    return headers, proj.json()["id"], uid


def test_l04_timezone_occurrence_dedup_overlap_auth_and_redis_lock(client: TestClient) -> None:
    """L04：验证时区转换、发生键原子去重、重叠跳过、服务身份鉴权（无管理员隐式兜底）与 Redis 主锁互斥。"""
    h, pid, _uid = _setup_project(client, "ci_l04_owner")

    # 1. 时区转换：Asia/Shanghai 09:00 对应 01:00 UTC；既有 UTC 保持 09:00 UTC
    shanghai_occ = preview_cron_occurrences(
        "0 9 * * *",
        "Asia/Shanghai",
        count=2,
        base_time_utc=datetime(2026, 12, 2, 0, 0, tzinfo=UTC),
    )
    assert shanghai_occ[0]["utc"].startswith("2026-12-02T01:00:00")
    utc_occ = preview_cron_occurrences(
        "0 9 * * *",
        "UTC",
        count=2,
        base_time_utc=datetime(2026, 12, 2, 0, 0, tzinfo=UTC),
    )
    assert utc_occ[0]["utc"].startswith("2026-12-02T09:00:00")

    # 预览 API 校验
    prev_api = client.post(
        f"/api/v1/projects/{pid}/pipelines/cron-preview",
        headers=h,
        json={"cron": "0 9 * * *", "timezone": "Asia/Shanghai", "count": 3},
    )
    assert prev_api.status_code == 200 and prev_api.json()["valid"] is True
    assert len(prev_api.json()["occurrences"]) == 3

    with tempfile.TemporaryDirectory(prefix="atp_l04_ws_") as tmpdir:
        lp = client.post(
            f"/api/v1/projects/{pid}/local-projects",
            headers=h,
            json={"name": "l04-ws", "root_path": str(Path(tmpdir).resolve())},
        ).json()
        p_resp = client.post(
            f"/api/v1/projects/{pid}/pipelines",
            headers=h,
            json={
                "name": "定时防重流水线",
                "local_project_id": lp["id"],
                "definition_format": "yaml",
                "definition_yaml": "steps:\n  - id: s1\n    command: echo ok\n",
                "schedule_cron": "0 9 * * *",
                "schedule_timezone": "Asia/Shanghai",
                "schedule_enabled": True,
                "schedule_overlap_policy": "skip",
            },
        )
        assert p_resp.status_code == 201, p_resp.text
        pipe_id = p_resp.json()["id"]
        assert client.post(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/publish", headers=h, json={}).status_code == 200

        # 2. 同一计划 UTC 时刻重复触发（模拟双调度器故障切换），只生成 1 个 Run 与 Job
        t_slot_1 = datetime(2026, 12, 3, 1, 0, tzinfo=UTC)
        with SessionLocal() as db:
            e1 = dispatch_scheduled_occurrence(db, pipe_id, scheduled_for_utc=t_slot_1)
            e2 = dispatch_scheduled_occurrence(db, pipe_id, scheduled_for_utc=t_slot_1)
            assert e1 is not None and e2 is not None
            assert e1.outcome == "triggered"
            assert e1.id == e2.id
            assert e1.pipeline_run_id == e2.pipeline_run_id

            # 3. 活跃任务存在时，下一个计划时刻按 skip 策略跳过并记录原因
            run_row = db.get(PipelineRun, e1.pipeline_run_id)
            assert run_row is not None
            run_row.status = "running"
            db.commit()

            t_slot_2 = datetime(2026, 12, 4, 1, 0, tzinfo=UTC)
            e_overlap = dispatch_scheduled_occurrence(db, pipe_id, scheduled_for_utc=t_slot_2)
            assert e_overlap is not None and e_overlap.outcome == "skipped_overlap"
            assert "跳过本次定时触发" in e_overlap.reason

            # 4. 服务身份被取消权限（非项目成员且非管理员）时必须拒绝，严禁隐式管理员兜底
            run_row.status = "succeeded"
            db.commit()

        unauth_uid, _ = register_and_login(client, "l04_unauth", "l04_unauth@example.com")
        with SessionLocal() as db:
            pipe = db.get(Pipeline, pipe_id)
            assert pipe is not None
            pipe.schedule_service_user_id = unauth_uid
            db.commit()
            t_slot_3 = datetime(2026, 12, 5, 1, 0, tzinfo=UTC)
            e_unauth = dispatch_scheduled_occurrence(db, pipe_id, scheduled_for_utc=t_slot_3)
            assert e_unauth is not None and e_unauth.outcome == "skipped_unauthorized"

        # 调度事件审计接口可见全部记录
        evts = client.get(f"/api/v1/projects/{pid}/pipelines/{pipe_id}/schedule-events", headers=h)
        assert evts.status_code == 200
        outcomes = {e["outcome"] for e in evts.json()}
        assert {"triggered", "skipped_overlap", "skipped_unauthorized"}.issubset(outcomes)

    # 5. PipelineScheduler 指纹幂等（不重复重置未变更任务）与失效清理
    sched = PipelineScheduler()
    try:
        sched.sync_pipeline_schedule(pipeline_id=101, cron_expr="0 9 * * *", enabled=True, callback=lambda _id: None, timezone_name="Asia/Shanghai", schedule_revision=1)
        job_before = sched._scheduler.get_job("pipeline_schedule_101")
        sched.sync_pipeline_schedule(pipeline_id=101, cron_expr="0 9 * * *", enabled=True, callback=lambda _id: None, timezone_name="Asia/Shanghai", schedule_revision=1)
        job_after = sched._scheduler.get_job("pipeline_schedule_101")
        assert job_before is not None and job_after is not None and job_before.next_run_time == job_after.next_run_time
        assert sched.prune_stale_pipeline_jobs(set()) == 1
        assert sched._scheduler.get_job("pipeline_schedule_101") is None
    finally:
        sched.shutdown()

    # 6. 真实 Redis 分布式锁双调度器互斥验证（连接本机 Redis 6380）
    redis_url = os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:6380/1")
    lock_a = RedisDistributedLock(redis_url, key="atp:test:l04:leader_lock", ttl_seconds=15)
    lock_b = RedisDistributedLock(redis_url, key="atp:test:l04:leader_lock", ttl_seconds=15)
    try:
        assert lock_a.acquire() is True
        assert lock_b.acquire() is False
        assert lock_a.renew() is True
        assert lock_a.release() is True
        assert lock_b.acquire() is True
    finally:
        lock_a.release()
        lock_b.release()


def test_l06_feishu_card_payload_business_codes_retry_and_resend(client: TestClient) -> None:
    """L06：验证飞书卡片加签、成功/业务错误/超时/重试/防重与手动重发（不泄露敏感密钥）。"""
    h, pid, uid = _setup_project(client, "ci_l06_owner")
    captured: list[dict] = []

    # 1. 成功 + 验签 + 脱敏校验
    def _ok_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append(body)
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    card = build_pipeline_feishu_card(
        project_name="API 自动化项目",
        pipeline_name="每日回归",
        environment_name="Test",
        branch="test",
        commit_sha="abcdef1234567890",
        run_id=88,
        trigger_source="schedule",
        duration_ms=92000,
        pipeline_status="failed",
        canonical_summary={"total": 10, "passed": 8, "failed": 2, "broken": 0, "skipped": 0, "pass_rate_display": "80.00%"},
        allure_report_url="https://qa.example.com/api/v1/public/reports/tok/allure/1/view/index.html",
        mention_all=False,
    )
    assert card["msg_type"] == "interactive"
    assert card["card"]["header"]["template"] == "red"
    assert "<at id=all>" not in json.dumps(card, ensure_ascii=False)

    secret = "feishu-signing-secret-xyz"
    with httpx.Client(transport=httpx.MockTransport(_ok_handler)) as mock_client:
        res_ok = send_feishu_card_message(
            webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/test-hook",
            card_payload=card,
            signing_secret=secret,
            client_override=mock_client,
        )
    assert res_ok.status == "sent" and res_ok.business_code == 0 and res_ok.attempt_count == 1
    assert captured[0]["sign"] == build_feishu_signature(captured[0]["timestamp"], secret)
    assert secret not in json.dumps(captured[0])

    # 2. HTTP 200 但飞书业务码非 0 => failed
    with httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"code": 19021, "msg": "sign match fail"}))) as mock_client:
        res_biz = send_feishu_card_message(
            webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/test-hook",
            card_payload=card,
            client_override=mock_client,
        )
    assert res_biz.status == "failed" and res_biz.business_code == 19021

    # 3. 瞬态 503 重试后恢复成功
    calls = {"n": 0}

    def _flaky_handler(_r: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, text="upstream busy")
        return httpx.Response(200, json={"StatusCode": 0, "StatusMessage": "ok"})

    with httpx.Client(transport=httpx.MockTransport(_flaky_handler)) as mock_client:
        res_retry = send_feishu_card_message(
            webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/test-hook",
            card_payload=card,
            backoff_base_seconds=0.0,
            client_override=mock_client,
        )
    assert res_retry.status == "sent" and res_retry.attempt_count == 2

    # 4. 超时 => uncertain
    def _timeout_handler(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=req)

    with httpx.Client(transport=httpx.MockTransport(_timeout_handler)) as mock_client:
        res_to = send_feishu_card_message(
            webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/test-hook",
            card_payload=card,
            max_attempts=2,
            backoff_base_seconds=0.0,
            client_override=mock_client,
        )
    assert res_to.status == "uncertain" and res_to.attempt_count == 2

    # 5. 持久化去重 + 失败后手动重发（不重跑测试）
    ch = client.post(
        f"/api/v1/projects/{pid}/notification-channels",
        headers=h,
        json={
            "name": "飞书测试群",
            "channel_type": "feishu_bot",
            "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/test-hook",
            "signing_secret": secret,
            "subscribed_events": ["job_failed"],
            "is_enabled": True,
        },
    )
    assert ch.status_code == 201, ch.text
    ch_id = ch.json()["id"]

    with tempfile.TemporaryDirectory(prefix="atp_l06_ws_") as tmpdir:
        lp = client.post(
            f"/api/v1/projects/{pid}/local-projects",
            headers=h,
            json={"name": "l06-ws", "root_path": str(Path(tmpdir).resolve())},
        ).json()
        pipe = client.post(
            f"/api/v1/projects/{pid}/pipelines",
            headers=h,
            json={
                "name": "通知闭环流水线",
                "local_project_id": lp["id"],
                "definition_format": "yaml",
                "definition_yaml": "steps:\n  - id: s1\n    command: echo hi\n",
                "notify_channel_id": ch_id,
                "notify_on_events": ["succeeded", "failed"],
            },
        ).json()
        client.post(f"/api/v1/projects/{pid}/pipelines/{pipe['id']}/publish", headers=h, json={})
        run_out = client.post(
            f"/api/v1/projects/{pid}/pipelines/{pipe['id']}/trigger",
            headers=h,
            json={"branch": "main", "trigger_source": "manual"},
        ).json()

        with SessionLocal() as db:
            p_obj = db.get(Pipeline, pipe["id"])
            r_obj = db.get(PipelineRun, run_out["id"])
            assert p_obj is not None and r_obj is not None
            r_obj.status = "failed"
            r_obj.canonical_summary_json = {"total": 4, "passed": 3, "failed": 1, "broken": 0, "skipped": 0, "pass_rate_display": "75.00%"}
            db.commit()

            # 首次投递业务失败
            with httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"code": 999, "msg": "rate limit"}))) as mc:
                d1 = deliver_pipeline_run_notification(db, pipe=p_obj, p_run=r_obj, client_override=mc)
                assert d1 is not None and d1.status == "failed"

            # 手动重发恢复成功且累加 attempt_count
            user = db.get(User, uid)
            assert user is not None
            from app.core.deps import AuthContext

            auth = AuthContext(user_id=user.id, username=user.username, is_admin=True)
            with httpx.Client(transport=httpx.MockTransport(_ok_handler)) as mc:
                d2 = resend_pipeline_delivery(db, auth, pid, d1.id, client_override=mc)
                assert d2.status == "sent" and d2.attempt_count >= 2

            # 再次触发相同 delivery_key 不重复推送
            before_cnt = len(captured)
            with httpx.Client(transport=httpx.MockTransport(_ok_handler)) as mc:
                d3 = deliver_pipeline_run_notification(db, pipe=p_obj, p_run=r_obj, client_override=mc)
                assert d3 is not None and d3.id == d2.id
            assert len(captured) == before_cnt
