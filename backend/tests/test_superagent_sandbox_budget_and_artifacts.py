"""F3 真实 OCI 容器隔离、F4 预算/未知定价/分布式限流与 F5 事务性产物与文件补偿测试。"""
from __future__ import annotations

import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.agents.artifact_service import ArtifactService
from app.modules.agents.budget_ledger import reconcile_task_budget, reserve_task_budget
from app.modules.agents.closure_models import (
    SuperAgentArtifactItemCommit,
    SuperAgentBudgetReservation,
    SuperAgentFileWriteIntent,
)
from app.modules.agents.generated_artifact import validate_script_body
from app.modules.agents.models import ModelConfig
from app.modules.agents.workspace_models import SuperAgentTask
from app.modules.automation.script_isolation import (
    execute_in_oci_container,
    isolation_capability,
    script_workspace,
    validate_no_symlink_escape,
)
from tests.test_superagent_journeys import _bootstrap_workspace
from tests.test_superagent_model_runtime import _model


def _find_pytest_oci_image() -> str | None:
    if not shutil.which("docker"):
        return None
    proc = subprocess.run(
        ["docker", "images", "--digests", "--format", "{{.Repository}}@{{.Digest}}"],
        capture_output=True,
        text=True,
        timeout=5,
    )
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        ref = line.strip()
        if ref.startswith("ai-test-project-backend@sha256:"):
            return ref
    return None


def test_f3_oci_isolation_proves_rootfs_network_nonroot_and_symlink_blocks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    # 未配置不可变摘要镜像时，OCI 后端保持关闭（SCRIPT_SANDBOX_UNAVAILABLE）
    monkeypatch.setattr(settings, "SCRIPT_ISOLATION_BACKEND", "oci")
    monkeypatch.setattr(settings, "SCRIPT_OCI_ALLOWED_IMAGES", "python:3.12-slim")
    monkeypatch.setattr(settings, "SCRIPT_OCI_DEFAULT_IMAGE", "python:3.12-slim")
    cap_mutable = isolation_capability()
    assert cap_mutable["enabled"] is False and "sha256" in str(cap_mutable["reason"])

    # 符号链接逃逸检查
    (tmp_path / "tests").mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("assert True\n", encoding="utf-8")
    link = tmp_path / "tests" / "test_escape.py"
    link.symlink_to(outside)
    with pytest.raises(AppError) as sym_err:
        validate_no_symlink_escape(tmp_path, link)
    assert sym_err.value.code == "SYMLINK_ESCAPE_BLOCKED"

    # 若本机存在带 pytest 的不可变摘要 OCI 镜像，执行真实容器边界演练
    image = _find_pytest_oci_image()
    if image is None:
        pytest.skip("本机未缓存带 pytest 的不可变摘要 OCI 镜像")

    monkeypatch.setattr(settings, "SCRIPT_OCI_ALLOWED_IMAGES", image)
    monkeypatch.setattr(settings, "SCRIPT_OCI_DEFAULT_IMAGE", image)
    cap = isolation_capability()
    assert cap["enabled"] is True and cap["os_proven"] is True and cap["network_denied"] is True

    # 良性边界对抗夹具：验证 non-root、只读根文件系统拒绝写入、默认拒绝网络、凭据可读且无宿主泄露
    probe_script = tmp_path / "tests" / "test_oci_boundary.py"
    probe_script.write_text(
        "import os, socket, pytest\n"
        "def test_non_root_and_readonly_rootfs():\n"
        "    assert os.getuid() == 65534\n"
        "    with pytest.raises(OSError):\n"
        "        open('/cannot_write_root.txt', 'w').write('x')\n"
        "def test_network_denied_by_default():\n"
        "    with pytest.raises(OSError):\n"
        "        socket.create_connection(('1.1.1.1', 80), timeout=1)\n"
        "def test_scoped_secret_env_injected():\n"
        "    assert os.environ.get('ATP_SCOPED_TOKEN') == 'ephemeral-token-value'\n",
        encoding="utf-8",
    )
    with script_workspace(cap, tmp_path, probe_script, "tests/test_oci_boundary.py") as (ws, _dst):
        exit_code, stdout, stderr, timed_out, _ms = execute_in_oci_container(
            capability=cap,
            workspace=ws,
            rel_path="tests/test_oci_boundary.py",
            env_vars={"ATP_SCOPED_TOKEN": "ephemeral-token-value"},
            timeout_seconds=25,
            job_id=99901,
        )
    assert timed_out is False, stderr
    assert exit_code == 0, f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
    assert "3 passed" in stdout


def test_f4_strict_cost_unknown_pricing_fail_closed_and_crash_reservation_recovery(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, tester, org_id, project_id = _bootstrap_workspace(client, "f4bud")
    model_id = _model(client, admin, org_id, "unpriced-model", ["fast_chat"])
    created = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={
            "goal": "严格成本上限验证",
            "mode": "plan_first",
            "cost_budget_usd": 0.5,
            "token_budget": 10000,
            "nodes": [{"node_key": "n1", "title": "节点", "role_template": "rag_researcher"}],
        },
    )
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]

    with SessionLocal() as db:
        task = db.get(SuperAgentTask, task_id)
        cfg = db.get(ModelConfig, model_id)
        assert task is not None and cfg is not None

        # 1. 严格成本受控任务 + 未知定价模型 -> 默认拒绝 402 PRICING_UNKNOWN_BLOCKED
        with pytest.raises(AppError) as blocked:
            reserve_task_budget(db, task, prompt_text="测试未知定价拒绝", model_cfg=cfg, role_name="worker")
        assert blocked.value.code == "PRICING_UNKNOWN_BLOCKED"

        # 2. 补充真实单价后预留成功，并验证重复核销不会双重扣减
        cfg.input_price_per_1k = 0.01
        cfg.output_price_per_1k = 0.02
        cfg.pricing_status = "known"
        db.commit()

        hold = reserve_task_budget(db, task, tokens=3000, cost=0.1, model_cfg=cfg, role_name="worker")
        assert hold["reservation_id"] is not None
        # 第一次核销为 estimated，计入 estimated_charged_tokens；第二次重复核销必须幂等忽略
        reconcile_task_budget(db, task, hold, 800, 0.02, charge_actual=False)
        reconcile_task_budget(db, task, hold, 800, 0.02, charge_actual=False)
        db.expire_all()
        reloaded = db.get(SuperAgentTask, task_id)
        assert reloaded is not None
        assert reloaded.usage_json.get("estimated_charged_tokens") == 800
        assert reloaded.usage_json.get("reserved_tokens") == 0

        # 3. 模拟进程崩溃遗留过期预留 -> 下一次预留自动过期回收并记为 uncertain_tokens
        stale_hold = reserve_task_budget(db, reloaded, tokens=2000, cost=0.05, model_cfg=cfg, role_name="worker")
        res_row = db.get(SuperAgentBudgetReservation, stale_hold["reservation_id"])
        assert res_row is not None
        res_row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=10)
        db.commit()

        fresh_hold = reserve_task_budget(db, reloaded, tokens=1000, cost=0.02, model_cfg=cfg, role_name="worker")
        reconcile_task_budget(db, reloaded, fresh_hold, 500, 0.01, charge_actual=True)
        db.expire_all()
        final_task = db.get(SuperAgentTask, task_id)
        assert final_task is not None
        assert final_task.usage_json.get("uncertain_tokens") == 2000
        assert final_task.usage_json.get("charged_tokens") == 500

        # 4. Redis 分布式供应商并发上限校验（连接本机 6380 Redis）
        monkeypatch.setattr(settings, "REDIS_URL", "redis://127.0.0.1:6380/1")
        monkeypatch.setattr(settings, "SUPERAGENT_PROVIDER_INFLIGHT_LIMIT", 1)
        h1 = reserve_task_budget(db, final_task, tokens=500, cost=0.01, model_cfg=cfg, role_name="worker")
        try:
            with pytest.raises(AppError) as conc_err:
                reserve_task_budget(db, final_task, tokens=500, cost=0.01, model_cfg=cfg, role_name="worker")
            assert conc_err.value.code == "PROVIDER_CONCURRENCY_EXCEEDED"
        finally:
            reconcile_task_budget(db, final_task, h1, 100, 0.002, charge_actual=True)


def test_f5_durable_api_update_partial_commit_and_script_compensation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    admin, tester, _org, project_id = _bootstrap_workspace(client, "f5art")
    monkeypatch.setenv("LOCAL_WORKSPACE_ALLOWED_ROOTS", str(tmp_path))
    (tmp_path / "tests").mkdir()
    lp = client.post(
        f"/api/v1/projects/{project_id}/local-projects",
        headers=admin,
        json={"name": "F5补偿工作区", "root_path": str(tmp_path), "default_branch": "main"},
    )
    assert lp.status_code == 201, lp.text
    lp_id = lp.json()["id"]

    # 1. 脚本语义校验拒绝危险模块导入与硬编码常量比较
    with pytest.raises(ValueError, match="高风险模块"):
        validate_script_body("import subprocess\ndef test_bad():\n    assert subprocess.call(['id']) == 0\n", "tests/test_bad.py")
    with pytest.raises(ValueError, match="实际运行结果"):
        validate_script_body("def test_hardcoded():\n    x = 200\n    assert x == 200\n", "tests/test_hardcoded.py")

    # 2. API 定义跨修订显式更新复用原资源，不重复新建，且持久化 SuperAgentArtifactItemCommit
    task_resp = client.post(
        f"/api/v1/projects/{project_id}/superagent/tasks",
        headers=tester,
        json={"goal": "F5 产物事务闭环", "mode": "plan_first", "nodes": [{"node_key": "api", "title": "接口", "role_template": "api_analyst"}]},
    )
    assert task_resp.status_code == 201
    task_id = task_resp.json()["task"]["id"]
    with SessionLocal() as db:
        art = ArtifactService.create_artifact_draft(
            db,
            project_id=project_id,
            task_id=task_id,
            worker_run_id=None,
            artifact_type="api_definition",
            title="订单接口草稿",
            content_json={"items": [{"item_id": "api_order", "name": "创建订单", "method": "POST", "path": "/api/orders"}]},
        )
        db.commit()
        art_id = art.id

    c1 = client.post(
        f"/api/v1/projects/{project_id}/superagent/artifacts/{art_id}/commit",
        headers=tester,
        json={"approved_revision": 1, "selected_item_ids": ["api_order"]},
    )
    assert c1.status_code == 200, c1.text
    first_api_id = c1.json()["committed"][0]["id"]

    # 修改内容并保存新修订：未显式更新时被锁定（partial_commit 返回 conflicts），显式更新时原地更新原 ID
    edit = client.put(
        f"/api/v1/projects/{project_id}/superagent/artifacts/{art_id}",
        headers=tester,
        json={
            "expected_version": 1,
            "content_json": {
                "items": [
                    {"item_id": "api_order", "name": "创建订单 V2", "method": "POST", "path": "/api/orders"},
                    {"item_id": "api_cancel", "name": "取消订单", "method": "POST", "path": "/api/orders/cancel"},
                ]
            },
        },
    )
    assert edit.status_code == 200, edit.text
    partial = client.post(
        f"/api/v1/projects/{project_id}/superagent/artifacts/{art_id}/commit",
        headers=tester,
        json={
            "approved_revision": 2,
            "selected_item_ids": ["api_order", "api_cancel"],
            "extra_options": {"allow_partial_commit": True},
        },
    )
    assert partial.status_code == 200, partial.text
    assert len(partial.json()["committed"]) == 1 and partial.json()["committed"][0]["item_id"] == "api_cancel"
    assert len(partial.json()["conflicts"]) == 1 and partial.json()["conflicts"][0]["code"] == "ARTIFACT_ITEM_LOCKED"

    explicit = client.post(
        f"/api/v1/projects/{project_id}/superagent/artifacts/{art_id}/commit",
        headers=tester,
        json={
            "approved_revision": 2,
            "selected_item_ids": ["api_order"],
            "extra_options": {"explicit_item_ids": ["api_order"]},
        },
    )
    assert explicit.status_code == 200, explicit.text
    assert explicit.json()["committed"][0]["id"] == first_api_id
    assert explicit.json()["committed"][0]["action"] == "updated"
    with SessionLocal() as db:
        rows = db.query(SuperAgentArtifactItemCommit).filter_by(artifact_id=art_id).all()
        assert len(rows) == 2

    # 3. 脚本发布中途数据库失败 -> 确定性补偿恢复原文件并标记 compensated
    existing_file = tmp_path / "tests" / "test_comp.py"
    original_code = "def test_orig(client):\n    assert client.get('/ok').status_code == 200\n"
    existing_file.write_text(original_code, encoding="utf-8")
    new_code = "def test_new(client):\n    assert client.get('/v2').status_code == 201\n"
    with SessionLocal() as db:
        s_art = ArtifactService.create_artifact_draft(
            db,
            project_id=project_id,
            task_id=task_id,
            worker_run_id=None,
            artifact_type="script",
            title="补偿测试脚本",
            content_json={"items": [{"item_id": "s1", "rel_path": "tests/test_comp.py", "code": new_code}]},
        )
        db.commit()
        s_art_id = s_art.id

    from app.modules.agents import artifact_service as art_svc_mod

    monkeypatch.setattr(art_svc_mod, "record_audit", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("模拟数据库提交中断")))
    with pytest.raises(RuntimeError, match="模拟数据库提交中断"):
        client.post(
            f"/api/v1/projects/{project_id}/superagent/artifacts/{s_art_id}/commit",
            headers=tester,
            json={"approved_revision": 1, "selected_item_ids": ["s1"], "extra_options": {"local_project_id": lp_id}},
        )
    # 文件必须被确定性补偿恢复回原内容，且 SuperAgentFileWriteIntent 记为 compensated
    assert existing_file.read_text(encoding="utf-8") == original_code
    with SessionLocal() as db:
        intent = db.query(SuperAgentFileWriteIntent).filter_by(artifact_id=s_art_id).first()
        assert intent is not None and intent.status == "compensated"
